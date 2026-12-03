"""M10 Connection Monitor (FR-COM-02, US-COM-01, State Machine 3).

Hides: the policy for deciding that a unit has stopped communicating
(heartbeat interval, tolerance, number of misses) and the downtime records.
Anticipated change: a different detection policy (e.g. 3 misses, or a different interval).

Interface
  start_tracking(unit_id)        new unit starts ONLINE
  record_contact(unit_id)        called for every valid message from the unit
  tick()                            called regularly; applies the timeouts
  state(unit_id) -> "ONLINE" | "UNRESPONSIVE" | "OFFLINE"
  last_contact(unit_id) -> float
  is_stale(unit_id) -> bool
  downtime(unit_id) -> list of (start, end or None)

REQ FR-COM-02 (t = time since last valid message; values in config.py)
  t <= 305 s                          ONLINE
  305 s < t <= 600 s                  UNRESPONSIVE (one heartbeat missed)
  t > 600 s                           OFFLINE (data STALE, IT administrator notified)
"""
from ..common import config

ONLINE, UNRESPONSIVE, OFFLINE = "ONLINE", "UNRESPONSIVE", "OFFLINE"


class ConnectionMonitor:
    def __init__(self, notifier, audit, clock):
        self._notifier = notifier
        self._audit = audit
        self._clock = clock
        self._state = {}
        self._last = {}
        self._stale = {}
        self._downtime = {}

    def start_tracking(self, unit_id):
        self._state[unit_id] = ONLINE
        self._last[unit_id] = self._clock.now()
        self._stale[unit_id] = False
        self._downtime[unit_id] = []

    def record_contact(self, unit_id):
        now = self._clock.now()
        previous = self._state[unit_id]
        self._last[unit_id] = now
        if previous == ONLINE:
            return
        self._state[unit_id] = ONLINE
        if previous == OFFLINE:
            self._stale[unit_id] = False
            self._downtime[unit_id][-1][1] = now
            self._notifier.notify("IT_ADMINISTRATOR", unit_id, "Communication restored", "INFO")
        self._audit.record("SYSTEM", unit_id, "CONNECTION", ONLINE, "was %s" % previous)

    def tick(self):
        now = self._clock.now()
        for unit_id, state in list(self._state.items()):
            t = now - self._last[unit_id]
            if state == ONLINE and t > config.UNRESPONSIVE_AFTER_S:
                self._state[unit_id] = UNRESPONSIVE
                self._audit.record("SYSTEM", unit_id, "CONNECTION", UNRESPONSIVE, "heartbeat missed")
            elif state == UNRESPONSIVE and t > config.OFFLINE_AFTER_S:
                self._state[unit_id] = OFFLINE
                self._stale[unit_id] = True
                self._downtime[unit_id].append([self._last[unit_id], None])
                self._audit.record("SYSTEM", unit_id, "CONNECTION", OFFLINE,
                                   "%d heartbeats missed" % config.MISSED_HEARTBEATS_FOR_OFFLINE)
                self._notifier.notify(
                    "IT_ADMINISTRATOR", unit_id,
                    "Unit stopped communicating. Last contact at t=%.0f s" % self._last[unit_id],
                    "CRITICAL")

    def state(self, unit_id):
        return self._state[unit_id]

    def last_contact(self, unit_id):
        return self._last[unit_id]

    def is_stale(self, unit_id):
        return self._stale[unit_id]

    def downtime(self, unit_id):
        return [tuple(d) for d in self._downtime[unit_id]]
