"""Release the servos after a control disconnect, with a reconnect grace period.

The deadman stops motion immediately when the asset node goes silent. The
servos stay armed for ``grace_s`` so a quick reconnect keeps them in place; if
the node does not come back they go limp (no torque, and a stalled servo is not
cooked). A normal control-session end releases them immediately (the caller
does that directly).
"""

from __future__ import annotations

from typing import Optional


class ServoReleaseGuard:
    def __init__(self, grace_s: float = 30.0):
        self.grace_s = max(0.0, grace_s)
        self._release_at: Optional[float] = None

    def note_trip(self, now: float) -> None:
        """A deadman trip happened; schedule a release if none is pending."""
        if self._release_at is None:
            self._release_at = now + self.grace_s

    def note_alive(self) -> None:
        """A heartbeat / fresh input arrived; cancel a pending release."""
        self._release_at = None

    def due(self, now: float) -> bool:
        """True once the grace period elapsed (and clears the pending release)."""
        if self._release_at is None or now < self._release_at:
            return False
        self._release_at = None
        return True

    @property
    def pending(self) -> bool:
        return self._release_at is not None


def control_session_ended(prev_active: bool, control_active: bool) -> bool:
    """True on the true→false edge of the node's ``controlActive`` flag.

    A normal control-session end releases the servos immediately (no grace).
    """
    return bool(prev_active) and not bool(control_active)
