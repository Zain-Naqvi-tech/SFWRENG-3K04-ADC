"""M15 Event Logger (FR-REC-02).

Secret: how the event log is stored, and how a duplicate event is detected.
Anticipated change: the log moves to a database or file. Other modules reach
this class only through the Monitor Controller and receive frozen LogEntry
copies, never the stored list, so only this file changes.

What it records: everything that happens at an ADC unit. Restocks, dispenses
and removals; alarms; logins at a cabinet; status changes (connection and
service); a status report for every heartbeat (operating status, availability
status, software version). The Audit Log (audit_log.py) records what
the Monitoring System and its users do instead. Both reports read this log.

Interface
  log_event(entry) -> bool                        False if the identifier is already logged
  log_system_event(unit_id, time, operating_status=None, availability_status=None) -> LogEntry
  get_entries(unit_id, start, end, event_type=None) -> list of LogEntry
  get_last_entry(unit_id, event_type, time) -> LogEntry or None
  get_recent(limit) -> list of LogEntry

Invariant (FR-REC-02): no entry in the event log is ever altered or deleted,
and no event appears in the log more than once.
  - Never altered: entries are frozen dataclasses.
  - Never deleted: there is no update or delete operation; adding is the only one.
  - Never duplicated: log_event rejects an identifier already stored.

Malfunction on every entry
  Every entry records the unit's malfunction when the event occurred:
    a malfunction name   on an entry from the unit: that fault was present
                         (on an alarm, it is the fault being reported)
    None                 on an entry from the unit: no fault at that moment
    "unknown"            on an entry the system created: the system could not
                         know the unit's fault state. Units may not send it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Optional


class EventType(Enum):
    STATUS_CHANGE = "status_change"
    STATUS_REPORT = "status_report"      # one per heartbeat
    RESTOCK = "restock"
    DISPENSE = "dispense"
    REMOVAL = "removal"
    ALARM = "alarm"
    ACCESS = "access"


# Details each event type must carry (FR-REC-02 REQ). Fields not listed for a
# type stay None, apart from malfunction_type, which every entry carries.
REQUIRED_DETAILS = {
    EventType.STATUS_CHANGE: (),   # see AT_LEAST_ONE_OF
    EventType.STATUS_REPORT: ("operating_status", "availability_status", "software_version"),
    EventType.RESTOCK: ("slot", "medication", "lot_number", "quantity", "expiry_date"),
    EventType.DISPENSE: ("slot", "medication", "quantity"),
    EventType.REMOVAL: ("slot", "medication", "lot_number", "quantity"),
    EventType.ALARM: ("malfunction_type", "severity"),
    EventType.ACCESS: ("access_action",),
}

# Types that must fill at least one of these fields. A status change fills the
# status that changed.
AT_LEAST_ONE_OF = {
    EventType.STATUS_CHANGE: ("operating_status", "availability_status"),
}

SYSTEM_ID_PREFIX = "SYS-"
UNKNOWN_MALFUNCTION = "unknown"


@dataclass(frozen=True)
class LogEntry:
    """One event log entry. Frozen, so no field can change after creation."""

    # Required on every entry
    event_id: str
    unit_id: str
    event_type: EventType
    time: datetime              # the time the event occurred, not when logged

    # Optional: the user involved, if any
    user: Optional[str] = None

    # The unit's malfunction when the event occurred (see the module docstring)
    malfunction_type: Optional[str] = None

    # Details, depending on event type (None when not used)
    operating_status: Optional[str] = None     # ONLINE or OFFLINE
    availability_status: Optional[str] = None  # IN SERVICE, FROZEN or SHUT DOWN
    software_version: Optional[str] = None
    slot: Optional[str] = None
    medication: Optional[str] = None    # restock, dispense, removal
    lot_number: Optional[str] = None
    quantity: Optional[int] = None      # restock, dispense, removal
    expiry_date: Optional[date] = None  # restock
    severity: Optional[str] = None      # alarm
    access_action: Optional[str] = None  # login_approved or login_denied


class EventLogger:

    def __init__(self):
        self._entries: list[LogEntry] = []  # every entry, in arrival order
        self._seen_ids: set[str] = set()    # identifiers already logged
        self._next_system_id = 1

    # ------------------------------------------------------------------ add

    def log_event(self, entry: LogEntry) -> bool:
        """Add an event reported by an ADC unit.

        Returns True if added, False if its identifier is already logged.
        Raises ValueError if the entry is missing details its type requires,
        or uses a value reserved for system-created entries.
        """
        if entry.event_id.startswith(SYSTEM_ID_PREFIX):
            raise ValueError(f"Identifier {entry.event_id!r} uses the reserved "
                             f"prefix {SYSTEM_ID_PREFIX!r}")
        if entry.malfunction_type == UNKNOWN_MALFUNCTION:
            raise ValueError(f"{UNKNOWN_MALFUNCTION!r} is reserved for "
                             f"system-created entries")
        return self._add(entry)

    def log_system_event(self, unit_id: str, time: datetime,
                         operating_status: Optional[str] = None,
                         availability_status: Optional[str] = None) -> LogEntry:
        """Add a status change the system detected itself: a connection change
        from the Communication Monitor, or a service change from the Alarm
        Manager. `time` is when it occurred: for a lost connection, the time
        of the last message received. The entry gets a SYS- identifier and an
        unknown malfunction.
        """
        entry = LogEntry(
            event_id=f"{SYSTEM_ID_PREFIX}{self._next_system_id}",
            unit_id=unit_id,
            event_type=EventType.STATUS_CHANGE,
            time=time,
            malfunction_type=UNKNOWN_MALFUNCTION,
            operating_status=operating_status,
            availability_status=availability_status,
        )
        self._add(entry)
        self._next_system_id += 1
        return entry

    def _add(self, entry: LogEntry) -> bool:
        missing = [name for name in REQUIRED_DETAILS[entry.event_type]
                   if getattr(entry, name) is None]
        if missing:
            raise ValueError(f"{entry.event_type.value} event {entry.event_id!r} "
                             f"is missing: {', '.join(missing)}")
        options = AT_LEAST_ONE_OF.get(entry.event_type, ())
        if options and all(getattr(entry, name) is None for name in options):
            raise ValueError(f"{entry.event_type.value} event {entry.event_id!r} "
                             f"needs at least one of: {', '.join(options)}")
        if entry.event_id in self._seen_ids:
            return False
        self._seen_ids.add(entry.event_id)
        self._entries.append(entry)
        return True

    # ---------------------------------------------------------------- query

    def get_entries(self, unit_id: str, start: datetime, end: datetime,
                    event_type: Optional[EventType] = None) -> list[LogEntry]:
        """Return a unit's entries with start <= time <= end, oldest first,
        optionally limited to one event type. Returns a new list."""
        matches = [
            e for e in self._entries
            if e.unit_id == unit_id
            and start <= e.time <= end
            and (event_type is None or e.event_type == event_type)
        ]
        return sorted(matches, key=lambda e: e.time)

    def get_last_entry(self, unit_id: str, event_type: EventType,
                       time: datetime) -> Optional[LogEntry]:
        """Return the unit's most recent entry of this type at or before
        `time`, or None. Used by reports for the state when a period begins."""
        latest = None
        for e in self._entries:
            if (e.unit_id == unit_id and e.event_type == event_type
                    and e.time <= time
                    and (latest is None or e.time > latest.time)):
                latest = e
        return latest

    def get_recent(self, limit: int) -> list[LogEntry]:
        """Return the most recently logged entries, newest last (for display)."""
        return list(self._entries[-limit:])
