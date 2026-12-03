"""M5 Audit Log.

Hides: how safety-relevant records are stored (memory plus an optional JSON-lines file).
Anticipated change: a database or hospital records system is used instead.

Interface
  record(actor, unit_id, action, outcome, detail="")   append one entry (never edited or deleted)
  entries(limit=None) -> list of dict                      newest last
"""
import json
import threading


class AuditLog:
    def __init__(self, clock, path=None):
        self._clock = clock
        self._path = path
        self._entries = []
        self._lock = threading.Lock()

    def record(self, actor, unit_id, action, outcome, detail=""):
        entry = {
            "time": round(self._clock.now(), 1),
            "actor": actor or "SYSTEM",
            "unitId": unit_id or "-",
            "action": action,
            "outcome": outcome,
            "detail": detail,
        }
        with self._lock:
            self._entries.append(entry)
            if self._path:
                with open(self._path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry) + "\n")
        return entry

    def entries(self, limit=None):
        with self._lock:
            items = list(self._entries)
        return items if limit is None else items[-limit:]
