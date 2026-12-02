"""WS2812 status lights: red blink when control socket is down, blue when connected.

Vendor Robot HAT has no sleep mode. We drive the strip via overlay blink patterns
(without editing vendor ``robotLight``). Explicit light commands (``police``,
``police_off``, breath, etc.) temporarily override; after idle while the socket
is disconnected we always return to red blink.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

MODE_RED = "red"
MODE_BLUE = "blue"
# Calm "not connected" colour (deep blue) instead of the alarming red blink.
MODE_DEEP_BLUE = "deep_blue"
# Camera is being accessed.
MODE_ORANGE = "orange"
# A live stream (metrics/stream) is active but no camera/control.
MODE_YELLOW = "yellow"
# Asset node is up but offline (no internet / registry heartbeat).
MODE_OFFLINE = "red"
# Asset node is down (no status frame at all).
MODE_NODE_DOWN = "purple"


class StatusLightsController:
    """Auto red/blue blink from control-socket + idle; manual commands override."""

    def __init__(
        self,
        hardware: Any,
        *,
        idle_ms: int = 3000,
        enabled: bool = True,
        clock: Optional[Any] = None,
        node_timeout_ms: int = 5000,
    ):
        self._hw = hardware
        self._idle_s = max(0.2, idle_ms / 1000.0)
        self._enabled = bool(enabled)
        self._clock = clock or time.monotonic
        self._last_control = self._clock()
        self._ws_connected = False
        self._manual = False
        self._applied: Optional[str] = None
        # Live activity flags reported by the asset node over MQTT.
        self._camera_active = False
        self._live_stream = False
        self._control_active = False
        # Asset-node liveness: a status frame arrives every second while the
        # node is up. No frame for `node_timeout_s` means the container is down.
        self._node_timeout_s = max(1.0, node_timeout_ms / 1000.0)
        self._started_at = self._clock()
        self._last_node_status: Optional[float] = None
        self._node_offline = False

    @property
    def ws_connected(self) -> bool:
        return self._ws_connected

    @property
    def manual(self) -> bool:
        return self._manual

    @property
    def applied(self) -> Optional[str]:
        return self._applied

    def set_ws_connected(self, connected: bool) -> None:
        if not self._enabled:
            return
        connected = bool(connected)
        if self._ws_connected == connected and not self._manual:
            # Still re-assert auto mode if we never applied yet.
            if self._applied is None:
                self._apply_auto(force=True)
            return
        self._ws_connected = connected
        if not self._manual:
            self._apply_auto(force=True)
        elif not connected:
            # Disconnected: drop manual override on next idle tick → red.
            pass

    def note_control(self) -> None:
        if not self._enabled:
            return
        self._last_control = self._clock()

    def set_camera_active(self, active: bool) -> None:
        """A camera is being accessed (orange)."""
        if not self._enabled:
            return
        self._camera_active = bool(active)
        if not self._manual:
            self._apply_auto(force=True)

    def set_live_stream(self, active: bool) -> None:
        """A live stream (metrics/stream) is active (yellow when no camera/control)."""
        if not self._enabled:
            return
        self._live_stream = bool(active)
        if not self._manual:
            self._apply_auto(force=True)

    def set_control_active(self, active: bool) -> None:
        """A control session is active (keeps the connected blue, not yellow)."""
        if not self._enabled:
            return
        self._control_active = bool(active)
        if not self._manual:
            self._apply_auto(force=True)

    def set_node_status(self, connectivity: Optional[str]) -> None:
        """The asset node published a status frame (it is up).

        ``connectivity`` is the node's internet/registry state
        (``online`` / ``degraded`` / ``offline`` / …). ``offline`` shows a
        distinct colour so "node up but no uplink" is not confused with
        "node down".
        """
        if not self._enabled:
            return
        self._last_node_status = self._clock()
        self._node_offline = str(connectivity or "").strip().lower() == "offline"
        if not self._manual:
            self._apply_auto(force=True)

    def _node_down(self, now: float) -> bool:
        ref = self._last_node_status if self._last_node_status is not None else self._started_at
        return (now - ref) > self._node_timeout_s

    def note_light_override(self) -> None:
        """Any explicit light command (police / police_off / …)."""
        if not self._enabled:
            return
        self._manual = True
        self._last_control = self._clock()
        self._applied = "manual"

    def note_police_command(self, on: bool) -> None:
        """Compat for callers that still pass police on/off."""
        self.note_light_override()
        if not on:
            # police_off: resume auto after idle window from now.
            self._last_control = self._clock()

    def tick(self, now: float | None = None) -> None:
        if not self._enabled:
            return
        now = self._clock() if now is None else now
        idle = (now - self._last_control) >= self._idle_s
        if self._manual:
            if idle:
                self._manual = False
                self._apply_auto(force=True)
            return
        # Always keep unpaired=red / paired=blue applied (do not wait for idle).
        desired = self._desired(now)
        self._apply_auto(force=self._applied != desired)

    def _desired(self, now: Optional[float] = None) -> str:
        now = self._clock() if now is None else now
        # Node down (no status frame) is the strongest signal: purple.
        if self._node_down(now):
            return MODE_NODE_DOWN
        # Node up but offline (no internet/registry): red.
        if self._node_offline:
            return MODE_OFFLINE
        # Disconnected = deep blue (calm). Connected: camera = orange, a live
        # stream with no camera/control = yellow, otherwise blue.
        if not self._ws_connected:
            return MODE_DEEP_BLUE
        if self._camera_active:
            return MODE_ORANGE
        if self._live_stream and not self._control_active:
            return MODE_YELLOW
        return MODE_BLUE

    def _apply_auto(self, *, force: bool) -> None:
        desired = self._desired()
        if not force and self._applied == desired:
            return
        try:
            if hasattr(self._hw, "set_status_blink"):
                self._hw.set_status_blink(desired)
            else:
                logger.debug("status lights: hardware has no set_status_blink")
                return
            self._applied = desired
            logger.info(
                "status lights auto %s (ws_connected=%s)",
                desired,
                self._ws_connected,
            )
        except Exception:
            logger.exception("status lights apply failed (%s)", desired)


# Backwards-compatible name used by older imports/tests.
IdlePoliceIndicator = StatusLightsController
