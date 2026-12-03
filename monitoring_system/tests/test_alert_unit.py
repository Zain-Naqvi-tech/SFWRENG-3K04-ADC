"""M17 Inventory Alerts (FR-INV-02) on its own, and with the Inventory Manager."""
import unittest
from datetime import date, datetime, timedelta

from monitoring.alert_unit.alert_unit import AlertUnit
from monitoring.inventory_manager.inventory_manager import InventoryIssue, InventoryManager, IssueType

MED = "acetaminophen 500 mg"
EXPIRY = date(2027, 3, 15)
TODAY = EXPIRY - timedelta(days=100)


def t(hour):
    return datetime(2026, 11, 6, hour)


def low_stock(slot="S4", quantity=9, unit_id="ADC-1"):
    return InventoryIssue(IssueType.LOW_STOCK, unit_id, slot, MED, quantity, EXPIRY)


class TestSync(unittest.TestCase):

    def setUp(self):
        self.alerts = AlertUnit()

    def active(self):
        return [(a.kind, a.slot) for a in self.alerts.get_active_alerts()]

    def test_new_issue_raises_alert_to_pharmacy_manager(self):
        raised, cleared = self.alerts.sync_inventory_alerts([low_stock()], t(10))
        self.assertEqual([(a.kind, a.recipient) for a in raised], [("low_stock", "PHARMACY_MANAGER")])
        self.assertEqual(cleared, [])

    def test_ongoing_issue_raises_no_duplicate(self):
        self.alerts.sync_inventory_alerts([low_stock()], t(10))
        raised, _ = self.alerts.sync_inventory_alerts([low_stock()], t(11))
        self.assertEqual(raised, [])
        self.assertEqual(len(self.active()), 1)

    def test_ongoing_issue_shows_current_quantity_and_keeps_raised_time(self):
        self.alerts.sync_inventory_alerts([low_stock(quantity=9)], t(10))
        self.alerts.sync_inventory_alerts([low_stock(quantity=5)], t(11))
        [a] = self.alerts.get_active_alerts()
        self.assertEqual((a.remaining_quantity, a.raised_at), (5, t(10)))

    def test_gone_issue_clears_alert(self):
        # D1: alerts clear automatically once their cause is resolved.
        self.alerts.sync_inventory_alerts([low_stock()], t(10))
        _, cleared = self.alerts.sync_inventory_alerts([], t(11))
        self.assertEqual(len(cleared), 1)
        self.assertEqual(self.active(), [])

    def test_other_slots_alerts_are_unchanged(self):
        # FR-INV-02 post: alerts for other slots and lots are unchanged.
        self.alerts.sync_inventory_alerts([low_stock("S4"), low_stock("S5")], t(10))
        self.alerts.sync_inventory_alerts([low_stock("S5")], t(11))
        self.assertEqual(self.active(), [("low_stock", "S5")])


class TestWithInventoryManager(unittest.TestCase):

    def test_dispense_raises_then_restock_clears(self):
        inventory, alerts = InventoryManager(TODAY), AlertUnit()
        inventory.record_restock("ADC-1", "S4", MED, "L1", 12, EXPIRY)
        alerts.sync_inventory_alerts(inventory.get_active_issues(), t(9))
        inventory.record_dispense("ADC-1", "S4", MED, 3)          # 12 -> 9
        raised, _ = alerts.sync_inventory_alerts(inventory.get_active_issues(), t(10))
        self.assertEqual([(a.kind, a.remaining_quantity) for a in raised], [("low_stock", 9)])
        inventory.record_restock("ADC-1", "S4", MED, "L1", 20, EXPIRY)
        _, cleared = alerts.sync_inventory_alerts(inventory.get_active_issues(), t(11))
        self.assertEqual(len(cleared), 1)

    def test_date_change_raises_near_expiry_alert(self):
        inventory, alerts = InventoryManager(EXPIRY - timedelta(days=8)), AlertUnit()
        inventory.record_restock("ADC-1", "S4", MED, "L1", 50, EXPIRY)
        alerts.sync_inventory_alerts(inventory.get_active_issues(), t(9))
        inventory.set_date(EXPIRY - timedelta(days=7))
        raised, _ = alerts.sync_inventory_alerts(inventory.get_active_issues(), t(9))
        self.assertEqual([a.kind for a in raised], ["near_expiry"])


if __name__ == "__main__":
    unittest.main()
