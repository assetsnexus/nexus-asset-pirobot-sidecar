"""Unit tests for the ANX overlay MQTT bridge (no broker / GPIO required)."""
from __future__ import annotations

import json
import math
import os
import sys
import threading
import time

import pytest

_OVERLAY = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, _OVERLAY)

from anx_bridge.command_router import CommandRouter
from anx_bridge.config import BridgeConfig, BridgeConfigError, OverlayMotionConfig
from anx_bridge.controller_input import (
    ABS_X,
    BTN_SOUTH,
    apply_controller_message,
    apply_deadzone,
    axis_to_action,
    axis_to_actions,
    load_map,
    select_source,
)
from anx_bridge.deadman import Deadman
from anx_bridge.motion import DEFAULT_SEQUENCE, MotionController
from anx_bridge.mqtt_bridge import MqttBridge
from anx_bridge.odometry import (
    drive_duration_s,
    speed_mps,
    turn_90_duration_s,
    wheel_circumference_m,
)
from anx_bridge.sensors import SensorSuite
from anx_bridge.telemetry import build_telemetry


def test_router_known_and_stop():
    r = CommandRouter()
    assert r.execute("forward")
    assert not r.execute("nope")
    r.all_stop()
    assert ("DS", None) in r.calls


def test_router_accepts_motion_actions():
    r = CommandRouter()
    assert r.execute("turn_left_90")
    assert r.execute("drive_cm", 50)
    assert r.execute("drive_sequence", steps=DEFAULT_SEQUENCE)
    assert r.execute("police")
    assert r.execute("police_off")
    assert r.execute("stop")


def test_deadzone_and_axis():
    assert apply_deadzone(0.05, 0.15) == 0.0
    mapping = {
        "deadzone": 0.15,
        "axes": {"ABS_Y": {"negative": "forward", "positive": "backward", "speed": True}},
    }
    action, value = axis_to_action(mapping, "ABS_Y", -0.8)
    assert action == "wsB"
    assert value > 50
    actions = axis_to_actions(mapping, "ABS_Y", -0.8)
    assert actions[0][0] == "wsB"
    assert actions[1] == ("forward", None)


def test_source_selection():
    pad = {"abs_codes": [ABS_X], "key_codes": [BTN_SOUTH]}
    assert select_source([pad], "auto") == "usb"
    assert select_source([], "auto") == "mqtt"
    assert select_source([pad], "mqtt") == "mqtt"


def test_deadman_trips():
    r = CommandRouter()
    d = Deadman(r, 500)
    d.last_input = 0
    assert d.tick(now=1.0)
    assert d.trips == 1
    assert ("DS", None) in r.calls


def test_deadman_skips_during_timed_motion():
    r = CommandRouter()
    d = Deadman(r, 500)
    d.last_input = 0
    d.set_timed_motion_active(True)
    assert not d.tick(now=1.0)
    assert d.trips == 0
    d.set_timed_motion_active(False)
    assert d.tick(now=1.0)
    assert d.trips == 1


def test_deadman_node_heartbeat_suppresses_quiet_trip():
    r = CommandRouter()
    d = Deadman(r, 500, node_heartbeat_timeout_ms=2000)
    d.last_input = 0
    d.poke_node_heartbeat()
    # Quiet MQTT would trip, but heartbeat is fresh.
    assert not d.tick(now=d.last_node_heartbeat + 0.1)
    # Heartbeat stale → failsafe stop.
    assert d.tick(now=d.last_node_heartbeat + 3.0)
    assert d.trips == 1
    assert d.had_node_heartbeat is True


def test_deadman_had_node_heartbeat_flag():
    r = CommandRouter()
    d = Deadman(r, 500)
    assert d.had_node_heartbeat is False
    d.poke_node_heartbeat()
    assert d.had_node_heartbeat is True


def test_servo_release_guard_grace_and_cancel():
    from anx_bridge.servo_release import ServoReleaseGuard

    g = ServoReleaseGuard(30.0)
    g.note_trip(100.0)
    assert g.pending is True
    assert g.due(120.0) is False  # still inside the grace window
    assert g.due(130.0) is True  # released
    assert g.due(131.0) is False  # already released
    # A reconnect cancels a pending release.
    g.note_trip(200.0)
    g.note_alive()
    assert g.pending is False
    assert g.due(300.0) is False


def test_control_session_ended_only_on_true_to_false_edge():
    from anx_bridge.servo_release import control_session_ended

    assert control_session_ended(True, False) is True
    assert control_session_ended(False, False) is False
    assert control_session_ended(False, True) is False
    assert control_session_ended(True, True) is False


def test_telemetry_shape():
    body = build_telemetry(
        control_source="mqtt",
        deadman_trips=2,
        sensors={"ultrasonic_mm": 250.0, "battery_voltage_v": 7.8, "battery_percent": 75.0},
        state={"speed_mps": 0.1, "distance_m": 1.2, "odometry_source": "open_loop_pwm"},
    )
    assert body["control_source"] == "mqtt"
    assert body["deadman_trips_total"] == 2
    assert "ultrasonic_distance_cm" in body
    assert body["ultrasonic_mm"] == 250.0
    assert body["distance_mm"] == 250.0
    assert body["speed_mps"] == 0.1
    assert body["distance_m"] == 1.2
    assert "motor_left_speed_mps" in body
    assert "motor_right_speed_mps" in body
    assert "servo_arm_deg" in body
    assert "servo_camera_deg" in body
    assert "lights_police" in body
    assert body["odometry_source"] == "open_loop_pwm"
    assert body["battery_voltage_v"] == 7.8


def test_side_speeds_are_signed_per_motor():
    from anx_bridge.odometry import side_speeds_mps

    left, right = side_speeds_mps(100, "forward", "no", 0.35)
    assert left == pytest.approx(0.35)
    assert right == pytest.approx(0.35)
    left, right = side_speeds_mps(100, "backward", "no", 0.35)
    assert left == pytest.approx(-0.35)
    assert right == pytest.approx(-0.35)
    left, right = side_speeds_mps(100, "forward", "left", 0.35)
    assert left == pytest.approx(-0.35)
    assert right == pytest.approx(0.35)
    left, right = side_speeds_mps(0, "forward", "no", 0.35)
    assert left == 0
    assert right == 0


