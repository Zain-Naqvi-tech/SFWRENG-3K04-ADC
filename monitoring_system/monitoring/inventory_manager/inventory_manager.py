"""M16 Inventory Manager (FR-INV-01, FR-INV-02).

Secret: how lot records are stored, how a dispense chooses its lots, and the
two inventory rules: the low-stock threshold (10 units) and the near-expiry
period (7 days). Only this module compares quantities with the threshold or
dates with the expiry window.
Anticipated change: the threshold or period changes, thresholds become per
slot, or records move to a database. Other modules reach this class only
through the Monitor Controller and receive frozen InventoryIssue and
SlotSummary objects, never the internal records.

Interface
  record_restock(unit_id, slot, medication, lot_number, quantity, expiry_date)
  record_dispense(unit_id, slot, medication, quantity)
  record_removal(unit_id, slot, medication, lot_number, quantity)
  set_date(today)                     recalculates every slot's issues
  get_active_issues() -> list of InventoryIssue
  get_slot_summaries() -> list of SlotSummary
  Each record_* raises ValueError, changing nothing, if the operation breaks a rule.

Invariant (FR-INV-01): all lots recorded in a slot have the same expiry date,
and every recorded quantity is greater than zero.
  - record_restock rejects a lot whose expiry date or medication differs from the slot's.
  - A lot that reaches zero is removed, so no recorded quantity is zero.
  - Each operation checks before changing anything, so a rejected one leaves
    the records exactly as they were.

Active issues (FR-INV-02): a slot's issues are recalculated after every
restock, dispense and removal, and every slot's when the date changes. An
issue appears when its condition starts and disappears when it ends.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum
from typing import Optional

LOW_STOCK_THRESHOLD = 10   # units, the same for every slot
NEAR_EXPIRY_DAYS = 7       # days before the expiry date


class IssueType(Enum):
    LOW_STOCK = "low_stock"
    NEAR_EXPIRY = "near_expiry"
    EXPIRED = "expired"


@dataclass(frozen=True)
class InventoryIssue:
    """One current inventory issue, with what the alert must state
    (FR-INV-02): unit_id, slot, medication, remaining quantity, expiry date."""
    issue_type: IssueType
    unit_id: str
    slot: str
    medication: str
    remaining_quantity: int
    expiry_date: Optional[date]   # None when the slot is empty


@dataclass(frozen=True)
class SlotSummary:
    """A slot's current contents, for display."""
    unit_id: str
    slot: str
    medication: str
    quantity: int
    expiry_date: Optional[date]   # None when the slot is empty


@dataclass
class _Slot:
    """Internal record of one slot. Never handed to other modules."""
    medication: str
    expiry_date: Optional[date] = None             # None when the slot is empty
    lots: dict[str, int] = field(default_factory=dict)   # lot number -> quantity

    def total(self) -> int:
        return sum(self.lots.values())


