"""M16 Inventory Manager (FR-INV-01, FR-INV-02) on its own. Each test names the rule it checks."""

import random
import unittest
from datetime import date, timedelta

from monitoring.inventory_manager.inventory_manager import InventoryManager, IssueType

MED = "acetaminophen 500 mg"
EXPIRY = date(2027, 3, 15)
FAR_FROM_EXPIRY = EXPIRY - timedelta(days=100)


def stocked(*lots, today=FAR_FROM_EXPIRY):
    """A manager with slot U3/S4 holding the given (lot_number, quantity)."""
    im = InventoryManager(today)
    for lot_number, quantity in lots:
        im.record_restock("U3", "S4", MED, lot_number, quantity, EXPIRY)
    return im


def quantities(im, unit_id="U3", slot="S4"):
    """Peek at the internal record (tests only)."""
    record = im._slots.get((unit_id, slot))
    return dict(record.lots) if record else {}


def issue_types(im):
    return {i.issue_type for i in im.get_active_issues()
            if (i.unit_id, i.slot) == ("U3", "S4")}


class TestRestock(unittest.TestCase):

    def test_new_lot_is_recorded(self):
        im = stocked(("L1", 20))
        self.assertEqual(quantities(im), {"L1": 20})

    def test_existing_lot_quantity_increases(self):
        im = stocked(("L1", 20), ("L1", 5))
        self.assertEqual(quantities(im), {"L1": 25})

    def test_second_lot_with_same_expiry_is_added(self):
        im = stocked(("L1", 20), ("L2", 5))
        self.assertEqual(quantities(im), {"L1": 20, "L2": 5})

    def test_different_expiry_is_rejected_and_nothing_changes(self):
        # Invariant: all lots in a slot share one expiry date.
        im = stocked(("L1", 20))
        with self.assertRaises(ValueError):
            im.record_restock("U3", "S4", MED, "L2", 5, date(2027, 6, 1))
        self.assertEqual(quantities(im), {"L1": 20})

    def test_different_medication_is_rejected(self):
        # A slot holds one medication.
        im = stocked(("L1", 20))
        with self.assertRaises(ValueError):
            im.record_restock("U3", "S4", "ibuprofen 200 mg", "L9", 5, EXPIRY)

    def test_emptied_slot_accepts_new_expiry_and_medication(self):
        im = stocked(("L1", 5))
        im.record_dispense("U3", "S4", MED, 5)
        im.record_restock("U3", "S4", "ibuprofen 200 mg", "L9", 30,
                          date(2028, 1, 1))
        self.assertEqual(quantities(im), {"L9": 30})

    def test_non_positive_quantity_is_rejected(self):
        im = InventoryManager(FAR_FROM_EXPIRY)
        with self.assertRaises(ValueError):
            im.record_restock("U3", "S4", MED, "L1", 0, EXPIRY)


class TestDispense(unittest.TestCase):

    def test_takes_lowest_lot_number_first(self):
        im = stocked(("L2", 20), ("L1", 5))
        im.record_dispense("U3", "S4", MED, 3)
        self.assertEqual(quantities(im), {"L1": 2, "L2": 20})

    def test_remainder_comes_from_next_lot_and_empty_lot_is_removed(self):
        im = stocked(("L1", 5), ("L2", 20))
        im.record_dispense("U3", "S4", MED, 8)
        self.assertEqual(quantities(im), {"L2": 17})

    def test_more_than_slot_holds_is_rejected_and_nothing_changes(self):
        im = stocked(("L1", 5), ("L2", 20))
        with self.assertRaises(ValueError):
            im.record_dispense("U3", "S4", MED, 26)
        self.assertEqual(quantities(im), {"L1": 5, "L2": 20})

    def test_from_empty_or_unknown_slot_is_rejected(self):
        with self.assertRaises(ValueError):
            InventoryManager(FAR_FROM_EXPIRY).record_dispense("U3", "S4", MED, 1)

    def test_wrong_medication_is_rejected(self):
        im = stocked(("L1", 20))
        with self.assertRaises(ValueError):
            im.record_dispense("U3", "S4", "ibuprofen 200 mg", 1)


class TestRemoval(unittest.TestCase):

    def test_takes_from_named_lot_only(self):
        im = stocked(("L1", 5), ("L2", 20))
        im.record_removal("U3", "S4", MED, "L2", 4)
        self.assertEqual(quantities(im), {"L1": 5, "L2": 16})

    def test_lot_reaching_zero_is_no_longer_recorded(self):
        im = stocked(("L1", 5), ("L2", 20))
        im.record_removal("U3", "S4", MED, "L1", 5)
        self.assertEqual(quantities(im), {"L2": 20})

    def test_more_than_lot_holds_is_rejected(self):
        im = stocked(("L1", 5))
        with self.assertRaises(ValueError):
            im.record_removal("U3", "S4", MED, "L1", 6)
        self.assertEqual(quantities(im), {"L1": 5})

    def test_unknown_lot_is_rejected(self):
        im = stocked(("L1", 5))
        with self.assertRaises(ValueError):
            im.record_removal("U3", "S4", MED, "L7", 1)