def test_wheel_circumference_and_turn_time():
    circ = wheel_circumference_m(0.045)
    assert circ == pytest.approx(math.pi * 0.045)
    v = speed_mps(100, 0.35)
    assert v == pytest.approx(0.35)
    t = turn_90_duration_s(0.12, 0.35)
    assert t == pytest.approx((math.pi / 2.0) * (0.12 / 2.0) / 0.35)
    assert drive_duration_s(1.0, 0.35) == pytest.approx(1.0 / 0.35)


def test_mqtt_cmd():
    r = CommandRouter()
    cfg = BridgeConfig.from_env(
        {"ANX_BRIDGE_ENABLED": "true", "ANX_ASSET_ID": "a1", "ANX_CONTROL_SOURCE": "mqtt"}
    )
    published = []
    bridge = MqttBridge(cfg, r, publish=lambda t, p, retain: published.append((t, p, retain)))
    bridge.on_message("anx/asset/a1/cmd", '{"action":"forward"}')
    assert r.last_action == "forward"
    bridge.publish_telemetry({"cpu_percent": 1})
    assert published[0][0].endswith("/telemetry")


def test_mqtt_drive_sequence_passes_steps():
    seen = []

    def exec_fn(action, value=None, steps=None):
        seen.append((action, value, steps))

    r = CommandRouter(exec_fn)
    cfg = BridgeConfig.from_env({"ANX_BRIDGE_ENABLED": "true", "ANX_ASSET_ID": "a1"})
    bridge = MqttBridge(cfg, r, publish=lambda *args: None)
    steps = [{"action": "drive_cm", "value": 100}, {"action": "turn_right_90"}]
    bridge.on_message(
        "anx/asset/a1/cmd",
        json.dumps({"action": "drive_sequence", "steps": steps}),
    )
    assert seen[-1][0] == "drive_sequence"
    assert seen[-1][2] == steps


def test_mqtt_telemetry_fast_topic():
    cfg = BridgeConfig.from_env({"ANX_BRIDGE_ENABLED": "true", "ANX_TOPIC_PREFIX": "rasptank"})
    published = []
    bridge = MqttBridge(cfg, CommandRouter(), publish=lambda t, p, retain: published.append(t))
    bridge.publish_telemetry_fast({"ultrasonic_mm": 80})
    assert published[0] == "rasptank/telemetry_fast"


def test_mqtt_node_heartbeat():
    poked = []
    cfg = BridgeConfig.from_env({"ANX_BRIDGE_ENABLED": "true", "ANX_TOPIC_PREFIX": "rasptank"})
    bridge = MqttBridge(
        cfg,
        CommandRouter(),
        publish=lambda *a: None,
        on_node_heartbeat=lambda: poked.append(1),
    )
    bridge.on_message("rasptank/node_heartbeat", "{}")
    assert poked == [1]


class _FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def monotonic(self) -> float:
        return self.t

    def sleep(self, dt: float) -> None:
        self.t += max(0.0, float(dt))


def _wait_motion(motion: MotionController, timeout: float = 2.0) -> None:
    deadline = time.time() + timeout
    while motion.active and time.time() < deadline:
        time.sleep(0.01)
    time.sleep(0.02)


def test_motion_sequence_order():
    clock = _FakeClock()
    events: list[str] = []
    ultra = {"mm": 500.0}

    motion = MotionController(
        drive_forward=lambda pwm: events.append(f"fwd:{pwm}"),
        drive_backward=lambda pwm: events.append(f"back:{pwm}"),
        spin_left=lambda pwm: events.append(f"left:{pwm}"),
        spin_right=lambda pwm: events.append(f"right:{pwm}"),
        motor_stop=lambda: events.append("stop"),
        get_pwm=lambda: 100,
        read_ultrasonic_mm=lambda: ultra["mm"],
        set_speed_mps=lambda v: None,
        accumulate_distance=lambda v, dt: None,
        track_width_m=0.12,
        speed_at_full_pwm_mps=0.35,
        obstacle_stop_mm=100.0,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )
    steps = [
        {"action": "drive_cm", "value": 10},
        {"action": "turn_right_90"},
        {"action": "drive_cm", "value": 20},
        {"action": "turn_left_90"},
    ]
    motion.start_sequence(steps)
    _wait_motion(motion)
    drive_events = [e for e in events if e != "stop"]
    assert drive_events == ["fwd:100", "right:100", "fwd:100", "left:100"]
    assert events[-1] == "stop"


def test_motion_obstacle_stop_at_100mm():
    clock = _FakeClock()
    events: list[str] = []
    speeds: list[float] = []
    ultra = {"mm": 50.0}  # below 100 mm threshold

    motion = MotionController(
        drive_forward=lambda pwm: events.append("fwd"),
        drive_backward=lambda pwm: events.append("back"),
        spin_left=lambda pwm: events.append("left"),
        spin_right=lambda pwm: events.append("right"),
        motor_stop=lambda: events.append("stop"),
        get_pwm=lambda: 100,
        read_ultrasonic_mm=lambda: ultra["mm"],
        set_speed_mps=lambda v: speeds.append(v),
        accumulate_distance=lambda v, dt: None,
        track_width_m=0.12,
        speed_at_full_pwm_mps=0.35,
        obstacle_stop_mm=100.0,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )
    motion.start_drive_cm(200)
    _wait_motion(motion)
    assert motion.last_obstacle_stop is True
    assert "fwd" in events
    assert "stop" in events
    assert 0.0 in speeds


def test_stop_is_idempotent():
    clock = _FakeClock()
    stops = []
    motion = MotionController(
        drive_forward=lambda pwm: None,
        drive_backward=lambda pwm: None,
        spin_left=lambda pwm: None,
        spin_right=lambda pwm: None,
        motor_stop=lambda: stops.append(1),
        get_pwm=lambda: 60,
        read_ultrasonic_mm=lambda: 500.0,
        set_speed_mps=lambda v: None,
        accumulate_distance=lambda v, dt: None,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )
    motion.stop()
    motion.stop()
    assert len(stops) >= 2


