"""Servo idle gate for the RaspTank overlay (vendor RPIservo is not edited).

Stock ``moveInit()`` drives every channel to mid (90°). Holding torque against
a mechanical stop overheats servos. Policy:

1. Boot / disconnect / process exit → **PWM off** (limp), never hold a rest pose.
2. Connect does **not** park — first motion/slider command enables PWM.
3. ``home`` releases PWM instead of driving init angles into the stops.
"""
from __future__ import annotations

import atexit
import logging
import os
import signal
import threading
from typing import Any, Iterable, List, Optional

logger = logging.getLogger(__name__)

ARM_CHANNEL = 0
SERVO_CHANNELS = 8
# Stock mid (90°) stalls the shoulder forward. Init must aim 90° the other way
# (0°) — never drive/hold 90° or 180° on channel 0.
_DEFAULT_ARM_REST_DEG = 0

_armed = False
_primary_ctrl: Any = None
_all_ctrls: List[Any] = []
_hooks_installed = False
_move_init_patched = False
_release_lock = threading.Lock()
# Vendor `set_angle` builds a new adafruit `servo.Servo` on every call (several
# I2C writes). At the 40 Hz slew rate that saturates the bus and makes slider
# moves lag. Cache one Servo object per (ctrl, channel) and reuse it.
_servo_obj_cache: dict[tuple[int, int], Any] = {}
_servo_obj_lock = threading.Lock()


def _cached_servo(ctrl: Any, channel: int) -> Any:
    key = (id(ctrl), int(channel))
    with _servo_obj_lock:
        obj = _servo_obj_cache.get(key)
        if obj is not None:
            return obj
    from adafruit_motor import servo as _servo_mod

    obj = _servo_mod.Servo(
        ctrl.pwm_servo.channels[int(channel)],
        min_pulse=500,
        max_pulse=2400,
        actuation_range=180,
    )
    with _servo_obj_lock:
        _servo_obj_cache[key] = obj
    return obj


def arm_rest_deg() -> int:
    raw = os.environ.get("ANX_ARM_REST_DEG", str(_DEFAULT_ARM_REST_DEG)).strip()
    try:
        deg = int(raw)
    except ValueError:
        logger.warning(
            "ANX_ARM_REST_DEG=%r invalid; using %s", raw, _DEFAULT_ARM_REST_DEG
        )
        return _DEFAULT_ARM_REST_DEG
    return max(0, min(180, deg))


def servos_armed() -> bool:
    return _armed


def register_servo_ctrl(servo_ctrl: Any) -> None:
    """Remember live ServoCtrl instance(s) that share the PCA9685."""
    global _primary_ctrl
    if servo_ctrl is None:
        return
    _primary_ctrl = servo_ctrl
    if servo_ctrl not in _all_ctrls:
        _all_ctrls.append(servo_ctrl)
    apply_shoulder_endstops(servo_ctrl)


def all_servo_ctrls() -> List[Any]:
    return [c for c in _all_ctrls if c is not None]


def apply_shoulder_endstops(ctrl: Any = None) -> None:
    """Clamp PCA channel-0 software stops to overlay shoulder limits.

    Vendor defaults are 0–180°. A leftover ``wiggle`` thread will drive to
    ``maxPos[0]`` and stall the horn past the mechanical stop. Keep every
    registered ServoCtrl's ch0 window inside the safe overlay range.
    """
    try:
        from .servo_limits import servo_limit

        lim = servo_limit(ARM_CHANNEL)
    except Exception:
        return
    targets = [ctrl] if ctrl is not None else all_servo_ctrls()
    for sc in targets:
        if sc is None:
            continue
        try:
            if hasattr(sc, "minPos") and len(sc.minPos) > ARM_CHANNEL:
                sc.minPos[ARM_CHANNEL] = int(lim.min_deg)
            if hasattr(sc, "maxPos") and len(sc.maxPos) > ARM_CHANNEL:
                sc.maxPos[ARM_CHANNEL] = int(lim.max_deg)
            if hasattr(sc, "initPos") and len(sc.initPos) > ARM_CHANNEL:
                # Never leave stock mid (90°) as the init target for shoulder.
                if int(sc.initPos[ARM_CHANNEL]) > lim.max_deg:
                    sc.initPos[ARM_CHANNEL] = int(lim.rest_deg)
        except Exception:
            logger.debug("apply_shoulder_endstops failed", exc_info=True)


