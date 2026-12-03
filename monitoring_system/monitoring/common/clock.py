"""M2 Clock.

Hides: where the current time comes from.
Anticipated change: real hospital time vs. a sped-up demo clock vs. a manual
test clock. Every other module only calls now().
"""
import time


class Clock:
    """Interface. now() returns the current time in seconds (always increases, NAT-7)."""

    def now(self):
        raise NotImplementedError


class SystemClock(Clock):
    """Real time, optionally sped up (speed=10 means 1 real second = 10 system seconds)."""

    def __init__(self, speed=1.0):
        self._start = time.monotonic()
        self._speed = float(speed)

    def now(self):
        return (time.monotonic() - self._start) * self._speed


class ManualClock(Clock):
    """Test clock that only moves when advance() is called."""

    def __init__(self, start=0.0):
        self._t = float(start)

    def now(self):
        return self._t

    def advance(self, seconds):
        self._t += seconds
