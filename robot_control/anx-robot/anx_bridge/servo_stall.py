"""Servo stall / deadlock guard.

The HAT has no per-servo shunt: the only current is the pack total (estimated
from voltage sag by ``power_sense``). A locked servo (mechanical stop, jammed
arm) draws a sustained surge. When the pack current stays above a threshold
while the servos are armed, treat it as a stall:

* release the servos (drop torque so the servo does not cook),
* latch an error code (``servo_stall``) that the UI/blueprint can surface,
* require an explicit reset before control is re-enabled.

This is the robot-side half of the generic safety model: the blueprint owns the
rule/error-code mapping, the sidecar owns the physical reaction.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

_DEFAULT_THRESHOLD_A = 2.5
_DEFAULT_HOLD_S = 3.0
_DEFAULT_COOLDOWN_S = 3.0
# After a latch, clear automatically once the pack current has stayed below the
# threshold this long. A transient surge (a brief jam) must not block control
# forever; a persistent jam re-latches immediately. 0 disables auto-clear.
_DEFAULT_AUTO_CLEAR_S = 15.0


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("%s=%r invalid; using %s", name, raw, default)
        return default


class ServoStallGuard:
    """Latch a stall when the pack current stays high while servos are armed."""

    def __init__(
        self,
        *,
        threshold_a: Optional[float] = None,
        hold_s: Optional[float] = None,
        cooldown_s: Optional[float] = None,
        auto_clear_s: Optional[float] = None,
    ) -> None:
        self.threshold_a = (
            threshold_a
            if threshold_a is not None
            else _env_float("ANX_SERVO_STALL_A", _DEFAULT_THRESHOLD_A)
        )
        self.hold_s = (
            hold_s if hold_s is not None else _env_float("ANX_SERVO_STALL_HOLD_S", _DEFAULT_HOLD_S)
        )
        self.cooldown_s = (
            cooldown_s
            if cooldown_s is not None
            else _env_float("ANX_SERVO_STALL_COOLDOWN_S", _DEFAULT_COOLDOWN_S)
        )
        self.auto_clear_s = (
            auto_clear_s
            if auto_clear_s is not None
            else _env_float("ANX_SERVO_STALL_AUTO_CLEAR_S", _DEFAULT_AUTO_CLEAR_S)
        )
        self._lock = threading.Lock()
        self._over_since: Optional[float] = None
        self._error: Optional[dict] = None
        self._last_trip: float = 0.0
        self._recovered_since: Optional[float] = None

    def observe(self, current_a: Optional[float], armed: bool) -> bool:
        """Feed one current sample. Returns True on the transition into a stall."""
        if current_a is None:
            with self._lock:
                self._over_since = None
            return False
        now = time.monotonic()
        with self._lock:
            if self._error is not None:
                # Auto-clear once the current has been back to normal long enough.
                if self.auto_clear_s > 0 and current_a < self.threshold_a:
                    if self._recovered_since is None:
                        self._recovered_since = now
                    elif now - self._recovered_since >= self.auto_clear_s:
                        self._error = None
                        self._recovered_since = None
                        logger.info(
                            "servo stall auto-cleared after %.1fs below %.2fA",
                            self.auto_clear_s,
                            self.threshold_a,
                        )
                else:
                    self._recovered_since = None
                return False
            if not armed:
                self._over_since = None
                return False
            if current_a < self.threshold_a:
                self._over_since = None
                return False
            if self._over_since is None:
                self._over_since = now
                if self.hold_s > 0:
                    return False
            if now - self._over_since < self.hold_s:
                return False
            if now - self._last_trip < self.cooldown_s:
                return False
            self._last_trip = now
            self._over_since = None
            self._error = {
                "code": "servo_stall",
                "message": (
                    f"Servo stall: pack current {current_a:.2f} A stayed above "
                    f"{self.threshold_a:.2f} A for {self.hold_s:.1f} s while armed. "
                    "Servos released; reset to re-enable control."
                ),
                "currentA": round(float(current_a), 3),
                "thresholdA": self.threshold_a,
                "at": time.time(),
            }
            logger.error(
                "servo stall detected: %.2fA > %.2fA for %.1fs; servos released",
                current_a,
                self.threshold_a,
                self.hold_s,
            )
            return True

    def error(self) -> Optional[dict]:
        with self._lock:
            return dict(self._error) if self._error else None

    def is_latched(self) -> bool:
        with self._lock:
            return self._error is not None

    def reset(self) -> None:
        with self._lock:
            self._error = None
            self._over_since = None
            self._recovered_since = None
        logger.info("servo stall error cleared")


_guard = ServoStallGuard()


def get_stall_guard() -> ServoStallGuard:
    return _guard


def servo_stall_error() -> Optional[dict]:
    return _guard.error()
