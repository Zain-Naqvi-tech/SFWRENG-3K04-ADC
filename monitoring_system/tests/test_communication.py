"""FR-COM-01, FR-COM-02, FR-COM-04."""
import json
import unittest

from monitoring.common import config
from monitoring.dashboard.status_view import availability

UNRESPONSIVE = config.UNRESPONSIVE_AFTER_S + 1    # just past the UNRESPONSIVE limit
OFFLINE = config.OFFLINE_AFTER_S + 1              # just past the OFFLINE limit
from tests.helpers import CRITICAL_FAULT, HIGH_FAULT, LOW_FAULT, Rig


class TestMessageExchange(unittest.TestCase):          # FR-COM-01
    def setUp(self):
        self.r = Rig()

    def test_valid_message_is_acknowledged(self):
        self.r.adc["ADC-1"].report_malfunction(LOW_FAULT)
        self.assertEqual(self.r.adc["ADC-1"].last_reply["type"], "ACK")

    def test_malformed_message_is_rejected(self):
        self.r.adc["ADC-1"].send_malformed()
        self.assertEqual(self.r.adc["ADC-1"].last_reply["type"], "NACK")
        self.assertEqual(self.r.system.audit.entries()[-1]["action"], "REJECT_MESSAGE")

    def test_unregistered_unit_is_rejected(self):
        replies = []
        self.r.transport.attach_unit("ADC-9", lambda raw: replies.append(json.loads(raw)))
        self.r.transport.from_unit("ADC-9", json.dumps(
            {"type": "HEARTBEAT", "cabinetId": "ADC-9", "seq": 1, "timestamp": 0, "malfunctionType": None,
             "softwareVersion": "v2.3"}))
        self.assertEqual(replies[-1]["type"], "NACK")

    def test_duplicate_sequence_number_is_acked_but_not_stored(self):
        msg = json.dumps({"type": "MALFUNCTION", "cabinetId": "ADC-2", "seq": 100, "timestamp": 0,
                          "alarmId": "X1", "malfunctionType": LOW_FAULT})
        self.r.transport.from_unit("ADC-2", msg)
        self.r.transport.from_unit("ADC-2", msg)
        self.assertEqual(len([a for a in self.r.system.snapshot()["alarms"] if a["alarmId"] == "X1"]), 1)

    def test_message_without_malfunction_field_is_rejected(self):
        # A missing field must never be read as "no fault".
        self.r.transport.from_unit("ADC-1", json.dumps(
            {"type": "HEARTBEAT", "cabinetId": "ADC-1", "seq": 500, "timestamp": 0, "softwareVersion": "v2.3"}))
        self.assertEqual(self.r.adc["ADC-1"].last_reply["type"], "NACK")

    def test_alarm_without_a_malfunction_is_rejected(self):
        self.r.transport.from_unit("ADC-1", json.dumps(
            {"type": "MALFUNCTION", "cabinetId": "ADC-1", "seq": 501, "timestamp": 0,
             "alarmId": "N1", "malfunctionType": None}))
        self.assertEqual(self.r.adc["ADC-1"].last_reply["type"], "NACK")
        self.assertEqual(self.r.system.snapshot()["alarms"], [])

    def test_still_online_just_before_the_limit(self):
        self.r.adc["ADC-1"]._last_heartbeat = 10**9   # stop heartbeats
        self.r.run(config.UNRESPONSIVE_AFTER_S - 1)
        self.assertEqual(self.r.unit_row("ADC-1")["connection"], "ONLINE")

    def test_supports_many_units(self):
        for i in range(3, 20):
            self.r.system.register_unit("ADC-%d" % i, "Ward %d" % i)
        self.assertEqual(len(self.r.system.snapshot()["units"]), 19)


class TestConnectionMonitor(unittest.TestCase):        # FR-COM-02, US-COM-01
    def setUp(self):
        self.r = Rig()

    def test_heartbeats_keep_unit_online(self):
        self.r.run(6 * config.HEARTBEAT_INTERVAL_S)
        self.assertEqual(self.r.unit_row("ADC-1")["connection"], "ONLINE")

    def test_unit_goes_unresponsive_then_offline_and_admin_is_notified(self):
        self.r.adc["ADC-1"].set_connected(False)
        self.r.run(UNRESPONSIVE)
        self.assertEqual(self.r.unit_row("ADC-1")["connection"], "UNRESPONSIVE")
        self.r.run(OFFLINE - UNRESPONSIVE)
        u = self.r.unit_row("ADC-1")
        self.assertEqual(u["connection"], "OFFLINE")
        self.assertTrue(u["stale"])
        n = [x for x in self.r.system.notifier.for_role("IT_ADMINISTRATOR") if "stopped communicating" in x["message"]]
        self.assertEqual(len(n), 1)
        self.assertLessEqual(n[0]["time"] - u["lastContact"], config.OFFLINE_NOTIFY_LIMIT_S)

    def test_late_heartbeat_brings_unresponsive_unit_back_online(self):
        adc = self.r.adc["ADC-1"]
        adc._last_heartbeat = 10**9          # stop heartbeats
        self.r.run(UNRESPONSIVE)
        self.assertEqual(self.r.unit_row("ADC-1")["connection"], "UNRESPONSIVE")
        adc._last_heartbeat = None           # the next heartbeat arrives, late
        self.r.run(1)
        self.assertEqual(self.r.unit_row("ADC-1")["connection"], "ONLINE")
        self.assertFalse(any("stopped communicating" in x["message"] for x in self.r.system.notifier.recent(50)))

    def test_nothing_is_sent_to_an_unresponsive_unit(self):
        replies = []
        self.r.transport.attach_unit("ADC-1", lambda raw: replies.append(json.loads(raw)))
        self.r.adc["ADC-1"]._last_heartbeat = 10**9
        self.r.run(UNRESPONSIVE)
        self.assertEqual(self.r.unit_row("ADC-1")["connection"], "UNRESPONSIVE")
        self.assertEqual(replies, [])

    def test_reconnect_returns_online_and_clears_stale(self):
        self.r.adc["ADC-1"].set_connected(False)
        self.r.run(OFFLINE)
        self.r.adc["ADC-1"].set_connected(True)
        self.r.run(1)
        u = self.r.unit_row("ADC-1")
        self.assertEqual(u["connection"], "ONLINE")
        self.assertFalse(u["stale"])
        self.assertIsNotNone(self.r.system.connection.downtime("ADC-1")[0][1])


class TestAvailability(unittest.TestCase):              # FR-COM-04 table
    def test_table(self):
        self.assertEqual(availability("OFFLINE", "IN SERVICE"), "STATUS UNKNOWN")
        self.assertEqual(availability("UNRESPONSIVE", "FROZEN"), "STATUS UNKNOWN")
        self.assertEqual(availability("ONLINE", "IN SERVICE"), "AVAILABLE")
        for svc in ("FREEZE PENDING", "FROZEN", "SHUTDOWN PENDING", "SHUT DOWN", "UNCONFIRMED"):
            self.assertEqual(availability("ONLINE", svc), "UNAVAILABLE")

    def test_dashboard_shows_every_unit_at_once(self):          # US-COM-03 off-normal
        r = Rig()
        r.adc["ADC-1"].report_malfunction(HIGH_FAULT)
        r.run(3)
        r.adc["ADC-2"].set_connected(False)
        r.run(OFFLINE)
        self.assertEqual(r.unit_row("ADC-1")["service"], "FROZEN")
        self.assertEqual(r.unit_row("ADC-2")["connection"], "OFFLINE")


if __name__ == "__main__":
    unittest.main()
