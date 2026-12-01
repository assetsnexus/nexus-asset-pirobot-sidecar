"""RaspTank joint limits (PCA9685 channels 0–4).

Use the **Adeept original** range and init: every joint is 0–180° with the
stock mid (90°) as the rest/init pose. The overlay must not clamp or offset the
servo positions relative to the base firmware — a jammed shoulder is handled by
the stall guard (release + error), not by silently changing the servo's range.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple


@dataclass(frozen=True)
class ServoLimit:
    channel: int
    name: str
    min_deg: int
    max_deg: int
    rest_deg: int  # PWM / slider degrees (same space unless invert)
    invert: bool = False

    def clamp(self, deg: int) -> int:
        return max(self.min_deg, min(self.max_deg, int(deg)))

    def ui_to_pwm(self, ui_deg: int) -> int:
        """Logical slider angle → PCA9685 setPWM degrees."""
        ui = self.clamp(ui_deg)
        if not self.invert:
            return ui
        return self.min_deg + self.max_deg - ui

    def pwm_to_ui(self, pwm_deg: int) -> int:
        """PCA9685 degrees → logical slider angle."""
        pwm = max(0, min(180, int(pwm_deg)))
        if self.invert:
            ui = self.min_deg + self.max_deg - pwm
        else:
            ui = pwm
        return self.clamp(ui)

    @property
    def rest_pwm(self) -> int:
        return self.ui_to_pwm(self.rest_deg)

    def endstop_away_from_rest(self) -> int:
        """Opposite joint limit from rest (for armDown / fold)."""
        mid = (self.min_deg + self.max_deg) / 2.0
        if self.rest_deg <= mid:
            return self.max_deg
        return self.min_deg


# Adeept original: 0–180° electrical range, stock mid 90° as init/rest.
RASPTANK_SERVO_LIMITS: Dict[int, ServoLimit] = {
    0: ServoLimit(0, "Shoulder", 0, 180, 90, invert=False),
    1: ServoLimit(1, "Elbow", 0, 180, 90),
    2: ServoLimit(2, "Wrist", 0, 180, 90),
    3: ServoLimit(3, "Gripper", 0, 180, 90),
    4: ServoLimit(4, "Camera", 0, 180, 90),
}


def servo_limit(channel: int) -> ServoLimit:
    if channel not in RASPTANK_SERVO_LIMITS:
        raise KeyError(f"unknown servo channel {channel}")
    return RASPTANK_SERVO_LIMITS[channel]


def all_limits() -> Tuple[ServoLimit, ...]:
    return tuple(RASPTANK_SERVO_LIMITS[i] for i in sorted(RASPTANK_SERVO_LIMITS))
