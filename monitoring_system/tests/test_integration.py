"""The merged system end to end: inventory, logging, alerts, reports and time,
driven through the simulated ADCs exactly as in the demo."""
import json
import unittest
from datetime import date, timedelta

from monitoring.common import config
from monitoring.event_logger.event_logger import EventType
from monitoring.monitor_controller.system import OperationRejected
from tests.helpers import HIGH_FAULT, Rig

START = config.START_TIME
MED = "ibuprofen 200 mg"
EXPIRY = START.date() + timedelta(days=60)


def entries(r, cid="ADC-1", event_type=None):
    return r.system.events.get_entries(cid, START - timedelta(days=1), START + timedelta(days=30), event_type)


class TestInventoryPath(unittest.TestCase):          # FR-INV-01, FR-INV-02 through the whole system

    def setUp(self):
        self.r = Rig()
        self.adc = self.r.adc["ADC-1"]
        self.r.login("ADC-1", "tech1")
        self.adc.restock("S2", MED, "L200", 12, EXPIRY)

    def alerts(self):
        return [(a["kind"], a["slot"]) for a in self.r.system.snapshot()["inventoryAlerts"]]

    def test_restock_is_recorded_and_logged(self):
        [s] = self.r.system.snapshot()["inventory"]
        self.assertEqual((s["slot"], s["quantity"]), ("S2", 12))
        [e] = entries(self.r, event_type=EventType.RESTOCK)
        self.assertEqual((e.user, e.lot_number, e.quantity, e.expiry_date), ("tech1", "L200", 12, EXPIRY))

    def test_dispense_to_threshold_raises_alert_and_notifies_pharmacy_manager(self):
        self.r.login("ADC-1", "nurse1")
        self.adc.dispense("S2", 2)                     # 12 -> 10, at the threshold
        self.assertEqual(self.alerts(), [("low_stock", "S2")])
        notes = self.r.system.notifier.for_role("PHARMACY_MANAGER")
        self.assertIn("low stock", notes[-1]["message"])

    def test_restock_clears_the_alert(self):
        self.r.login("ADC-1", "nurse1")
        self.adc.dispense("S2", 2)
        self.r.login("ADC-1", "tech1")
        self.adc.restock("S2", MED, "L200", 20, EXPIRY)
        self.assertEqual(self.alerts(), [])
        self.assertIn("cleared", self.r.system.notifier.for_role("PHARMACY_MANAGER")[-1]["message"])

    def test_removal_is_recorded_and_logged(self):
        self.adc.remove("S2", "L200", 5)
        self.assertEqual(self.r.system.snapshot()["inventory"][0]["quantity"], 7)
        self.assertEqual(len(entries(self.r, event_type=EventType.REMOVAL)), 1)

    def test_resent_dispense_changes_stock_once(self):
        msg = json.dumps({"type": "DISPENSE", "cabinetId": "ADC-1", "seq": 900, "timestamp": 0,
                          "malfunctionType": None, "userId": "nurse1", "slot": "S2",
                          "medication": MED, "quantity": 1})
        self.r.transport.from_unit("ADC-1", msg)
        self.r.transport.from_unit("ADC-1", msg)
        self.assertEqual(self.r.system.snapshot()["inventory"][0]["quantity"], 11)
        self.assertEqual(len(entries(self.r, event_type=EventType.DISPENSE)), 1)

    def test_dispense_the_records_refuse_is_logged_and_nacked(self):
        # Logged as the unit reported it, but the records refuse it and stay unchanged.
        self.adc._send("DISPENSE", userId="nurse1", slot="S2", medication=MED, quantity=50)
        self.assertEqual(self.adc.last_reply["type"], "NACK")
        self.assertEqual(self.r.system.snapshot()["inventory"][0]["quantity"], 12)
        self.assertEqual(len(entries(self.r, event_type=EventType.DISPENSE)), 1)

    def test_quantity_as_text_is_rejected(self):
        self.adc._send("DISPENSE", userId="nurse1", slot="S2", medication=MED, quantity="2")
        self.assertEqual(self.adc.last_reply["type"], "NACK")

    def test_bad_expiry_date_is_rejected(self):
        self.adc._send("RESTOCK", userId="tech1", slot="S3", medication=MED, lotNumber="L9",
                       quantity=5, expiryDate="next march")
        self.assertEqual(self.adc.last_reply["type"], "NACK")


