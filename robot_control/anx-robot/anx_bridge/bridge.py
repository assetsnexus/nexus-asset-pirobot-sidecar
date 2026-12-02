"""Start/stop the ANX bridge without taking over the Flask camera."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from .command_router import CommandRouter
from .config import BridgeConfig
from .controller_input import (
    apply_controller_message,
    list_gamepads,
    load_map,
    select_source,
    start_usb_reader,
)
from .deadman import Deadman
from .hardware import HardwareExecutor
from .idle_police import StatusLightsController
from .mqtt_bridge import MqttBridge
from .mqtt_client import PahoSession
from .control_state import arm_control, is_control_powered, release_control
from .servos import ensure_servos_armed, servos_armed
from .servo_release import ServoReleaseGuard, control_session_ended
from .servo_stall import get_stall_guard
from .telemetry import build_telemetry

logger = logging.getLogger(__name__)

# After a control session ends (or the node goes silent) the servos stay armed
# for this long so a quick reconnect keeps them in place; then they go limp.
SERVO_RELEASE_GRACE_S = 30.0

_thread: Optional[threading.Thread] = None
_stop = threading.Event()
_session: Optional[PahoSession] = None
_deadman: Optional[Deadman] = None
_status_lights: Optional[StatusLightsController] = None
_executor_ref: Optional[HardwareExecutor] = None
_router: Optional[CommandRouter] = None
_ws_client_count = 0

# Compat alias for older call sites.
_idle_police = None

SampleFn = Callable[[str, int], dict]


def poke_node_heartbeat() -> None:
    """Public API: asset-node (or tests) mark the control path as alive."""
    if _deadman is not None:
        _deadman.poke_node_heartbeat()


def control_socket_connected() -> bool:
    """True when at least one UI control WebSocket client is connected."""
    if _status_lights is not None and _status_lights.ws_connected:
        return True
    return int(_ws_client_count) > 0


def note_ui_control(*, arm_servos: bool = True) -> None:
    """Stock Adeept UI drove a command — enable physical control.

    The first command of a control session arms the servos and drives them to
    the OEM init pose (OEM behaviour); later commands just stream live values.
    Never auto-parks the shoulder on its own.
    """
    if arm_servos:
        if not is_control_powered():
            arm_control()
        else:
            ensure_servos_armed(park_arm=False)
    if _status_lights is not None:
        _status_lights.note_control()


def set_control_socket_clients(count: int) -> None:
    """UI control WebSocket client count.

    Connected → blue status; arm servos and drive them to the OEM init pose
    (every streaming/live session in the Python UI is a remote-control session).
    Disconnected → release PWM (limp), stop drive (same ``all_stop`` as the
    deadman), and red status. Limp servos alone leave the tank rolling.
    """
    global _ws_client_count
    _ws_client_count = max(0, int(count))
    connected = _ws_client_count > 0
    if connected:
        try:
            from .servo_boot import cancel_boot_init

            cancel_boot_init()
        except Exception:
            logger.debug("cancel_boot_init on connect failed", exc_info=True)
        try:
            arm_control()
        except Exception:
            logger.warning("arm on control connect failed", exc_info=True)
    if _status_lights is not None:
        _status_lights.set_ws_connected(connected)
    if not connected:
        try:
            release_control()
        except Exception:
            logger.warning("release on control disconnect failed", exc_info=True)
        if _router is not None:
            try:
                _router.all_stop()
            except Exception:
                logger.warning("drive stop on control disconnect failed", exc_info=True)


def release_line_sensors_for_vendor() -> None:
    """Drop overlay IR line claims so vendor ``functions.setup()`` can open GPIO17/27/22."""
    if _executor_ref is not None:
        try:
            _executor_ref.sensors.release_line()
            logger.info("released overlay line IR GPIOs for vendor webServer import")
        except Exception as exc:
            logger.warning("could not release line sensors: %s", exc)


def adopt_vendor_line_sensors() -> None:
    if _executor_ref is not None:
        try:
            _executor_ref.sensors.adopt_vendor_line_sensors()
        except Exception as exc:
            logger.debug("adopt vendor line sensors: %s", exc)


def start_bridge(
    config: Optional[BridgeConfig] = None,
    executor: Optional[Callable] = None,
    sample: Optional[SampleFn] = None,
) -> None:
    global _thread, _session, _deadman, _status_lights, _idle_police, _executor_ref, _router
    cfg = config or BridgeConfig.from_env()
    if not cfg.enabled:
        logger.info("ANX bridge disabled (ANX_BRIDGE_ENABLED)")
        return
    if _thread and _thread.is_alive():
        return
    _stop.clear()

    if isinstance(executor, HardwareExecutor):
        # Apply overlay motion defaults from bridge config when executor used defaults.
        executor._motion_cfg = cfg.motion  # noqa: SLF001 — wire config before first motion
        _executor_ref = executor
        if sample is None:
            from .hardware import build_sample_fn

            sample = build_sample_fn(executor)

    router = CommandRouter(executor)
    _router = router
    deadman = Deadman(
        router,
        cfg.deadman_ms,
        node_heartbeat_timeout_ms=cfg.motion.node_heartbeat_timeout_ms,
    )
    _deadman = deadman

    published_holder: dict = {}

    def publish_fast(body: dict) -> None:
        bridge = published_holder.get("mqtt")
        if bridge is not None:
            bridge.publish_telemetry_fast(body)

    status_lights = None
    if isinstance(executor, HardwareExecutor):
        # Bring up motors/servos/WS2812 before status lights so blink has a strip.
        try:
            executor.setup()
        except Exception:
            logger.exception("hardware setup at bridge start failed")
        executor.attach_runtime(
            deadman=deadman, publish_fast=publish_fast, idle_police=None
        )

    if isinstance(executor, HardwareExecutor) and cfg.idle_police_enabled:
        status_lights = StatusLightsController(
            executor,
            idle_ms=cfg.idle_police_ms,
            enabled=True,
        )
        _status_lights = status_lights
        _idle_police = status_lights
        executor.attach_runtime(
            deadman=deadman, publish_fast=publish_fast, idle_police=status_lights
        )
        # Start disconnected → red until a UI control socket connects.
        status_lights.set_ws_connected(False)
        logger.info(
            "status lights enabled (red=disconnected, blue=connected; idle >= %sms)",
            cfg.idle_police_ms,
        )
    else:
        _status_lights = None
        _idle_police = None

    try:
        mapping = load_map(cfg.controller_map_path)
    except OSError as exc:
        logger.warning("controller map not loaded: %s", exc)
        mapping = {}

    def on_controller(data: dict) -> None:
        if cfg.control_source == "usb":
            return
        apply_controller_message(mapping, data, router, deadman)

    holder: dict = published_holder

    def on_message(topic: str, payload: str) -> None:
        bridge = holder.get("mqtt")
        if bridge is None:
            return
        if topic.endswith("/cmd"):
            # Immediate RC / invoke commands refresh MQTT quiet deadman.
            # Timed motions refresh via set_timed_motion_active instead.
            action = None
            try:
                import json

                action = (json.loads(payload) or {}).get("action")
            except Exception:
                action = None
            if action not in (
                "drive_cm",
                "drive_sequence",
                "turn_left_90",
                "turn_right_90",
            ):
                deadman.poke()
        bridge.on_message(topic, payload)

    session = PahoSession(cfg, on_message)

    # Shared with the bridge loop: last control-active flag from the node status.
    status_state = {"control_active": False}

    def on_status(data: dict) -> None:
        # Live activity from the asset node: camera = orange, live stream (no
        # camera/control) = yellow, control keeps the connected blue. The status
        # frame also proves the node is up; `connectivity` distinguishes
        # "node up but offline" from "node down" (no frame at all).
        control_active = bool(data.get("controlActive"))
        if control_session_ended(status_state["control_active"], control_active):
            # Control session ended normally → release the servos (limp) so they
            # do not hold torque after the operator is gone.
            try:
                release_control()
            except Exception:
                logger.debug("servo release on control end failed", exc_info=True)
        status_state["control_active"] = control_active
        if _status_lights is not None:
            _status_lights.set_node_status(data.get("connectivity"))
            _status_lights.set_camera_active(bool(data.get("cameraActive")))
            _status_lights.set_live_stream(bool(data.get("liveStream")))
            _status_lights.set_control_active(control_active)

    mqtt = MqttBridge(
        cfg,
        router,
        publish=session.publish,
        on_controller=on_controller,
        on_node_heartbeat=deadman.poke_node_heartbeat,
        on_status=on_status,
    )
    holder["mqtt"] = mqtt
    _session = session

    source = select_source(list_gamepads(), cfg.control_source)
    logger.info("control source %s (requested %s)", source, cfg.control_source)
    if source == "usb":
        start_usb_reader(mapping, router, deadman, _stop)

    def loop() -> None:
        logger.info(
            "ANX bridge started prefix=%s tls=%s host=%s",
            cfg.topic_prefix,
            cfg.mqtt_tls,
            cfg.mqtt_host,
        )
        session.start()
        mqtt.publish_availability(True)
        last_full = 0.0
        servo_release = ServoReleaseGuard(SERVO_RELEASE_GRACE_S)
        while not _stop.wait(0.05):
            tripped = deadman.tick()
            now = time.monotonic()
            if tripped:
                # Motion is already stopped by the deadman. Only a node-owned
                # control session schedules a servo release: the Python UI keeps
                # the servos armed until its WS disconnects (that path releases
                # them directly). Release after a grace period so a quick
                # reconnect keeps them armed; if the node does not come back they
                # go limp (no torque, no cooking a stalled servo).
                if deadman.had_node_heartbeat:
                    servo_release.note_trip(now)
            elif not deadman.tripped:
                # A heartbeat / fresh input cleared the trip; cancel the release.
                servo_release.note_alive()
            if servo_release.due(now):
                try:
                    release_control()
                    router.all_stop()
                except Exception:
                    logger.debug("servo release after disconnect failed", exc_info=True)
            if status_lights is not None:
                status_lights.tick()
            now = time.monotonic()
            # Fast range publish (~20 Hz) so asset-node guards can see mm promptly.
            if isinstance(executor, HardwareExecutor):
                try:
                    mm = executor.sensors.ultrasonic_mm()
                    mqtt.publish_telemetry_fast({"ultrasonic_mm": mm, "distance_mm": mm})
                except Exception:
                    pass
            if now - last_full >= 1.0:
                last_full = now
                if sample is not None:
                    body = sample(source, deadman.trips)
                else:
                    body = build_telemetry(control_source=source, deadman_trips=deadman.trips)
                # Servo stall guard: a sustained pack-current surge while the
                # servos are armed means a locked/jammed servo. Release torque
                # and latch an error instead of cooking the servo.
                try:
                    if get_stall_guard().observe(body.get("battery_current_a"), servos_armed()):
                        release_control()
                        try:
                            router.all_stop()
                        except Exception:
                            logger.debug("all_stop after stall failed", exc_info=True)
                except Exception:
                    logger.debug("servo stall guard failed", exc_info=True)
                mqtt.publish_telemetry(body)
        mqtt.publish_availability(False)
        session.stop()
        logger.info("ANX bridge stopped")

    _thread = threading.Thread(target=loop, name="anx-bridge", daemon=True)
    _thread.start()


def stop_bridge() -> None:
    global _deadman, _status_lights, _idle_police, _executor_ref
    _stop.set()
    _deadman = None
    _status_lights = None
    _idle_police = None
    _executor_ref = None