def sync_channel_soft_state(channel: int, pwm_deg: int) -> None:
    """Mirror software position on every ServoCtrl without extra PCA writes.

    Adeept keeps 5–6 controllers on one PCA9685. Absolute writes go through the
    bound ctrl; other instances must not keep a stale goal/buffer that a later
    resume/wiggle would chase past the endstop.
    """
    pwm_i = int(pwm_deg)
    for sc in all_servo_ctrls():
        try:
            if hasattr(sc, "nowPos") and len(sc.nowPos) > channel:
                sc.nowPos[channel] = pwm_i
            if hasattr(sc, "lastPos") and len(sc.lastPos) > channel:
                sc.lastPos[channel] = pwm_i
            if hasattr(sc, "goalPos") and len(sc.goalPos) > channel:
                sc.goalPos[channel] = pwm_i
            if hasattr(sc, "bufferPos") and len(sc.bufferPos) > channel:
                sc.bufferPos[channel] = float(pwm_i)
        except Exception:
            logger.debug("sync_channel_soft_state ch%s failed", channel, exc_info=True)


def stop_all_wiggle() -> None:
    """Pause every vendor ServoCtrl thread.

    Adeept creates several ``ServoCtrl`` instances (scGear, H1_sc, …) that all
    talk to the same PCA9685. One thread left in ``wiggle`` mode will keep
    writing channel 0 toward 180° and fight absolute slider/hold commands.
    """
    apply_shoulder_endstops()
    for ctrl in all_servo_ctrls():
        try:
            if hasattr(ctrl, "stopWiggle"):
                ctrl.stopWiggle()
            elif hasattr(ctrl, "pause"):
                ctrl.pause()
            # Do NOT switch to 'auto' — that resumes moveAuto toward goalPos
            # (often stock mid/180) the next time the thread is resumed.
            if hasattr(ctrl, "scMode") and getattr(ctrl, "scMode", None) == "wiggle":
                ctrl.scMode = "certain"
            if hasattr(ctrl, "wiggleDirection"):
                ctrl.wiggleDirection = 0
        except Exception:
            logger.debug("stop_all_wiggle on ctrl failed", exc_info=True)


def _release_one(ctrl: Any, *, channels: int) -> int:
    pwm = getattr(ctrl, "pwm_servo", None)
    if pwm is None:
        return 0
    released = 0
    for i in range(channels):
        try:
            pwm.channels[i].duty_cycle = 0
            released += 1
        except Exception as exc:
            logger.debug("release channel %s failed: %s", i, exc)
    # Soft-sleep the chip when possible so carriers drop completely.
    try:
        if hasattr(pwm, "deinit"):
            # Keep the object usable: prefer MODE1 sleep over full deinit.
            pass
        # adafruit_pca9685 exposes .channels; some builds have .chip
        chip = getattr(pwm, "_pca", None) or getattr(pwm, "pca", None) or pwm
        if hasattr(chip, "mode1"):
            # not always writable the same way across versions
            pass
    except Exception:
        logger.debug("pca soft-sleep skipped", exc_info=True)
    if hasattr(ctrl, "pause"):
        try:
            flag = getattr(ctrl, "_ServoCtrl__flag", None)
            if flag is not None:
                flag.clear()
            else:
                ctrl.pause()
        except Exception:
            pass
    return released


def release_servos(servo_ctrl: Any = None, *, channels: int = SERVO_CHANNELS) -> None:
    """Drop PWM on servo channels so motors go limp (no holding torque)."""
    global _armed
    try:
        from .servo_positions import freeze_all_servos

        freeze_all_servos()
    except Exception:
        logger.debug("freeze_all_servos before release failed", exc_info=True)
    with _release_lock:
        targets: List[Any]
        if servo_ctrl is not None:
            targets = [servo_ctrl]
            register_servo_ctrl(servo_ctrl)
        else:
            targets = [c for c in _all_ctrls if c is not None]
            if not targets and _primary_ctrl is not None:
                targets = [_primary_ctrl]
        if not targets:
            logger.debug("release_servos: no pwm_servo ctrl registered")
            return
        total = 0
        for ctrl in targets:
            total += _release_one(ctrl, channels=channels)
        _armed = False
        logger.info(
            "servos released (PWM off, %s channel-ops across %s ctrl(s)) — limp",
            total,
            len(targets),
        )


