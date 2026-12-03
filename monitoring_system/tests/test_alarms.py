"""FR-ALM-01, FR-ALM-02, FR-ALM-03 and their invariants."""
import unittest

from monitoring.common import config
from monitoring.monitor_controller.system import OperationRejected
from tests.helpers import CRITICAL_FAULT, HIGH_FAULT, LOW_FAULT, Rig


class TestAlarmReception(unittest.TestCase):           # FR-ALM-01
    def setUp(self):
        self.r = Rig()

    def test_alarm_stored_active_and_admin_notified(self):
        aid = self.r.adc["ADC-1"].report_malfunction(LOW_FAULT)
        self.assertEqual(self.r.alarm("ADC-1", aid)["status"], "ACTIVE")
        self.assertIn(aid, self.r.system.notifier.for_role("IT_ADMINISTRATOR")[-1]["message"])

    def test_alarm_shows_malfunction_category_and_severity(self):
        aid = self.r.adc["ADC-1"].report_malfunction("overheating")
        a = self.r.alarm("ADC-1", aid)
        self.assertEqual((a["malfunction"], a["category"], a["severity"]),
                         ("overheating", "ELECTRICAL", "CRITICAL"))

    def test_unknown_malfunction_is_accepted_as_high(self):
        # A real fault is never rejected just because the table doesn't know it.
        aid = self.r.adc["ADC-1"].report_malfunction("unknown_fault")
        self.assertEqual(self.r.adc["ADC-1"].last_reply["type"], "ACK")
        a = self.r.alarm("ADC-1", aid)
        self.assertEqual((a["category"], a["severity"]), ("UNCLASSIFIED", "HIGH"))
        self.r.run(3)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "FROZEN")

    def test_duplicate_alarm_id_creates_one_alarm(self):
        adc = self.r.adc["ADC-1"]
        adc.malfunction = LOW_FAULT
        adc._send("MALFUNCTION", alarmId="D1")
        adc._send("MALFUNCTION", alarmId="D1")
        self.assertEqual(len(self.r.system.snapshot()["alarms"]), 1)

    def test_unacknowledged_alarm_escalates(self):
        self.r.adc["ADC-1"].report_malfunction(LOW_FAULT)
        self.r.run(121)
        self.assertEqual(self.r.system.snapshot()["alarms"][0]["status"], "ESCALATED")