class TestTime(unittest.TestCase):

    def test_log_uses_the_fixed_start_date(self):
        r = Rig()
        r.run(60)
        r.login("ADC-1", "nurse1")
        r.adc["ADC-1"].dispense("S1", 1)            # nothing stocked: refused by the cabinet itself
        r.login("ADC-1", "tech1")
        r.adc["ADC-1"].restock("S1", MED, "L1", 20, EXPIRY)
        [e] = entries(r, event_type=EventType.RESTOCK)
        self.assertEqual(e.time, START + timedelta(seconds=60))

    def test_skip_day_raises_near_expiry_without_moving_the_clock(self):
        r = Rig()
        r.login("ADC-1", "tech1")
        r.adc["ADC-1"].restock("S2", MED, "L200", 30, START.date() + timedelta(days=8))
        self.assertEqual(r.system.snapshot()["inventoryAlerts"], [])
        clock_before = r.clock.now()
        r.system.skip_day()
        self.assertEqual([a["kind"] for a in r.system.snapshot()["inventoryAlerts"]], ["near_expiry"])
        self.assertEqual(r.clock.now(), clock_before)
        r.run(1)
        self.assertEqual(r.unit_row("ADC-1")["connection"], "ONLINE")    # timers unaffected
        self.assertEqual(r.system.now().date(), START.date() + timedelta(days=1))


class TestEventLog(unittest.TestCase):              # FR-REC-02 through the whole system

    def setUp(self):
        self.r = Rig()

    def test_unit_entries_carry_the_current_malfunction(self):
        adc = self.r.adc["ADC-1"]
        self.r.login("ADC-1", "tech1")
        adc.restock("S2", MED, "L200", 30, EXPIRY)
        adc.report_malfunction(HIGH_FAULT)
        adc.malfunction = HIGH_FAULT
        adc.login("nurse1", "nurse123")
        adc.clear_condition()
        adc.login("nurse1", "nurse123")
        logins = [e for e in entries(self.r, event_type=EventType.ACCESS) if e.user == "nurse1"]
        self.assertEqual([e.malfunction_type for e in logins], [HIGH_FAULT, None])

    def test_system_entries_carry_unknown(self):
        status = entries(self.r, event_type=EventType.STATUS_CHANGE)
        self.assertTrue(status and all(e.malfunction_type == "unknown" for e in status))

    def test_alarm_logged_once_with_its_severity(self):
        adc = self.r.adc["ADC-1"]
        aid = adc.report_malfunction(HIGH_FAULT)
        adc._send("MALFUNCTION", alarmId=aid)                # same alarm ID, new message
        [e] = entries(self.r, event_type=EventType.ALARM)
        self.assertEqual((e.malfunction_type, e.severity), (HIGH_FAULT, "HIGH"))

    def test_cabinet_logins_are_logged_with_the_decision(self):
        adc = self.r.adc["ADC-1"]
        adc.login("nurse1", "nurse123")
        adc.login("nurse1", "wrong")
        logins = entries(self.r, event_type=EventType.ACCESS)
        self.assertEqual([(e.user, e.access_action) for e in logins],
                         [("nurse1", "login_approved"), ("nurse1", "login_denied")])

    def test_every_heartbeat_is_logged_as_a_status_report(self):
        self.r.run(3 * config.HEARTBEAT_INTERVAL_S)
        self.r.adc["ADC-1"].software_version = "v2.4"
        self.r.run(config.HEARTBEAT_INTERVAL_S)
        reports = entries(self.r, event_type=EventType.STATUS_REPORT)
        self.assertEqual([e.software_version for e in reports], ["v2.3"] * 4 + ["v2.4"])
        self.assertEqual({(e.operating_status, e.availability_status) for e in reports}, {("ONLINE", "IN SERVICE")})

    def test_status_report_carries_the_availability(self):
        self.r.adc["ADC-1"].report_malfunction(HIGH_FAULT)
        self.r.run(3)                                           # FROZEN
        self.r.run(config.HEARTBEAT_INTERVAL_S)                 # next heartbeat
        self.assertEqual(entries(self.r, event_type=EventType.STATUS_REPORT)[-1].availability_status, "FROZEN")

    def test_resent_heartbeat_is_logged_once(self):
        msg = json.dumps({"type": "HEARTBEAT", "cabinetId": "ADC-1", "seq": 900, "timestamp": 0,
                          "malfunctionType": None, "softwareVersion": "v2.3"})
        before = len(entries(self.r, event_type=EventType.STATUS_REPORT))
        self.r.transport.from_unit("ADC-1", msg)
        self.r.transport.from_unit("ADC-1", msg)
        self.assertEqual(len(entries(self.r, event_type=EventType.STATUS_REPORT)), before + 1)

    def test_software_update_is_logged_straight_away(self):
        self.assertIsNone(self.r.adc["ADC-1"].update_software("v2.5"))   # no error
        versions = [e.software_version for e in entries(self.r, event_type=EventType.STATUS_REPORT)]
        self.assertEqual(versions[-1], "v2.5")                           # no waiting for the next heartbeat
        self.assertEqual(self.r.adc["ADC-1"].update_software("  "), "enter a software version")

    def test_freeze_is_logged_when_confirmed(self):
        self.r.adc["ADC-1"].report_malfunction(HIGH_FAULT)
        self.r.run(3)
        last = entries(self.r, event_type=EventType.STATUS_CHANGE)[-1]
        self.assertEqual((last.operating_status, last.availability_status), ("ONLINE", "FROZEN"))

    def test_offline_logged_at_the_last_contact_and_online_when_back(self):
        self.r.run(10)
        self.r.adc["ADC-1"].set_connected(False)
        self.r.run(config.OFFLINE_AFTER_S + 1)
        offline = entries(self.r, event_type=EventType.STATUS_CHANGE)[-1]
        self.assertEqual(offline.operating_status, "OFFLINE")
        last_contact = START + timedelta(seconds=self.r.system.connection.last_contact("ADC-1"))
        self.assertEqual(offline.time, last_contact)
        self.r.adc["ADC-1"].set_connected(True)
        self.r.run(1)
        self.assertEqual(entries(self.r, event_type=EventType.STATUS_CHANGE)[-1].operating_status, "ONLINE")