def test_new_motion_cancels_previous():
    clock = _FakeClock()
    started = threading.Event()
    events: list[str] = []

    def slow_sleep(dt: float) -> None:
        started.set()
        end = time.time() + min(dt, 0.3)
        while time.time() < end:
            time.sleep(0.01)
            clock.t += 0.01

    motion = MotionController(
        drive_forward=lambda pwm: events.append("fwd"),
        drive_backward=lambda pwm: None,
        spin_left=lambda pwm: events.append("left"),
        spin_right=lambda pwm: None,
        motor_stop=lambda: events.append("stop"),
        get_pwm=lambda: 100,
        read_ultrasonic_mm=lambda: 500.0,
        set_speed_mps=lambda v: None,
        accumulate_distance=lambda v, dt: None,
        speed_at_full_pwm_mps=0.05,
        sleep_fn=slow_sleep,
        monotonic_fn=time.monotonic,
    )
    motion.start_drive_cm(500)
    assert started.wait(1.0)
    motion.start_turn_left_90()
    _wait_motion(motion)
    assert "left" in events


def test_sensor_suite_injectable():
    suite = SensorSuite(
        ultrasonic_mm_fn=lambda: 123.0,
        battery_fn=lambda: (7.5, 62.5),
        line_fn=lambda: (1, 0, 1),
    )
    sample = suite.sample()
    assert sample["ultrasonic_mm"] == 123.0
    assert sample["distance_mm"] == 123.0
    assert sample["battery_voltage_v"] == 7.5
    assert sample["line_left"] == 1


def test_plaintext_mqtt_is_rejected():
    with pytest.raises(BridgeConfigError) as exc:
        BridgeConfig.from_env(
            {"ANX_BRIDGE_ENABLED": "true", "ANX_MQTT_URL": "mqtt://127.0.0.1:1883"}
        )
    assert "plaintext" in str(exc.value)


def test_ipc_mqtt_broker_env():
    cfg = BridgeConfig.from_env(
        {
            "ANX_BRIDGE_ENABLED": "true",
            "MQTT_BROKER": "mqtts://mqtt:8883",
            "MQTT_USER": "anx",
            "MQTT_PASSWORD": "secret",
            "MQTT_CA_FILE": "/certs/ca.crt",
            "ANX_TOPIC_PREFIX": "rasptank",
        }
    )
    assert cfg.mqtt_tls is True
    assert cfg.mqtt_host == "mqtt"
    assert cfg.mqtt_port == 8883
    assert cfg.mqtt_user == "anx"
    assert cfg.mqtt_password == "secret"
    assert cfg.mqtt_ca == "/certs/ca.crt"
    assert cfg.topic_prefix == "rasptank"
    assert cfg.motion.wheel_diameter_m == 0.045
    assert cfg.motion.track_width_m == 0.12
    assert cfg.motion.speed_at_full_pwm_mps == 0.35
    assert cfg.motion.obstacle_stop_mm == 100.0


def test_default_url_is_tls():
    cfg = BridgeConfig.from_env({"ANX_BRIDGE_ENABLED": "true", "ANX_ASSET_ID": "a1"})
    assert cfg.mqtt_tls is True
    assert cfg.mqtt_port == 8883


def test_paho_session_sets_tls(tmp_path):
    from anx_bridge.mqtt_client import PahoSession

    ca = tmp_path / "ca.crt"
    ca.write_text("dummy-ca")

    class Fake:
        def __init__(self):
            self.tls = None
            self.connected = None
            self.started = False
            self.subs = []

        def tls_set(self, **kwargs):
            self.tls = kwargs

        def tls_insecure_set(self, flag):
            self.insecure = flag

        def username_pw_set(self, user, password):
            self.user = user

        def will_set(self, *args, **kwargs):
            pass

        def reconnect_delay_set(self, **kwargs):
            pass

        def subscribe(self, topic):
            self.subs.append(topic)

        def connect_async(self, host, port, keepalive=30):
            self.connected = (host, port)

        def loop_start(self):
            self.started = True

        def publish(self, *args, **kwargs):
            pass

    cfg = BridgeConfig.from_env(
        {
            "ANX_BRIDGE_ENABLED": "true",
            "MQTT_BROKER": "mqtts://10.1.0.8:8883",
            "MQTT_CA_FILE": str(ca),
            "MQTT_USER": "anx",
            "MQTT_PASSWORD": "pw",
        }
    )
    fake = Fake()
    session = PahoSession(cfg, lambda topic, payload: None, client=fake)
    session.start()
    assert fake.tls["ca_certs"] == str(ca)
    assert fake.insecure is False
    assert fake.connected == ("10.1.0.8", 8883)
    assert fake.started
    # Subscriptions are issued on connect (paho drops a pre-connect subscribe).
    fake.on_connect(fake, None, None, 0)
    assert any(topic.endswith("/cmd") for topic in fake.subs)
    # The node's live-activity status drives the status LEDs; the heartbeat
    # suppresses the quiet-input deadman. Both must be subscribed on connect.
    assert any(topic.endswith("/status") for topic in fake.subs)
    assert any(topic.endswith("/node_heartbeat") for topic in fake.subs)


def test_controller_message_drives_router():
    mapping = load_map(
        os.path.join(os.path.dirname(__file__), "..", "anx_bridge", "controller_map.xbox.json")
    )
    router = CommandRouter()
    apply_controller_message(mapping, {"axes": {"ly": -0.9}, "buttons": {}}, router)
    assert any(a == "wsB" and isinstance(v, int) and v > 50 for a, v in router.calls)
    assert ("forward", None) in router.calls


def test_controller_button_aliases():
    mapping = load_map(
        os.path.join(os.path.dirname(__file__), "..", "anx_bridge", "controller_map.xbox.json")
    )
    router = CommandRouter()
    apply_controller_message(mapping, {"axes": {}, "buttons": {"a": True}}, router)
    assert router.last_action == "grab"


def test_executor_receives_mqtt_command():
    seen = []
    router = CommandRouter(lambda action, value: seen.append((action, value)))
    cfg = BridgeConfig.from_env({"ANX_BRIDGE_ENABLED": "true", "ANX_ASSET_ID": "a1"})
    bridge = MqttBridge(cfg, router, publish=lambda *args: None)
    bridge.on_message("anx/asset/a1/cmd", '{"action":"forward"}')
    assert seen == [("forward", None)]


def test_config_rejects_bad_source():
    with pytest.raises(BridgeConfigError):
        BridgeConfig.from_env({"ANX_CONTROL_SOURCE": "bluetooth"})


def test_overlay_motion_config_defaults():
    m = OverlayMotionConfig()
    assert m.wheel_diameter_m == 0.045
    assert m.track_width_m == 0.12
    assert m.speed_at_full_pwm_mps == 0.35