class TestIssues(unittest.TestCase):

    def test_at_threshold_is_low_stock(self):
        self.assertEqual(issue_types(stocked(("L1", 10))), {IssueType.LOW_STOCK})

    def test_above_threshold_is_no_issue(self):
        self.assertEqual(issue_types(stocked(("L1", 11))), set())

    def test_dispense_to_threshold_adds_issue(self):
        im = stocked(("L1", 12))
        im.record_dispense("U3", "S4", MED, 2)
        self.assertEqual(issue_types(im), {IssueType.LOW_STOCK})

    def test_removal_to_threshold_adds_issue(self):
        im = stocked(("L1", 12))
        im.record_removal("U3", "S4", MED, "L1", 2)
        self.assertEqual(issue_types(im), {IssueType.LOW_STOCK})

    def test_restock_above_threshold_removes_issue(self):
        # D1: an alert clears once its cause is resolved.
        im = stocked(("L1", 5))
        im.record_restock("U3", "S4", MED, "L1", 20, EXPIRY)
        self.assertEqual(issue_types(im), set())

    def test_emptied_slot_is_low_stock_with_zero_remaining(self):
        im = stocked(("L1", 5))
        im.record_dispense("U3", "S4", MED, 5)
        [issue] = im.get_active_issues()
        self.assertEqual((issue.issue_type, issue.remaining_quantity),
                         (IssueType.LOW_STOCK, 0))

    def test_issue_updates_its_quantity(self):
        im = stocked(("L1", 9))
        im.record_dispense("U3", "S4", MED, 4)
        [issue] = im.get_active_issues()
        self.assertEqual(issue.remaining_quantity, 5)

    def test_eight_days_before_expiry_is_no_issue(self):
        im = stocked(("L1", 50), today=EXPIRY - timedelta(days=8))
        self.assertEqual(issue_types(im), set())

    def test_date_change_to_seven_days_before_adds_near_expiry(self):
        # The date changes with no medication moving.
        im = stocked(("L1", 50), today=EXPIRY - timedelta(days=8))
        im.set_date(EXPIRY - timedelta(days=7))
        self.assertEqual(issue_types(im), {IssueType.NEAR_EXPIRY})

    def test_on_expiry_date_is_near_expiry(self):
        im = stocked(("L1", 50), today=EXPIRY)
        self.assertEqual(issue_types(im), {IssueType.NEAR_EXPIRY})

    def test_day_after_expiry_replaces_near_expiry_with_expired(self):
        im = stocked(("L1", 50), today=EXPIRY)
        im.set_date(EXPIRY + timedelta(days=1))
        self.assertEqual(issue_types(im), {IssueType.EXPIRED})

    def test_removing_expired_lot_removes_expired_issue(self):
        im = stocked(("L1", 50), today=EXPIRY + timedelta(days=1))
        im.record_removal("U3", "S4", MED, "L1", 50)
        self.assertEqual(issue_types(im), {IssueType.LOW_STOCK})

    def test_slot_can_have_low_stock_and_expiry_issues_together(self):
        im = stocked(("L1", 3), today=EXPIRY)
        self.assertEqual(issue_types(im),
                         {IssueType.LOW_STOCK, IssueType.NEAR_EXPIRY})

    def test_issue_carries_what_the_alert_states(self):
        [issue] = stocked(("L1", 4)).get_active_issues()
        self.assertEqual((issue.unit_id, issue.slot, issue.medication,
                          issue.remaining_quantity, issue.expiry_date),
                         ("U3", "S4", MED, 4, EXPIRY))

    def test_change_in_one_slot_leaves_other_slots_unchanged(self):
        # FR-INV-02 post: alerts for other slots and lots are unchanged.
        im = InventoryManager(FAR_FROM_EXPIRY)
        im.record_restock("U3", "S4", MED, "L1", 5, EXPIRY)
        im.record_restock("U3", "S5", MED, "L2", 5, EXPIRY)
        im.record_restock("U3", "S4", MED, "L1", 20, EXPIRY)
        self.assertEqual([(i.slot, i.issue_type) for i in im.get_active_issues()],
                         [("S5", IssueType.LOW_STOCK)])

    def test_slot_summaries_show_current_contents(self):
        im = stocked(("L1", 5), ("L2", 20))
        im.record_dispense("U3", "S4", MED, 7)
        [s] = im.get_slot_summaries()
        self.assertEqual((s.unit_id, s.slot, s.medication, s.quantity, s.expiry_date),
                         ("U3", "S4", MED, 18, EXPIRY))

    def test_returned_list_cannot_change_stored_issues(self):
        im = stocked(("L1", 4))
        im.get_active_issues().clear()
        self.assertEqual(len(im.get_active_issues()), 1)


class TestInvariantUnderRandomOperations(unittest.TestCase):

    def test_invariant_holds_after_every_operation(self):
        # FR-INV-01 invariant: all lots in a slot share one expiry date,
        # and every recorded quantity is greater than zero.
        rng = random.Random(42)
        im = InventoryManager(FAR_FROM_EXPIRY)
        dates = [date(2027, 1, 1), date(2027, 6, 1)]
        for _ in range(2000):
            slot = rng.choice(["S1", "S2"])
            action = rng.choice(["restock", "dispense", "removal"])
            try:
                if action == "restock":
                    im.record_restock("U1", slot, MED, rng.choice(["L1", "L2", "L3"]),
                                      rng.randint(1, 10), rng.choice(dates))
                elif action == "dispense":
                    im.record_dispense("U1", slot, MED, rng.randint(1, 15))
                else:
                    im.record_removal("U1", slot, MED,
                                      rng.choice(["L1", "L2", "L3"]),
                                      rng.randint(1, 10))
            except ValueError:
                pass   # rejected operations must leave the records valid too
            for record in im._slots.values():
                self.assertTrue(all(q > 0 for q in record.lots.values()))
                if record.lots:
                    self.assertIsNotNone(record.expiry_date)
                else:
                    self.assertIsNone(record.expiry_date)


if __name__ == "__main__":
    unittest.main()