class TestReports(unittest.TestCase):               # FR-INV-03, FR-REC-01 through the whole system

    def setUp(self):
        self.r = Rig()
        adc = self.r.adc["ADC-1"]
        self.r.login("ADC-1", "tech1")
        adc.restock("S2", MED, "L200", 30, EXPIRY)
        self.r.login("ADC-1", "nurse1")
        adc.dispense("S2", 3)

    def period(self):
        return START, self.r.system.now()

    def test_pharmacy_manager_gets_the_operation_report(self):
        report = self.r.system.operation_report("pmanager", "ADC-1", *self.period())
        self.assertEqual([row.quantity for row in report.rows], [30, 3])

    def test_others_cannot_get_the_operation_report(self):
        for user in ("nurse1", "itadmin"):
            with self.assertRaises(OperationRejected):
                self.r.system.operation_report(user, "ADC-1", *self.period())

    def test_it_administrator_gets_the_maintenance_report(self):
        self.r.adc["ADC-1"].report_malfunction(HIGH_FAULT)
        self.r.run(3)                                   # frozen once confirmed
        self.r.run(3600)
        report = self.r.system.maintenance_report("itadmin", "ADC-1", *self.period())
        self.assertEqual([(a.malfunction_type, a.severity) for a in report.alarms], [(HIGH_FAULT, "HIGH")])
        self.assertEqual(report.software_version, "v2.3")
        self.assertGreater(report.downtime, timedelta(minutes=59))

    def test_pharmacy_manager_cannot_get_the_maintenance_report(self):
        with self.assertRaises(OperationRejected):
            self.r.system.maintenance_report("pmanager", "ADC-1", *self.period())

    def test_period_must_be_in_order(self):
        start, end = self.period()
        with self.assertRaises(OperationRejected):
            self.r.system.operation_report("pmanager", "ADC-1", end + timedelta(hours=1), start)


class TestRoles(unittest.TestCase):

    def test_pharmacy_manager_may_restock_and_remove_but_not_dispense(self):
        r = Rig()
        resp = r.adc["ADC-1"].login("pmanager", "pharm123")
        self.assertEqual(set(resp["permittedActions"]), {"RESTOCK", "REMOVE", "VIEW_INVENTORY"})

    def test_pharmacy_technician_may_remove(self):
        r = Rig()
        self.assertIn("REMOVE", r.adc["ADC-1"].login("tech1", "tech123")["permittedActions"])


if __name__ == "__main__":
    unittest.main()
