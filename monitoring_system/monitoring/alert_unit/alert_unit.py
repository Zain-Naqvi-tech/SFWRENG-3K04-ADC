"""M17 Inventory Alerts (FR-INV-02), part of the Alert Unit.

Secret: how the active inventory alerts are kept, and how the Inventory
Manager's list of issues is turned into alerts that are raised, kept up to
date and cleared.
Anticipated change: alerts gain an acknowledged stage, or cleared alerts are
kept as history. Other modules reach this class only through the Monitor
Controller and receive frozen Alert objects.

The Alert Unit has two parts:
  - this module, for inventory alerts, which stay active until their issue
    ends (D1: alerts clear automatically once their cause is resolved);
  - notifier.py (M6), which delivers one-off notifications to a role. The
    Monitor Controller sends the pharmacy manager a notification for each
    inventory alert raised here.

Interface
  sync_inventory_alerts(issues, now) -> (raised, cleared)
  get_active_alerts() -> list of Alert

Invariant (FR-INV-02): every inventory issue the Inventory Manager reports has
an active alert shown to the pharmacy manager once sync_inventory_alerts has
run, and no alert is active without its issue.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Optional

from ..inventory_manager.inventory_manager import InventoryIssue

RECIPIENT = "PHARMACY_MANAGER"


@dataclass(frozen=True)
class Alert:
    """One active inventory alert, with what FR-INV-02 says it must state."""
    kind: str                   # low_stock, near_expiry or expired
    unit_id: str
    slot: str
    medication: str
    remaining_quantity: int
    expiry_date: Optional[date]
    raised_at: datetime
    recipient: str = RECIPIENT


class AlertUnit:

    def __init__(self):
        # (kind, unit_id, slot) -> that active alert
        self._active: dict[tuple[str, str, str], Alert] = {}

    def sync_inventory_alerts(self, issues: list[InventoryIssue],
                              now: datetime) -> tuple[list[Alert], list[Alert]]:
        """Bring the alerts in line with the Inventory Manager's active issues.

        Raises an alert for each issue without one, clears each alert whose
        issue is gone, and updates the remaining quantity and expiry date of
        the rest. Returns (raised, cleared).
        """
        wanted = {(i.issue_type.value, i.unit_id, i.slot): i for i in issues}
        cleared = [self._active.pop(key) for key in list(self._active) if key not in wanted]
        raised = []
        for key, issue in wanted.items():
            details = dict(medication=issue.medication,
                           remaining_quantity=issue.remaining_quantity,
                           expiry_date=issue.expiry_date)
            if key in self._active:
                self._active[key] = replace(self._active[key], **details)
            else:
                alert = Alert(kind=key[0], unit_id=issue.unit_id, slot=issue.slot,
                              raised_at=now, **details)
                self._active[key] = alert
                raised.append(alert)
        return raised, cleared

    def get_active_alerts(self) -> list[Alert]:
        """Return the active inventory alerts, oldest first."""
        return sorted(self._active.values(), key=lambda a: (a.raised_at, a.unit_id, a.slot))