def park_arm_upright(servo_ctrl: Any, deg: int | None = None) -> None:
    """Explicit shoulder park only (sliders/home callers). Avoid on connect/boot."""
    if servo_ctrl is None:
        return
    target = arm_rest_deg() if deg is None else max(0, min(180, int(deg)))
    try:
        before = None
        if hasattr(servo_ctrl, "nowPos") and len(servo_ctrl.nowPos) > ARM_CHANNEL:
            before = servo_ctrl.nowPos[ARM_CHANNEL]
        if hasattr(servo_ctrl, "initPos") and len(servo_ctrl.initPos) > ARM_CHANNEL:
            servo_ctrl.initPos[ARM_CHANNEL] = target
        if hasattr(servo_ctrl, "setPWM"):
            servo_ctrl.setPWM(ARM_CHANNEL, target)
        elif hasattr(servo_ctrl, "set_angle"):
            servo_ctrl.set_angle(ARM_CHANNEL, target)
        else:
            logger.warning("servo ctrl has no setPWM/set_angle; cannot park arm")
            return
        after = None
        if hasattr(servo_ctrl, "nowPos") and len(servo_ctrl.nowPos) > ARM_CHANNEL:
            after = servo_ctrl.nowPos[ARM_CHANNEL]
        logger.info(
            "parked arm servo (ch%d) at %s° (was %s → now %s)",
            ARM_CHANNEL,
            target,
            before,
            after,
        )
    except Exception:
        logger.exception("failed to park arm servo at %s°", target)


def ensure_servos_armed(servo_ctrl: Any = None, *, park_arm: bool = False) -> None:
    """Mark servos usable. Does not hold a rest pose unless park_arm=True."""
    global _armed
    ctrl = servo_ctrl if servo_ctrl is not None else _primary_ctrl
    if ctrl is None:
        return
    register_servo_ctrl(ctrl)
    if _armed:
        return
    if park_arm:
        park_arm_upright(ctrl, deg=arm_rest_deg())
    _armed = True
    logger.info("servos armed for control (park_arm=%s)", park_arm)


def release_servos_if_idle(*, connected: bool) -> None:
    """When the UI socket is down, drop holding torque again."""
    if connected:
        return
    if not _armed:
        # Still force PWM off — vendor may have left channels hot.
        release_servos(_primary_ctrl)
        return
    release_servos(_primary_ctrl)


def park_arm_on_controllers(controllers: Iterable[Any], deg: int | None = None) -> None:
    """Legacy helper — prefer ensure_servos_armed / release_servos."""
    for ctrl in controllers:
        if ctrl is None:
            continue
        register_servo_ctrl(ctrl)
        park_arm_upright(ctrl, deg=deg)
        return


def release_on_controllers(controllers: Iterable[Any]) -> None:
    for ctrl in controllers:
        if ctrl is None:
            continue
        register_servo_ctrl(ctrl)
    release_servos()


def install_shutdown_release_hooks() -> None:
    """Ensure docker stop / SIGTERM / process exit drops PWM (no hot hold)."""
    global _hooks_installed
    if _hooks_installed:
        return
    _hooks_installed = True

    def _hook(*_args) -> None:
        try:
            release_servos()
        except Exception:
            logger.exception("shutdown servo release failed")

    atexit.register(_hook)
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            prev = signal.getsignal(sig)

            def _handler(signum, frame, _prev=prev, _sig=sig):
                _hook()
                if callable(_prev) and _prev not in (signal.SIG_DFL, signal.SIG_IGN):
                    _prev(signum, frame)
                elif _prev == signal.SIG_DFL:
                    signal.signal(signum, signal.SIG_DFL)
                    os.kill(os.getpid(), signum)

            signal.signal(sig, _handler)
        except Exception:
            logger.debug("could not install %s release hook", sig, exc_info=True)
    logger.info("servo release hooks installed (atexit + SIGTERM/SIGINT)")