def test_bridge_disabled_is_noop():
    from anx_bridge.bridge import start_bridge

    # Must not raise when disabled
    start_bridge(config=BridgeConfig.from_env({"ANX_BRIDGE_ENABLED": "false"}))


def test_arm_rest_deg_clamped(monkeypatch):
    from anx_bridge.servos import arm_rest_deg, park_arm_upright

    monkeypatch.delenv("ANX_ARM_REST_DEG", raising=False)
    assert arm_rest_deg() == 90
    monkeypatch.setenv("ANX_ARM_REST_DEG", "200")
    assert arm_rest_deg() == 180
    monkeypatch.setenv("ANX_ARM_REST_DEG", "-10")
    assert arm_rest_deg() == 0

    class _Fake:
        def __init__(self):
            self.initPos = [90, 90, 90, 90, 90]
            self.nowPos = [90, 90, 90, 90, 90]
            self.calls = []

        def setPWM(self, channel, deg):
            self.nowPos[channel] = deg
            self.calls.append((channel, deg))

    fake = _Fake()
    park_arm_upright(fake, deg=0)
    assert fake.calls == [(0, 0)]
    assert fake.initPos[0] == 0


def test_servos_idle_until_armed(monkeypatch):
    """PWM stays released until ensure_servos_armed / stay released on disconnect."""
    import anx_bridge.servos as servos

    monkeypatch.delenv("ANX_ARM_REST_DEG", raising=False)

    class _Ch:
        def __init__(self):
            self.duty_cycle = 4095

    class _Pwm:
        def __init__(self):
            self.channels = [_Ch() for _ in range(8)]

    class _Fake:
        def __init__(self):
            self.pwm_servo = _Pwm()
            self.initPos = [90] * 8
            self.nowPos = [90] * 8
            self.set_calls = []

        def setPWM(self, channel, deg):
            self.nowPos[channel] = deg
            self.set_calls.append((channel, deg))
            self.pwm_servo.channels[channel].duty_cycle = 3000

    # Reset module gate between tests.
    servos._armed = False  # noqa: SLF001
    servos._primary_ctrl = None  # noqa: SLF001

    fake = _Fake()
    servos.register_servo_ctrl(fake)
    servos.release_servos(fake)
    assert servos.servos_armed() is False
    assert all(ch.duty_cycle == 0 for ch in fake.pwm_servo.channels)
    assert fake.set_calls == []

    servos.ensure_servos_armed(fake, park_arm=True)
    assert servos.servos_armed() is True
    assert fake.set_calls == [(0, 90)]
    assert fake.initPos[0] == 90

    # Idempotent while armed.
    servos.ensure_servos_armed(fake, park_arm=True)
    assert fake.set_calls == [(0, 90)]

    servos.release_servos_if_idle(connected=True)
    assert servos.servos_armed() is True
    servos.release_servos_if_idle(connected=False)
    assert servos.servos_armed() is False
    assert all(ch.duty_cycle == 0 for ch in fake.pwm_servo.channels)


def test_set_control_socket_clients_arms_and_releases(monkeypatch):
    import anx_bridge.bridge as bridge
    import anx_bridge.control_state as cs
    import anx_bridge.servos as servos
    from anx_bridge.servo_stall import get_stall_guard

    class _Ch:
        def __init__(self):
            self.duty_cycle = 100

    class _Fake:
        def __init__(self):
            self.pwm_servo = type("P", (), {"channels": [_Ch() for _ in range(8)]})()
            self.initPos = [90] * 8
            self.nowPos = [90] * 8
            self.parked = []

        def setPWM(self, channel, deg):
            self.nowPos[channel] = deg
            self.parked.append((channel, deg))
            self.pwm_servo.channels[channel].duty_cycle = 2000

    servos._armed = False  # noqa: SLF001
    servos._primary_ctrl = None  # noqa: SLF001
    servos._all_ctrls.clear()  # noqa: SLF001
    cs._powered = False  # noqa: SLF001
    get_stall_guard().reset()
    fake = _Fake()
    servos.register_servo_ctrl(fake)
    servos.release_servos(fake)

    # Bridge may have no status lights in unit context.
    bridge._status_lights = None  # noqa: SLF001
    bridge.set_control_socket_clients(1)
    # Connect = remote-control session start → arm + drive to OEM init pose.
    assert servos.servos_armed() is True
    assert cs.is_control_powered() is True
    assert fake.parked, "connect must drive servos to the OEM init pose"
    assert all(deg == 90 for _, deg in fake.parked)

    stops = []

    class _Router:
        def all_stop(self):
            stops.append("stop")

    bridge._router = _Router()  # noqa: SLF001
    bridge.set_control_socket_clients(0)
    assert servos.servos_armed() is False
    assert cs.is_control_powered() is False
    assert stops == ["stop"]
    assert all(ch.duty_cycle == 0 for ch in fake.pwm_servo.channels)
    bridge._router = None  # noqa: SLF001


def test_status_lights_deep_blue_disconnected_blue_connected():
    from anx_bridge.idle_police import StatusLightsController

    class _Hw:
        def __init__(self):
            self.colors = []

        def set_status_blink(self, color):
            self.colors.append(color)

    clock = {"t": 0.0}
    hw = _Hw()
    lights = StatusLightsController(hw, idle_ms=1000, clock=lambda: clock["t"])
    lights.set_ws_connected(False)
    assert hw.colors[-1] == "deep_blue"
    lights.set_ws_connected(True)
    assert hw.colors[-1] == "blue"
    lights.note_light_override()
    clock["t"] = 0.5
    lights.tick()
    assert lights.manual is True
    clock["t"] = 1.5
    lights.set_ws_connected(False)
    lights.tick()
    assert lights.manual is False
    assert hw.colors[-1] == "deep_blue"


def test_status_lights_camera_orange_live_yellow():
    from anx_bridge.idle_police import StatusLightsController

    class _Hw:
        def __init__(self):
            self.colors = []

        def set_status_blink(self, color):
            self.colors.append(color)

    hw = _Hw()
    lights = StatusLightsController(hw, idle_ms=1000, clock=lambda: 0.0)
    lights.set_ws_connected(True)
    assert hw.colors[-1] == "blue"
    # A live stream with no camera/control is yellow.
    lights.set_live_stream(True)
    assert hw.colors[-1] == "yellow"
    # Camera access wins over a live stream.
    lights.set_camera_active(True)
    assert hw.colors[-1] == "orange"
    # Control active keeps the connected blue (not yellow).
    lights.set_camera_active(False)
    lights.set_control_active(True)
    assert hw.colors[-1] == "blue"
    # Disconnected wins over everything.
    lights.set_ws_connected(False)
    assert hw.colors[-1] == "deep_blue"


