"""M18 Report Generator (FR-INV-03, FR-REC-01).

Secret: the report formats, and how downtime and the software version are
worked out from log entries.
Anticipated change: a report gains a column, or reports are exported as PDF
or CSV. The Monitor Controller fetches the entries from the Event Logger and
passes them in, so this module never reaches another module directly.

Interface
  operation_report(unit_id, start, end, entries) -> OperationReport
  maintenance_report(unit_id, start, end, entries, before) -> MaintenanceReport
  Each report has to_text() for display.

Read-only: building a report changes nothing, so neither report has an
invariant, pre-condition or post-condition. Each entry is read only through
the fields its event type guarantees (REQUIRED_DETAILS in event_logger.py).

Downtime (glossary): time a unit is OFFLINE, FROZEN or SHUT DOWN.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from ..event_logger.event_logger import EventType, LogEntry

INVENTORY_TYPES = (EventType.RESTOCK, EventType.DISPENSE, EventType.REMOVAL)
STATUS_TYPES = (EventType.STATUS_CHANGE,)

# Statuses that count as downtime (glossary: frozen, shut down, or not
# communicating). Status values must match the ones the units send.
DOWN_OPERATING = {"OFFLINE"}
DOWN_AVAILABILITY = {"FROZEN", "SHUT DOWN"}


# ------------------------------------------------------------ report records

@dataclass(frozen=True)
class OperationRow:
    time: datetime
    event_type: EventType          # restock, dispense or removal
    slot: str
    medication: str
    quantity: int                  # quantity restocked, dispensed or removed
    lot_number: Optional[str]      # restocks and removals only
    user: Optional[str]


@dataclass(frozen=True)
class OperationReport:
    """FR-INV-03: every restock, dispense and removal at a unit in a period."""
    unit_id: str
    start: datetime
    end: datetime
    rows: tuple[OperationRow, ...]

    def to_text(self) -> str:
        lines = [f"Operation report: {self.unit_id}, {self.start} to {self.end}", ""]
        if not self.rows:
            lines.append("No restocks, dispenses or removals in this period.")
            return "\n".join(lines)
        lines.append(f"{'Time':<20} {'Event':<9} {'Slot':<5} {'Medication':<25} "
                     f"{'Qty':>6}  {'Lot':<8} User")
        for r in self.rows:
            lines.append(
                f"{r.time:%Y-%m-%d %H:%M:%S}  {r.event_type.value:<9} {r.slot:<5} "
                f"{r.medication:<25} {r.quantity:>6}  {r.lot_number or '—':<8} "
                f"{r.user or '—'}"
            )
        return "\n".join(lines)


@dataclass(frozen=True)
class AlarmRow:
    time: datetime
    malfunction_type: str
    severity: str


@dataclass(frozen=True)
class MaintenanceReport:
    """FR-REC-01: alarms, total downtime, and the software version at the end
    of the period."""
    unit_id: str
    start: datetime
    end: datetime
    alarms: tuple[AlarmRow, ...]
    downtime: timedelta
    software_version: Optional[str]    # None if the unit never reported one

    def to_text(self) -> str:
        lines = [f"Maintenance report: {self.unit_id}, {self.start} to {self.end}", ""]
        lines.append(f"Software version at end of period: "
                     f"{self.software_version or 'unknown'}")
        lines.append(f"Total downtime: {_format_duration(self.downtime)}")
        lines.append("")
        if not self.alarms:
            lines.append("No alarms in this period.")
        else:
            lines.append(f"{'Time':<20} {'Severity':<9} Malfunction")
            for a in self.alarms:
                lines.append(f"{a.time:%Y-%m-%d %H:%M:%S}  {a.severity:<9} "
                             f"{a.malfunction_type}")
        return "\n".join(lines)


def _format_duration(d: timedelta) -> str:
    total = int(d.total_seconds())
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}h {minutes:02d}m {seconds:02d}s"


# ----------------------------------------------------------------- generator

class ReportGenerator:

    def operation_report(self, unit_id: str, start: datetime, end: datetime,
                         entries: list[LogEntry]) -> OperationReport:
        """Build the operation report (FR-INV-03).

        `entries` is the unit's log entries for the period, as returned by
        the Event Logger's get_entries. Entries of other types are ignored.
        """
        rows = []
        for e in _in_period(entries, unit_id, start, end):
            if e.event_type not in INVENTORY_TYPES:
                continue
            rows.append(OperationRow(time=e.time, event_type=e.event_type,
                                     slot=e.slot, medication=e.medication,
                                     quantity=e.quantity, lot_number=e.lot_number,
                                     user=e.user))
        return OperationReport(unit_id, start, end, tuple(rows))

    def maintenance_report(self, unit_id: str, start: datetime, end: datetime,
                           entries: list[LogEntry],
                           before: list[Optional[LogEntry]]) -> MaintenanceReport:
        """Build the maintenance report (FR-REC-01).

        `entries` is the unit's log entries for the period. `before` is the
        unit's last status change and last status report at or
        before `start` (either may be None), from the Event Logger's
        get_last_entry. They give the unit's status when the period begins,
        so a unit already down is counted as down from the start, and the
        software version if it didn't change during the period.
        """
        in_period = _in_period(entries, unit_id, start, end)
        earlier = [e for e in before if e is not None and e.unit_id == unit_id]

        alarms = tuple(AlarmRow(e.time, e.malfunction_type, e.severity)
                       for e in in_period if e.event_type == EventType.ALARM)

        return MaintenanceReport(
            unit_id, start, end, alarms,
            downtime=_downtime(in_period, earlier, start, end),
            software_version=_last_version(in_period, earlier),
        )


# ------------------------------------------------------------------ helpers

def _in_period(entries, unit_id, start, end):
    """The unit's entries within the period, oldest first."""
    return sorted((e for e in entries
                   if e.unit_id == unit_id and start <= e.time <= end),
                  key=lambda e: e.time)


def _downtime(in_period, earlier, start, end) -> timedelta:
    """Total time in the period when the unit was down: not communicating,
    frozen, or shut down.

    The unit has two statuses. A status change may give only the one that
    changed, leaving the other as it was.
    """
    status = {"operating": None, "availability": None}

    def apply(e):
        if e.operating_status is not None:
            status["operating"] = e.operating_status
        if e.availability_status is not None:
            status["availability"] = e.availability_status

    def is_down():
        return (status["operating"] in DOWN_OPERATING
                or status["availability"] in DOWN_AVAILABILITY)

    # Status when the period begins, from the entries before it.
    for e in sorted((e for e in earlier if e.event_type in STATUS_TYPES),
                    key=lambda e: e.time):
        apply(e)

    total = timedelta(0)
    since = start
    for e in in_period:
        if e.event_type not in STATUS_TYPES:
            continue
        if is_down():
            total += e.time - since
        apply(e)
        since = e.time
    if is_down():
        total += end - since
    return total


def _last_version(in_period, earlier) -> Optional[str]:
    """The version from the most recent status report. If none falls inside
    the period, the one from before it still applies."""
    versions = [e for e in list(earlier) + list(in_period)
                if e.event_type == EventType.STATUS_REPORT]
    return max(versions, key=lambda e: e.time).software_version if versions else None