class TestFreezeShutdown(unittest.TestCase):           # FR-ALM-02
    def setUp(self):
        self.r = Rig()

    def test_low_alarm_no_command(self):
        self.r.adc["ADC-1"].report_malfunction(LOW_FAULT)
        self.r.run(5)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "IN SERVICE")

    def test_high_alarm_freezes_after_confirmation(self):
        self.r.adc["ADC-1"].report_malfunction(HIGH_FAULT)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "FREEZE PENDING")   # INV-ALM-02b: not FROZEN yet
        self.r.run(3)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "FROZEN")
        self.assertEqual(self.r.adc["ADC-1"].mode, "FROZEN")
        self.assertEqual(self.r.unit_row("ADC-2")["service"], "IN SERVICE")      # INV-ALM-02a: only the source unit

    def test_critical_alarm_shuts_down(self):
        self.r.adc["ADC-1"].report_malfunction(CRITICAL_FAULT)
        self.r.run(3)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "SHUT DOWN")
        roles = {n["recipient"] for n in self.r.system.notifier.recent(10) if "SHUT DOWN" in n["message"]}
        self.assertEqual(roles, {"IT_ADMINISTRATOR", "HOSPITAL_MANAGER"})   # FR-ALM-03 notification

    def test_critical_while_frozen_escalates_to_shutdown(self):            # INV-ALM-02d
        self.r.adc["ADC-1"].report_malfunction(HIGH_FAULT)
        self.r.run(3)
        self.r.adc["ADC-1"].report_malfunction(CRITICAL_FAULT)
        self.r.run(3)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "SHUT DOWN")

    def test_high_while_shut_down_does_not_weaken(self):                   # INV-ALM-02d
        self.r.adc["ADC-1"].report_malfunction(CRITICAL_FAULT)
        self.r.run(3)
        self.r.adc["ADC-1"].report_malfunction(HIGH_FAULT)
        self.r.run(3)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "SHUT DOWN")

    def test_no_confirmation_becomes_unconfirmed(self):                    # US-ALM-01 off-normal
        self.r.adc["ADC-1"].set_ignore_commands(True)
        self.r.adc["ADC-1"].report_malfunction(CRITICAL_FAULT)
        self.r.run(11)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "UNCONFIRMED")
        self.assertEqual(self.r.unit_row("ADC-1")["availability"], "UNAVAILABLE")
        self.assertTrue(any("may still be dispensing" in n["message"] and n["priority"] == "CRITICAL"
                            for n in self.r.system.notifier.recent(10)))

    def test_unconfirmed_command_is_resent_until_confirmed(self):
        adc = self.r.adc["ADC-1"]
        adc.set_ignore_commands(True)
        aid = adc.report_malfunction(HIGH_FAULT)
        self.r.run(40)                                           # ignored, and ignored when resent
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "UNCONFIRMED")
        self.r.system.acknowledge_alarm("itadmin", "ADC-1/" + aid)
        adc.clear_condition()
        adc.set_ignore_commands(False)                           # cabinet obeys again
        self.r.run(15)                                           # next resend is confirmed
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "FROZEN")
        self.assertEqual(adc.mode, "FROZEN")
        self.r.system.request_release("itadmin", "ADC-1")        # Return to service available again
        self.r.run(3)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "IN SERVICE")
        resends = [e for e in self.r.system.audit.entries(100) if e["action"] == "RESEND_COMMAND"]
        self.assertEqual(len(resends), 1)                        # noted once, not every 10 s


class TestReturnToService(unittest.TestCase):          # FR-ALM-03, US-ALM-02
    def setUp(self):
        self.r = Rig()
        self.aid = self.r.adc["ADC-1"].report_malfunction(HIGH_FAULT)
        self.r.run(3)

    def resolve(self):
        key = "ADC-1/" + self.aid
        self.r.system.acknowledge_alarm("itadmin", key)
        self.r.adc["ADC-1"].clear_condition()

    def test_rejected_while_alarm_unresolved(self):                        # INV-ALM-03b
        with self.assertRaises(OperationRejected):
            self.r.system.request_release("itadmin", "ADC-1")
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "FROZEN")

    def test_rejected_for_non_admin(self):
        self.resolve()
        with self.assertRaises(OperationRejected):
            self.r.system.request_release("manager", "ADC-1")

    def test_release_after_resolution(self):
        self.resolve()
        self.r.system.request_release("itadmin", "ADC-1")
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "FROZEN")            # INV-ALM-03a: wait for confirm
        self.r.run(3)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "IN SERVICE")
        self.assertEqual(self.r.unit_row("ADC-1")["availability"], "AVAILABLE")

    def test_unresolved_low_alarm_does_not_block_release(self):            # INV-ALM-03b
        self.resolve()
        self.r.adc["ADC-1"].report_malfunction(LOW_FAULT)       # new LOW alarm, left unresolved
        self.r.run(1)
        self.r.system.request_release("itadmin", "ADC-1")       # accepted: only HIGH/CRITICAL block
        self.r.run(3)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "IN SERVICE")
        self.assertIn("ACTIVE", [a["status"] for a in self.r.system.snapshot()["alarms"]])

    def test_acknowledged_but_not_cleared_high_alarm_still_blocks(self):   # INV-ALM-03b
        self.r.system.acknowledge_alarm("itadmin", "ADC-1/" + self.aid)   # fault still present
        with self.assertRaises(OperationRejected):
            self.r.system.request_release("itadmin", "ADC-1")

    def test_release_without_confirmation_stays_frozen(self):
        self.resolve()
        self.r.adc["ADC-1"].set_ignore_commands(True)
        self.r.system.request_release("itadmin", "ADC-1")
        self.r.run(11)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "FROZEN")


