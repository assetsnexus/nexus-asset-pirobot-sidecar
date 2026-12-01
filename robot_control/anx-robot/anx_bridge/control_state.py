"""Physical control state: armed (remote-control session) vs released (limp).

OEM behaviour: when a control session starts, drive the servos to their OEM
init positions and then follow live slider / remote-control values. When the
session ends (or a safety error latches), release the servos (limp).

A control session is:

* the Python UI control WebSocket — every streaming/live session there is a
  remote-control session, or
* a Nexus remote-control session, which reaches the sidecar as MQTT control
  commands (``note_ui_control`` is called on each one).

The state is exposed as ``control_powered`` in telemetry so the asset/blueprint
can distinguish physical control from live-only metrics/camera.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any

logger = logging.getLogger(__name__)

_lock = threading.RLock()
_powered = False


def _init_pose_enabled() -> bool:
    """Drive to the OEM init pose when a control session arms (default on)."""
    raw = os.environ.get("ANX_CONTROL_INIT_POSE", "true").strip().lower()
    return raw not in ("0", "false", "no", "off")


def is_control_powered() -> bool:
    with _lock:
        return _powered


def arm_control(*, ctrl: Any = None, move_to_init: bool | None = None) -> bool:
    """Arm servos for physical control and drive them to the OEM init pose.

    Returns ``False`` (and stays released) if a safety error is latched.
    """
    global _powered
    from .servo_stall import servo_stall_error

    err = servo_stall_error()
    if err:
        logger.warning("arm refused: safety error latched (%s)", err.get("code"))
        return False
    from .servos import ensure_servos_armed, primary_servo_ctrl

    if ctrl is None:
        ctrl = primary_servo_ctrl()
    if ctrl is None:
        logger.warning("arm refused: no servo controller bound")
        return False
    ensure_servos_armed(ctrl, park_arm=False)
    do_init = _init_pose_enabled() if move_to_init is None else bool(move_to_init)
    if do_init:
        try:
            from .servo_positions import calibrate_servos

            calibrate_servos(ctrl=ctrl)
        except Exception:
            logger.exception("arm: move to OEM init pose failed")
    with _lock:
        _powered = True
    logger.info(
        "control armed (servos at OEM init=%s, streaming live)", "yes" if do_init else "no"
    )
    return True


def release_control(*, ctrl: Any = None) -> None:
    """Drop servo torque (limp) and mark physical control off."""
    global _powered
    from .servos import release_servos

    release_servos(ctrl)
    with _lock:
        _powered = False
    logger.info("control released (servos limp)")


def control_state_payload() -> dict:
    from .servo_stall import servo_stall_error

    return {"powered": is_control_powered(), "error": servo_stall_error()}