def test_status_lights_purple_when_node_down_red_when_offline():
    from anx_bridge.idle_police import StatusLightsController

    class _Hw:
        def __init__(self):
            self.colors = []

        def set_status_blink(self, color):
            self.colors.append(color)

    clock = {"t": 0.0}
    hw = _Hw()
    lights = StatusLightsController(
        hw, idle_ms=1000, clock=lambda: clock["t"], node_timeout_ms=3000
    )
    lights.set_ws_connected(True)
    assert hw.colors[-1] == "blue"
    # No status frame for longer than the timeout → node down → purple.
    clock["t"] = 3.5
    lights.tick()
    assert hw.colors[-1] == "purple"
    # Node is back but reports offline (no internet/registry) → red.
    lights.set_node_status("offline")
    assert hw.colors[-1] == "red"
    # Node online again → normal connected blue.
    lights.set_node_status("online")
    assert hw.colors[-1] == "blue"
    # Node stops reporting again → purple.
    clock["t"] = 7.0
    lights.tick()
    assert hw.colors[-1] == "purple"


def test_idle_police_turns_on_after_quiet():
    # Compat: IdlePoliceIndicator alias still constructs StatusLightsController.
    from anx_bridge.idle_police import IdlePoliceIndicator

    class _Hw:
        def __init__(self):
            self.modes = []

        def set_status_blink(self, color):
            self.modes.append(color)

        def set_idle_police(self, active: bool) -> None:
            self.modes.append(active)

    clock = {"t": 0.0}
    hw = _Hw()
    idle = IdlePoliceIndicator(hw, idle_ms=1000, clock=lambda: clock["t"])
    idle.set_ws_connected(False)
    assert "deep_blue" in hw.modes


def test_battery_soc_from_voltage(monkeypatch):
    from anx_bridge.power_sense import estimate_from_volts, volts_to_percent

    monkeypatch.setenv("ANX_BATT_V_EMPTY", "6.0")
    monkeypatch.setenv("ANX_BATT_V_FULL", "8.4")
    monkeypatch.setenv("ANX_BATT_WARN_PCT", "30")
    monkeypatch.setenv("ANX_BATT_CRIT_PCT", "15")

    assert volts_to_percent(8.4) == 100.0
    assert volts_to_percent(6.0) == 0.0
    assert volts_to_percent(7.2) == 50.0

    full = estimate_from_volts(8.4)
    assert full.percent == 100.0
    assert full.level == "ok"

    low = estimate_from_volts(6.2)
    assert low.percent < 15
    assert low.level == "crit"


def test_servo_slew_step_toward_rate_and_reverse():
    from anx_bridge.servo_slew import ServoSlewController, step_toward

    # Cap rate: 90°/s × 0.1s → at most 9° per step when amax=0.
    pos, vel = step_toward(0.0, 90.0, dt=0.1, vmax=90.0, vel=0.0, amax=0.0)
    assert abs(pos - 9.0) < 1e-6
    assert vel == 90.0

    # Accel limits flip: from +vmax toward opposite goal, velocity ramps down.
    pos2, vel2 = step_toward(50.0, 0.0, dt=0.1, vmax=90.0, vel=90.0, amax=360.0)
    assert vel2 < 90.0  # decelerating
    assert pos2 < 50.0 + 9.1  # did not jump

    ctrl = ServoSlewController()
    applied = []
    ctrl.set_apply(lambda ch, pwm: applied.append((ch, round(pwm, 2))))
    ctrl.sync_pos(0, 0.0)
    ctrl.set_goal(0, 90.0)
    for _ in range(5):
        ctrl.tick(dt=0.05)
    assert applied, "slew should apply intermediate PWM"
    assert applied[-1][1] < 90.0  # not instantly at goal
    # Reverse goal mid-flight — position stays continuous.
    mid = ctrl.position(0)
    ctrl.set_goal(0, 0.0)
    ctrl.tick(dt=0.05)
    assert abs(ctrl.position(0) - mid) < 20.0


def test_shoulder_pwm_native_and_slew_goal(monkeypatch):
    from anx_bridge import servo_positions as sp
    from anx_bridge import servos as sv
    from anx_bridge.servo_limits import servo_limit

    monkeypatch.setenv("ANX_SERVO_SLEW", "true")

    class _Fake:
        def __init__(self):
            self.nowPos = [0, 90, 90, 90, 90]
            self.initPos = list(self.nowPos)
            self.minPos = [0] * 8
            self.maxPos = [180] * 8
            self.goalPos = list(self.nowPos)
            self.lastPos = list(self.nowPos)
            self.bufferPos = [float(x) for x in self.nowPos]
            self.writes = []
            self.scMode = "auto"
            self.wiggleDirection = 0
            self.paused = 0

        def setPWM(self, channel, deg):
            self.nowPos[channel] = int(deg)
            self.writes.append((channel, int(deg)))

        def stopWiggle(self):
            self.paused += 1
            self.scMode = "certain"

        def pause(self):
            self.paused += 1

    sv._all_ctrls.clear()
    sv._primary_ctrl = None
    sp._ctrl = None
    sp._goals_ui.clear()
    sp._actual_ui.clear()
    sp._apply_wired = False

    fake = _Fake()
    other = _Fake()
    other.nowPos[0] = 90
    other.scMode = "wiggle"
    other.wiggleDirection = 1
    sp.bind_servo_ctrl(fake)
    sv.register_servo_ctrl(other)
    lim = servo_limit(0)
    assert not lim.invert
    # Adeept original: 0–180° range, stock mid 90° as rest.
    assert lim.rest_deg == 90
    assert lim.max_deg == 180
    assert lim.ui_to_pwm(0) == 0
    assert lim.ui_to_pwm(180) == 180
    assert lim.pwm_to_ui(90) == 90
    # No overlay clamp: the vendor range is left untouched.
    assert fake.maxPos[0] == 180
    assert other.maxPos[0] == 180

    goal = sp.set_servo_angle(0, 20)
    assert goal == 20
    from anx_bridge.servo_slew import get_slew

    get_slew().tick(dt=0.2)
    assert fake.writes, "expected slew PWM write"
    assert fake.writes[-1][0] == 0
    assert 0 < fake.writes[-1][1] <= 20
    # Sibling ctrl soft-state mirrors the write so leftover wiggle cannot chase 180°.
    assert other.nowPos[0] == fake.writes[-1][1]
    assert other.goalPos[0] == fake.writes[-1][1]
    assert other.paused >= 1

    before = sp._goals_ui[0]
    assert sp.hold_servo_action("armUp")
    assert sp._goals_ui[0] < before  # nudge toward upright 0
    mid = sp._goals_ui[0]
    assert sp.hold_servo_action("armDown")
    assert sp._goals_ui[0] > mid
    # Adeept range: 90° is a valid command (no overlay clamp).
    assert sp.set_servo_angle(0, 90, immediate=True) == 90