def install_vendor_move_init_patch() -> None:
    """Patch vendor ``ServoCtrl.moveInit`` + ``singleServo`` before webServer imports.

    Stock ``moveInit()`` drives every channel to mid (90°) and **holds** PWM.
    On this tank that jams the shoulder forward and melts the servo. We:

    * rewrite shoulder ``initPos`` / goals to ``ANX_ARM_REST_DEG`` (default 0°)
    * clamp ch0 software endstops
    * **skip PCA writes in moveInit** (no hold at import)
    * redirect ``singleServo`` arm wiggle through overlay nudges

    Physical settle is ``servo_boot``: wait (default 3 s for reconnect) → blink →
    move to default rest → limp. A control-socket connect cancels that sequence.
    """
    global _move_init_patched
    if _move_init_patched:
        return
    try:
        import RPIservo
    except Exception as exc:
        logger.warning("cannot patch RPIservo (%s)", exc)
        return

    rest = arm_rest_deg()
    try:
        # Module-level defaults used when ServoCtrl builds initPos.
        if hasattr(RPIservo, "init_pwm0"):
            RPIservo.init_pwm0 = rest
    except Exception:
        logger.debug("could not set RPIservo.init_pwm0", exc_info=True)

    if not hasattr(RPIservo, "ServoCtrl"):
        return
    orig_move_init = RPIservo.ServoCtrl.moveInit  # kept for reference / future fallback
    _ = orig_move_init
    orig_single = getattr(RPIservo.ServoCtrl, "singleServo", None)
    orig_set_pwm = getattr(RPIservo.ServoCtrl, "setPWM", None)
    orig_set_angle = getattr(RPIservo.ServoCtrl, "set_angle", None)

    def move_init_safe(self, *args, **kwargs):
        """Soft-align rest targets; do not hold PWM (boot sequence moves later)."""
        rest = arm_rest_deg()
        try:
            if hasattr(self, "initPos") and len(self.initPos) > ARM_CHANNEL:
                self.initPos[ARM_CHANNEL] = rest
            for attr in ("goalPos", "nowPos", "lastPos", "bufferPos"):
                arr = getattr(self, attr, None)
                if arr is not None and len(arr) > ARM_CHANNEL:
                    arr[ARM_CHANNEL] = float(rest) if attr == "bufferPos" else int(rest)
            # Align non-shoulder goals to initPos without energizing yet — boot
            # choreography performs the real move after the reconnect grace window.
            for i in range(min(len(getattr(self, "initPos", [])), 8)):
                if i == ARM_CHANNEL:
                    continue
                for attr in ("goalPos", "nowPos", "lastPos"):
                    arr = getattr(self, attr, None)
                    if arr is not None and len(arr) > i:
                        arr[i] = int(self.initPos[i])
                buf = getattr(self, "bufferPos", None)
                if buf is not None and len(buf) > i:
                    buf[i] = float(self.initPos[i])
        except Exception:
            logger.debug("moveInit soft-state rewrite failed", exc_info=True)
        register_servo_ctrl(self)
        apply_shoulder_endstops(self)
        stop_all_wiggle()
        # Intentionally skip orig_move_init PCA writes — holding mid/rest at
        # import melts the shoulder. schedule_boot_init() drives rest later.
        try:
            if hasattr(self, "pause"):
                self.pause()
            if hasattr(self, "scMode"):
                self.scMode = "certain"
        except Exception:
            logger.debug("moveInit pause failed", exc_info=True)
        release_servos(self)
        logger.info(
            "moveInit patched: soft rest=%s° (no PWM hold); boot init will move later",
            rest,
        )

    def single_servo_safe(self, ID, direcInput, speedSet):
        register_servo_ctrl(self)
        stop_all_wiggle()
        try:
            from .servo_positions import nudge_servo_from_vendor

            if nudge_servo_from_vendor(int(ID), int(direcInput)):
                return
        except Exception:
            logger.debug("overlay nudge from singleServo failed", exc_info=True)
        # Non-arm channels / fallback: still avoid multi-ctrl fights.
        if orig_single is not None:
            stop_all_wiggle()
            return orig_single(self, ID, direcInput, speedSet)

    def set_pwm_safe(self, ID, PWM_input):
        register_servo_ctrl(self)
        pwm = int(PWM_input)
        if int(ID) == ARM_CHANNEL:
            try:
                from .servo_limits import servo_limit

                pwm = servo_limit(ARM_CHANNEL).clamp(pwm)
            except Exception:
                pwm = max(0, min(35, pwm))
            apply_shoulder_endstops(self)
        if orig_set_pwm is not None:
            orig_set_pwm(self, ID, pwm)
        sync_channel_soft_state(int(ID), pwm)

    def set_angle_safe(self, ID, angle_input):
        register_servo_ctrl(self)
        angle = int(round(float(angle_input)))
        if int(ID) == ARM_CHANNEL:
            try:
                from .servo_limits import servo_limit

                angle = servo_limit(ARM_CHANNEL).clamp(angle)
            except Exception:
                angle = max(0, min(35, angle))
            apply_shoulder_endstops(self)
        # Reuse the cached Servo object (the vendor builds a new one per call).
        try:
            _cached_servo(self, int(ID)).angle = angle
        except Exception:
            if orig_set_angle is not None:
                orig_set_angle(self, ID, angle)
        sync_channel_soft_state(int(ID), angle)

    RPIservo.ServoCtrl.moveInit = move_init_safe  # type: ignore[method-assign]
    if orig_single is not None:
        RPIservo.ServoCtrl.singleServo = single_servo_safe  # type: ignore[method-assign]
    if orig_set_pwm is not None:
        RPIservo.ServoCtrl.setPWM = set_pwm_safe  # type: ignore[method-assign]
    if orig_set_angle is not None:
        RPIservo.ServoCtrl.set_angle = set_angle_safe  # type: ignore[method-assign]
    _move_init_patched = True
    logger.info(
        "patched RPIservo.ServoCtrl.moveInit + singleServo + setPWM/set_angle "
        "(shoulder rest=%s°, max clamped; PWM released after moveInit)",
        rest,
    )