class TestAlarmResolution(unittest.TestCase):          # FR-ALM-01 resolution, FR-ALM-03
    def setUp(self):
        self.r = Rig()
        self.aid = self.r.adc["ADC-1"].report_malfunction(HIGH_FAULT)
        self.r.run(3)
        self.key = "ADC-1/" + self.aid

    def status(self):
        return self.r.alarm("ADC-1", self.aid)["status"]

    def test_acknowledged_alarm_stays_while_fault_is_still_reported(self):
        self.r.system.acknowledge_alarm("itadmin", self.key)
        self.r.run(2 * config.HEARTBEAT_INTERVAL_S)   # heartbeats keep reporting the fault
        self.assertEqual(self.status(), "ACKNOWLEDGED")

    def test_acknowledged_then_fixed_resolves(self):
        self.r.system.acknowledge_alarm("itadmin", self.key)
        self.r.adc["ADC-1"].clear_condition()
        self.assertEqual(self.status(), "RESOLVED")

    def test_fixed_before_acknowledgement_is_not_resolved_yet(self):
        self.r.adc["ADC-1"].clear_condition()
        self.assertEqual(self.status(), "ACTIVE")      # must be acknowledged first

    def test_fixed_then_acknowledged_resolves_and_unit_can_be_released(self):
        # The case that used to leave the unit frozen for good.
        self.r.adc["ADC-1"].clear_condition()
        self.r.run(60)
        self.r.system.acknowledge_alarm("itadmin", self.key)
        self.assertEqual(self.status(), "RESOLVED")
        self.r.system.request_release("itadmin", "ADC-1")
        self.r.run(3)
        self.assertEqual(self.r.unit_row("ADC-1")["service"], "IN SERVICE")

    def test_any_message_without_the_fault_resolves_it(self):
        # Not only heartbeats: a login request with no malfunction counts too.
        self.r.system.acknowledge_alarm("itadmin", self.key)
        self.r.adc["ADC-1"].malfunction = None
        self.r.adc["ADC-1"].login("nurse1", "nurse123")
        self.assertEqual(self.status(), "RESOLVED")

    def test_silence_never_resolves(self):
        self.r.system.acknowledge_alarm("itadmin", self.key)
        self.r.adc["ADC-1"].set_connected(False)
        self.r.adc["ADC-1"].malfunction = None      # fixed while cut off, but unreported
        self.r.run(config.OFFLINE_AFTER_S + 1)
        self.assertEqual(self.status(), "ACKNOWLEDGED")

    def test_a_different_malfunction_resolves_the_old_one(self):
        # One malfunction at a time: a new one means the old one has gone.
        self.r.system.acknowledge_alarm("itadmin", self.key)
        new = self.r.adc["ADC-1"].report_malfunction(LOW_FAULT)
        self.assertEqual(self.status(), "RESOLVED")
        self.assertEqual(self.r.alarm("ADC-1", new)["status"], "ACTIVE")


class TestClassification(unittest.TestCase):
    def test_every_category_has_all_three_severities(self):
        from monitoring.alarm_manager.alarm_manager import MALFUNCTIONS
        for category in ("SOFTWARE", "HARDWARE", "ELECTRICAL"):
            severities = {sev for cat, sev in MALFUNCTIONS.values() if cat == category}
            self.assertEqual(severities, {"LOW", "HIGH", "CRITICAL"}, category)

    def test_every_rating_is_a_valid_severity(self):
        from monitoring.common import config
        from monitoring.alarm_manager.alarm_manager import MALFUNCTIONS
        self.assertTrue(all(sev in config.SEVERITIES for _, sev in MALFUNCTIONS.values()))


if __name__ == "__main__":
    unittest.main()