def test_power_history_series_uses_epoch_ms(monkeypatch):
    import time

    from anx_bridge import power_sense as ps

    monkeypatch.setenv("ANX_BATTERY_ESR_OHM", "0.15")
    with ps._lock:
        ps._history.clear()
        now = time.time()
        ps._history.append((now - 0.5, 0.25))
        ps._history.append((now - 0.1, 0.40))
    series = ps.history_series()
    assert len(series) >= 2
    assert all("a" in p and isinstance(p["t"], int) for p in series)
    assert series[-1]["t"] > 1_000_000_000_000
    assert series[0]["t"] <= series[-1]["t"]
    assert abs(series[-1]["a"] - 0.40) < 1e-6


def test_servo_boot_init_runs_then_idles(monkeypatch):
    """Wait → blink → default pose → limp; reconnect cancels before move."""
    import time

    import anx_bridge.bridge as bridge
    import anx_bridge.servo_boot as boot
    import anx_bridge.servo_positions as sp
    import anx_bridge.servos as servos

    monkeypatch.setenv("ANX_BOOT_INIT", "true")
    monkeypatch.setenv("ANX_SERVO_SLEW", "false")
    bridge._status_lights = None  # noqa: SLF001
    bridge._ws_client_count = 0  # noqa: SLF001
    servos._armed = False  # noqa: SLF001
    servos._primary_ctrl = None  # noqa: SLF001
    servos._all_ctrls.clear()  # noqa: SLF001
    sp._ctrl = None
    sp._goals_ui.clear()
    sp._actual_ui.clear()
    sp._apply_wired = False

    class _Ch:
        def __init__(self):
            self.duty_cycle = 0

    class _Fake:
        def __init__(self):
            self.pwm_servo = type("P", (), {"channels": [_Ch() for _ in range(8)]})()
            self.nowPos = [0, 90, 90, 90, 90]
            self.initPos = list(self.nowPos)
            self.minPos = [0] * 8
            self.maxPos = [180] * 8
            self.goalPos = list(self.nowPos)
            self.lastPos = list(self.nowPos)
            self.bufferPos = [float(x) for x in self.nowPos]
            self.writes = []
            self.scMode = "auto"
            self.paused = 0

        def setPWM(self, channel, deg):
            self.nowPos[channel] = int(deg)
            self.writes.append((channel, int(deg)))
            self.pwm_servo.channels[channel].duty_cycle = 2000

        def stopWiggle(self):
            self.paused += 1

        def pause(self):
            self.paused += 1

    fake = _Fake()
    sp.bind_servo_ctrl(fake)
    events = {"moved": 0, "idle": 0}

    def _move():
        events["moved"] += 1
        sp.apply_rest_pose(ctrl=fake)

    def _idle():
        events["idle"] += 1
        servos.release_servos(fake)

    monkeypatch.setattr(boot, "_move_to_default", _move)
    monkeypatch.setattr(boot, "_go_idle", _idle)
    monkeypatch.setattr(boot, "_blink_boot", lambda: None)
    monkeypatch.setattr(boot, "_control_connected", lambda: bridge.control_socket_connected())

    assert boot.schedule_boot_init(delay_s=0.05, settle_s=0.05)
    deadline = time.time() + 2.0
    while time.time() < deadline and events["idle"] < 1:
        time.sleep(0.02)
    assert events["moved"] == 1
    assert events["idle"] == 1
    assert servos.servos_armed() is False
    assert all(ch.duty_cycle == 0 for ch in fake.pwm_servo.channels)

    # Reconnect during wait aborts before move.
    events["moved"] = events["idle"] = 0
    assert boot.schedule_boot_init(delay_s=0.4, settle_s=0.05)
    time.sleep(0.05)
    bridge.set_control_socket_clients(1)
    deadline = time.time() + 1.5
    while time.time() < deadline and boot._thread is not None and boot._thread.is_alive():
        time.sleep(0.02)
    assert events["moved"] == 0
    bridge.set_control_socket_clients(0)


def test_control_socket_connected_helper(monkeypatch):
    import anx_bridge.bridge as bridge

    bridge._status_lights = None  # noqa: SLF001
    bridge._ws_client_count = 0  # noqa: SLF001
    assert bridge.control_socket_connected() is False
    bridge._ws_client_count = 2  # noqa: SLF001
    assert bridge.control_socket_connected() is True


# --- Nexus blueprint virtual controller (numeric ids) -------------------------


def _anx_map():
    return load_map(
        os.path.join(os.path.dirname(__file__), "..", "anx_bridge", "controller_map.anx.json")
    )


def test_numeric_axis_ids_drive_router():
    router = CommandRouter()
    apply_controller_message(_anx_map(), {"axes": {"1": -0.9}, "buttons": {}}, router)
    assert any(a == "wsB" and isinstance(v, int) and v > 50 for a, v in router.calls)
    assert ("forward", None) in router.calls


def test_numeric_button_ids_map_to_blueprint_actions():
    router = CommandRouter()
    apply_controller_message(_anx_map(), {"axes": {}, "buttons": {"0": True}}, router)
    assert router.last_action == "armDown"
    router = CommandRouter()
    apply_controller_message(_anx_map(), {"axes": {}, "buttons": {"5": True}}, router)
    assert router.last_action == "grab"


def test_zero_axis_releases_motion():
    router = CommandRouter()
    apply_controller_message(_anx_map(), {"axes": {"1": 0.0}, "buttons": {}}, router)
    assert ("DS", None) in router.calls
    router = CommandRouter()
    apply_controller_message(_anx_map(), {"axes": {"0": 0.0}, "buttons": {}}, router)
    assert ("TS", None) in router.calls