class InventoryManager:

    def __init__(self, today: date):
        # (unit_id, slot) -> that slot's record
        self._slots: dict[tuple[str, str], _Slot] = {}
        # (issue type, unit_id, slot) -> that current issue
        self._issues: dict[tuple[IssueType, str, str], InventoryIssue] = {}
        self._today = today

    # ------------------------------------------------------------ recording

    def record_restock(self, unit_id: str, slot: str, medication: str,
                       lot_number: str, quantity: int,
                       expiry_date: date) -> None:
        """Record a lot restocked into a slot (FR-INV-01).

        Adds a new lot, or increases an existing lot's quantity. Raises
        ValueError, changing nothing, if the quantity isn't positive or the
        slot already holds a different medication or expiry date.
        """
        if quantity <= 0:
            raise ValueError(f"Restock quantity must be positive, got {quantity}")

        record = self._slots.get((unit_id, slot))
        if record is None or not record.lots:
            # New or empty slot: it takes this medication and expiry date.
            record = _Slot(medication=medication, expiry_date=expiry_date)
            self._slots[(unit_id, slot)] = record
        else:
            if medication != record.medication:
                raise ValueError(
                    f"Slot {unit_id}/{slot} holds {record.medication!r}, "
                    f"not {medication!r}"
                )
            if expiry_date != record.expiry_date:
                raise ValueError(
                    f"Slot {unit_id}/{slot} holds expiry date "
                    f"{record.expiry_date}, not {expiry_date}"
                )

        record.lots[lot_number] = record.lots.get(lot_number, 0) + quantity
        self._refresh_slot(unit_id, slot)

    def record_dispense(self, unit_id: str, slot: str, medication: str,
                        quantity: int) -> None:
        """Record medication dispensed from a slot (FR-INV-01).

        Takes from the lot with the lowest lot number first, and any
        remainder from the next-lowest. Raises ValueError, changing nothing,
        if the quantity isn't positive, the slot doesn't hold this medication,
        or the quantity is more than the slot holds.
        """
        if quantity <= 0:
            raise ValueError(f"Dispense quantity must be positive, got {quantity}")
        record = self._require_slot(unit_id, slot, medication)
        if quantity > record.total():
            raise ValueError(
                f"Cannot dispense {quantity} from {unit_id}/{slot}: "
                f"only {record.total()} recorded"
            )

        remaining = quantity
        for lot_number in sorted(record.lots):
            taken = min(remaining, record.lots[lot_number])
            self._reduce_lot(record, lot_number, taken)
            remaining -= taken
            if remaining == 0:
                break
        self._refresh_slot(unit_id, slot)

    def record_removal(self, unit_id: str, slot: str, medication: str,
                       lot_number: str, quantity: int) -> None:
        """Record a quantity of one lot removed from a slot (FR-INV-01).

        Raises ValueError, changing nothing, if the quantity isn't positive,
        the lot isn't recorded in the slot, or the quantity is more than the
        lot holds.
        """
        if quantity <= 0:
            raise ValueError(f"Removal quantity must be positive, got {quantity}")
        record = self._require_slot(unit_id, slot, medication)
        if lot_number not in record.lots:
            raise ValueError(f"Lot {lot_number!r} is not recorded in {unit_id}/{slot}")
        if quantity > record.lots[lot_number]:
            raise ValueError(
                f"Cannot remove {quantity} of lot {lot_number!r}: "
                f"only {record.lots[lot_number]} recorded"
            )
        self._reduce_lot(record, lot_number, quantity)
        self._refresh_slot(unit_id, slot)

    def get_slot_summaries(self) -> list[SlotSummary]:
        """Return every recorded slot's contents, ordered by unit and slot."""
        return [SlotSummary(u, s, r.medication, r.total(), r.expiry_date)
                for (u, s), r in sorted(self._slots.items())]

    def _require_slot(self, unit_id: str, slot: str, medication: str) -> _Slot:
        record = self._slots.get((unit_id, slot))
        if record is None or not record.lots:
            raise ValueError(f"Slot {unit_id}/{slot} holds no recorded medication")
        if medication != record.medication:
            raise ValueError(
                f"Slot {unit_id}/{slot} holds {record.medication!r}, "
                f"not {medication!r}"
            )
        return record

    @staticmethod
    def _reduce_lot(record: _Slot, lot_number: str, quantity: int) -> None:
        record.lots[lot_number] -= quantity
        if record.lots[lot_number] == 0:
            del record.lots[lot_number]       # a lot at zero is no longer recorded
        if not record.lots:
            record.expiry_date = None         # empty slot can take a new date

    # ---------------------------------------------------------------- issues

    def set_date(self, today: date) -> None:
        """Set the current date and recalculate every slot's issues.

        Called by the Monitor Controller when the date changes. Needed
        because expiry issues start and end with the date, even when no
        medication moves.
        """
        self._today = today
        for unit_id, slot in self._slots:
            self._refresh_slot(unit_id, slot)

    def get_active_issues(self) -> list[InventoryIssue]:
        """Return every current inventory issue, ordered by unit and slot.

        Returns a new list of frozen issues, so callers cannot change the
        stored list.
        """
        return sorted(self._issues.values(),
                      key=lambda i: (i.unit_id, i.slot, i.issue_type.value))

    def _refresh_slot(self, unit_id: str, slot: str) -> None:
        """Replace one slot's stored issues with its issues now."""
        for key in [k for k in self._issues if k[1:] == (unit_id, slot)]:
            del self._issues[key]
        for issue in self._slot_issues(unit_id, slot, self._slots[(unit_id, slot)],
                                       self._today):
            self._issues[(issue.issue_type, unit_id, slot)] = issue

    @staticmethod
    def _slot_issues(unit_id: str, slot: str, record: _Slot,
                     today: date) -> list[InventoryIssue]:
        quantity = record.total()
        expiry = record.expiry_date

        def issue(issue_type):
            return InventoryIssue(issue_type, unit_id, slot, record.medication,
                                  quantity, expiry)

        found = []
        if quantity <= LOW_STOCK_THRESHOLD:
            found.append(issue(IssueType.LOW_STOCK))
        if expiry is not None:
            if today > expiry:
                found.append(issue(IssueType.EXPIRED))
            elif today >= expiry - timedelta(days=NEAR_EXPIRY_DAYS):
                found.append(issue(IssueType.NEAR_EXPIRY))
        return found
