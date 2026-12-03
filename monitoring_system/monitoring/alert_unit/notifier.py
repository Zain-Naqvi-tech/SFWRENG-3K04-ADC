"""M6 Notifier.

Hides: how users are notified (currently a list shown on the dashboard).
Anticipated change: pagers, email or SMS are added. Callers stay the same.

Interface
  notify(recipient_role, unit_id, message, priority="INFO")
  recent(limit) -> list of dict          newest last
  for_role(role, limit) -> list of dict
"""
from dataclasses import dataclass, asdict

PRIORITIES = ("INFO", "WARNING", "CRITICAL")


@dataclass
class Notification:
    time: float
    recipient: str
    unitId: str
    message: str
    priority: str


class Notifier:
    def __init__(self, clock):
        self._clock = clock
        self._items = []

    def notify(self, recipient_role, unit_id, message, priority="INFO"):
        if priority not in PRIORITIES:
            raise ValueError("unknown priority %s" % priority)
        n = Notification(round(self._clock.now(), 1), recipient_role, unit_id, message, priority)
        self._items.append(n)
        return n

    def recent(self, limit=20):
        return [asdict(n) for n in self._items[-limit:]]

    def for_role(self, role, limit=20):
        return [asdict(n) for n in self._items if n.recipient == role][-limit:]