def test_blueprint_action_aliases():
    r = CommandRouter()
    assert r.execute("arm_up")
    assert r.last_action == "armUp"
    assert r.execute("arm_down")
    assert r.last_action == "armDown"
    assert r.execute("release")
    assert r.last_action == "loose"
    assert r.execute("stop")
    assert ("DS", None) in r.calls


# --- Lazy camera (sidecar must not hold Picamera2 forever) --------------------


def test_lazy_camera_starts_on_demand_and_stops_when_idle():
    import threading as _threading
    import types

    from anx_bridge.camera_lazy import install_lazy_camera

    class Event:
        def __init__(self):
            self._ev = _threading.Event()

        def set(self):
            self._ev.set()

        def wait(self):
            return self._ev.wait(timeout=1.0)

        def clear(self):
            self._ev.clear()

    class BaseCamera:
        thread = None
        frame = None
        last_access = 0.0
        event = Event()

        def __init__(self):
            raise AssertionError("vendor __init__ must not start the thread")

        def get_frame(self):
            BaseCamera.last_access = time.time()
            BaseCamera.event.wait()
            BaseCamera.event.clear()
            return BaseCamera.frame

        @staticmethod
        def frames():
            yield b"frame-1"

    mod = types.SimpleNamespace(BaseCamera=BaseCamera)
    install_lazy_camera(mod, idle_s=0.05)

    cam = BaseCamera()
    assert BaseCamera.thread is None, "constructing must not start the camera thread"

    frame = cam.get_frame()
    assert frame == b"frame-1"
    assert BaseCamera.thread is not None

    deadline = time.time() + 2.0
    while time.time() < deadline and BaseCamera.thread is not None:
        time.sleep(0.01)
    assert BaseCamera.thread is None, "camera thread must stop after the idle window"


def test_boot_init_default_off(monkeypatch):
    """Boot choreography is opt-in; the default must not drive servos."""
    import anx_bridge.servo_boot as boot

    monkeypatch.delenv("ANX_BOOT_INIT", raising=False)
    assert boot.boot_init_enabled() is False
    monkeypatch.setenv("ANX_BOOT_INIT", "true")
    assert boot.boot_init_enabled() is True
    monkeypatch.setenv("ANX_BOOT_INIT", "0")
    assert boot.boot_init_enabled() is False


class _FakeVendorServoCtrl:
    """Minimal stand-in for the vendor RPIservo.ServoCtrl."""

    def __init__(self):
        self.initPos = [90] * 8
        self.nowPos = [90] * 8
        self.lastPos = [90] * 8
        self.goalPos = [90] * 8
        self.bufferPos = [90.0] * 8
        self.writes = []
        self.paused = 0

    def moveInit(self):
        # Stock Adeept: drive every channel to initPos and hold.
        for i in range(8):
            self.set_angle(i, self.initPos[i])
        self.pause()

    def singleServo(self, ID, direcInput, speedSet):  # noqa: N803
        pass

    def setPWM(self, ID, PWM_input):  # noqa: N803
        self.writes.append(("setPWM", int(ID), int(PWM_input)))

    def set_angle(self, ID, angle):  # noqa: N803
        self.writes.append(("set_angle", int(ID), int(angle)))

    def pause(self):
        self.paused += 1

    def stopWiggle(self):
        self.paused += 1


def test_move_init_patch_does_not_drive_servos(monkeypatch):
    """The import-time moveInit must not slam joints to 90° on boot."""
    import types

    import anx_bridge.servos as servos

    fake_mod = types.ModuleType("RPIservo")
    fake_mod.ServoCtrl = _FakeVendorServoCtrl
    monkeypatch.setitem(sys.modules, "RPIservo", fake_mod)
    monkeypatch.setattr(servos, "_move_init_patched", False)
    servos._all_ctrls.clear()  # noqa: SLF001
    servos._primary_ctrl = None  # noqa: SLF001

    servos.install_vendor_move_init_patch()
    ctrl = fake_mod.ServoCtrl()
    ctrl.moveInit()

    assert ctrl.writes == [], "moveInit must not write PWM on boot"
    # Soft state is seeded from initPos so the first slider move ramps from OEM.
    assert ctrl.nowPos == [90] * 8
    assert ctrl.goalPos == [90] * 8


def test_cached_servo_is_per_ctrl(monkeypatch):
    """Servo objects are cached per ctrl (not by recycled id())."""
    import types

    import anx_bridge.servos as servos

    class _FakeServo:
        def __init__(self, channel, min_pulse, max_pulse, actuation_range):
            self.channel = channel
            self.angle = None

    fake_servo_mod = types.ModuleType("adafruit_motor.servo")
    fake_servo_mod.Servo = _FakeServo
    fake_motor = types.ModuleType("adafruit_motor")
    fake_motor.servo = fake_servo_mod
    monkeypatch.setitem(sys.modules, "adafruit_motor", fake_motor)
    monkeypatch.setitem(sys.modules, "adafruit_motor.servo", fake_servo_mod)

    class _Ch:
        pass

    class _Ctrl:
        def __init__(self):
            self.pwm_servo = type("P", (), {"channels": [_Ch() for _ in range(8)]})()

    a = _Ctrl()
    b = _Ctrl()
    a1 = servos._cached_servo(a, 0)
    a2 = servos._cached_servo(a, 0)
    b1 = servos._cached_servo(b, 0)
    assert a1 is a2, "same ctrl/channel must reuse one Servo"
    assert a1 is not b1, "different ctrls must not share a Servo"
    assert a1.channel is a.pwm_servo.channels[0]
    assert b1.channel is b.pwm_servo.channels[0]


class _ControlFakeCtrl:
    def __init__(self):
        self.pwm_servo = type("P", (), {"channels": [_ControlCh() for _ in range(8)]})()
        self.initPos = [90] * 8
        self.nowPos = [90] * 8
        self.lastPos = [90] * 8
        self.goalPos = [90] * 8
        self.bufferPos = [90.0] * 8
        self.writes = []
        self.paused = 0

    def setPWM(self, channel, deg):
        self.nowPos[channel] = int(deg)
        self.writes.append((int(channel), int(deg)))
        self.pwm_servo.channels[channel].duty_cycle = 2000

    def stopWiggle(self):
        self.paused += 1

    def pause(self):
        self.paused += 1


class _ControlCh:
    def __init__(self):
        self.duty_cycle = 0


def _reset_control(monkeypatch):
    import anx_bridge.control_state as cs
    import anx_bridge.servo_positions as sp
    import anx_bridge.servos as servos
    from anx_bridge.servo_stall import get_stall_guard

    servos._armed = False  # noqa: SLF001
    servos._primary_ctrl = None  # noqa: SLF001
    servos._all_ctrls.clear()  # noqa: SLF001
    sp._ctrl = None
    sp._goals_ui.clear()
    sp._actual_ui.clear()
    sp._apply_wired = False
    cs._powered = False  # noqa: SLF001
    get_stall_guard().reset()
    monkeypatch.setenv("ANX_SERVO_SLEW", "false")
    return cs, sp, servos


def test_arm_control_drives_to_init_and_streams(monkeypatch):
    """Arming a control session drives servos to the OEM init pose."""
    cs, sp, servos = _reset_control(monkeypatch)
    fake = _ControlFakeCtrl()
    sp.bind_servo_ctrl(fake)

    assert cs.is_control_powered() is False
    assert cs.arm_control(ctrl=fake) is True
    assert cs.is_control_powered() is True
    assert servos.servos_armed() is True
    # Every channel was driven to the OEM init pose (90°).
    assert fake.writes, "arm must drive servos to init"
    assert all(deg == 90 for _, deg in fake.writes)

    # Live slider values still stream after arming.
    fake.writes.clear()
    assert sp.set_servo_angle(0, 40, ctrl=fake, immediate=True) == 40
    assert fake.writes[-1] == (0, 40)


def test_arm_control_refuses_when_stall_latched(monkeypatch):
    cs, sp, servos = _reset_control(monkeypatch)
    from anx_bridge.servo_stall import get_stall_guard

    fake = _ControlFakeCtrl()
    sp.bind_servo_ctrl(fake)
    guard = get_stall_guard()
    # Force a latch by observing a sustained surge while armed.
    guard.threshold_a = 1.0
    guard.hold_s = 0.0
    guard.cooldown_s = 0.0
    assert guard.observe(5.0, True) is True

    assert cs.arm_control(ctrl=fake) is False
    assert cs.is_control_powered() is False
    assert fake.writes == [], "a latched stall must block arming"


def test_release_control_limps(monkeypatch):
    cs, sp, servos = _reset_control(monkeypatch)
    fake = _ControlFakeCtrl()
    sp.bind_servo_ctrl(fake)
    cs.arm_control(ctrl=fake)
    assert cs.is_control_powered() is True

    cs.release_control(ctrl=fake)
    assert cs.is_control_powered() is False
    assert servos.servos_armed() is False
    assert all(ch.duty_cycle == 0 for ch in fake.pwm_servo.channels)


def test_note_ui_control_arms_on_first_command(monkeypatch):
    """The first command of a Nexus control session arms + inits the servos."""
    import anx_bridge.bridge as bridge
    import anx_bridge.control_state as cs

    cs, sp, servos = _reset_control(monkeypatch)
    fake = _ControlFakeCtrl()
    sp.bind_servo_ctrl(fake)
    bridge._status_lights = None  # noqa: SLF001

    assert cs.is_control_powered() is False
    bridge.note_ui_control(arm_servos=True)
    assert cs.is_control_powered() is True
    assert fake.writes and all(deg == 90 for _, deg in fake.writes)


def test_servo_stall_auto_clears_after_cooldown():
    """A transient surge must not block control forever: the latch clears once
    the current has been back to normal for auto_clear_s."""
    from anx_bridge.servo_stall import ServoStallGuard

    guard = ServoStallGuard(threshold_a=1.0, hold_s=0.0, cooldown_s=0.0, auto_clear_s=0.05)
    assert guard.observe(5.0, True) is True
    assert guard.error() is not None
    # Current back to normal but not yet long enough → still latched.
    assert guard.observe(0.1, False) is False
    assert guard.error() is not None
    time.sleep(0.06)
    assert guard.observe(0.1, False) is False
    assert guard.error() is None


def test_servo_stall_auto_clear_disabled_stays_latched():
    from anx_bridge.servo_stall import ServoStallGuard

    guard = ServoStallGuard(threshold_a=1.0, hold_s=0.0, cooldown_s=0.0, auto_clear_s=0.0)
    assert guard.observe(5.0, True) is True
    time.sleep(0.02)
    assert guard.observe(0.1, False) is False
    assert guard.error() is not None


def test_camera_tilt_nudges_by_step(monkeypatch):
    """Camera up/down nudge by ANX_CAMERA_TILT_STEP_DEG (slow wheel tilt)."""
    import anx_bridge.servo_positions as sp
    import anx_bridge.servos as servos

    class _Ch:
        def __init__(self):
            self.duty_cycle = 0

    class _Fake:
        def __init__(self):
            self.pwm_servo = type("P", (), {"channels": [_Ch() for _ in range(8)]})()
            self.nowPos = [90] * 8
            self.initPos = [90] * 8
            self.minPos = [0] * 8
            self.maxPos = [180] * 8
            self.goalPos = [90] * 8
            self.lastPos = [90] * 8
            self.bufferPos = [90.0] * 8
            self.writes = []
            self.paused = 0

        def setPWM(self, channel, deg):
            self.nowPos[channel] = int(deg)
            self.writes.append((int(channel), int(deg)))

        def stopWiggle(self):
            self.paused += 1

        def pause(self):
            self.paused += 1

    monkeypatch.setenv("ANX_SERVO_SLEW", "false")
    monkeypatch.setenv("ANX_CAMERA_TILT_STEP_DEG", "2")
    servos._armed = False  # noqa: SLF001
    servos._primary_ctrl = None  # noqa: SLF001
    servos._all_ctrls.clear()  # noqa: SLF001
    sp._ctrl = None
    sp._goals_ui.clear()
    sp._actual_ui.clear()
    sp._apply_wired = False
    fake = _Fake()
    sp.bind_servo_ctrl(fake)
    assert sp.set_servo_angle(4, 90, ctrl=fake, immediate=True) == 90
    assert sp.hold_servo_action("up")
    assert sp._goals_ui[4] == 88
    assert sp.hold_servo_action("down")
    assert sp._goals_ui[4] == 90
