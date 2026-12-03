"""M15 Event Logger (FR-REC-02) on its own. Each test names the rule it checks."""
import dataclasses
import unittest
from datetime import date, datetime

from monitoring.event_logger.event_logger import EventLogger, EventType, LogEntry


def t(hour, minute=0, second=0):
    return datetime(2026, 11, 6, hour, minute, second)


def dispense(event_id, unit_id="ADC-1", time=None, quantity=2, malfunction=None):
    return LogEntry(event_id=event_id, unit_id=unit_id, event_type=EventType.DISPENSE, time=time or t(10),
                    user="nurse1", malfunction_type=malfunction, slot="S4",
                    medication="acetaminophen 500 mg", quantity=quantity)


class TestAdding(unittest.TestCase):

    def setUp(self):
        self.log = EventLogger()

    def test_new_event_is_added(self):
        self.assertTrue(self.log.log_event(dispense("E1")))
        self.assertEqual(len(self.log.get_entries("ADC-1", t(0), t(23))), 1)

    def test_duplicate_identifier_is_rejected(self):
        # Invariant: no event appears in the log more than once.
        self.log.log_event(dispense("E1"))
        self.assertFalse(self.log.log_event(dispense("E1")))
        self.assertEqual(len(self.log.get_entries("ADC-1", t(0), t(23))), 1)

    def test_same_lot_dispensed_twice_is_two_events(self):
        self.assertTrue(self.log.log_event(dispense("E1")))
        self.assertTrue(self.log.log_event(dispense("E2")))

    def test_missing_details_are_rejected(self):
        incomplete = LogEntry(event_id="E1", unit_id="ADC-1", event_type=EventType.RESTOCK, time=t(10),
                              slot="S4", lot_number="L123")
        with self.assertRaises(ValueError):
            self.log.log_event(incomplete)

    def test_complete_restock_is_accepted(self):
        restock = LogEntry(event_id="E1", unit_id="ADC-1", event_type=EventType.RESTOCK, time=t(10),
                           user="tech1", slot="S4", medication="acetaminophen 500 mg",
                           lot_number="L123", quantity=20, expiry_date=date(2027, 3, 15))
        self.assertTrue(self.log.log_event(restock))

    def test_alarm_needs_malfunction_and_severity(self):
        alarm = LogEntry(event_id="E1", unit_id="ADC-1", event_type=EventType.ALARM, time=t(10),
                         malfunction_type="drawer_jam")
        with self.assertRaises(ValueError):
            self.log.log_event(alarm)

    def test_status_change_needs_at_least_one_status(self):
        with self.assertRaises(ValueError):
            self.log.log_event(LogEntry(event_id="E1", unit_id="ADC-1",
                                        event_type=EventType.STATUS_CHANGE, time=t(10)))
        self.assertTrue(self.log.log_event(LogEntry(event_id="E2", unit_id="ADC-1",
                                                    event_type=EventType.STATUS_CHANGE, time=t(10),
                                                    availability_status="FROZEN")))

    def test_status_report_needs_all_three_details(self):
        with self.assertRaises(ValueError):
            self.log.log_event(LogEntry(event_id="E1", unit_id="ADC-1", event_type=EventType.STATUS_REPORT,
                                        time=t(10), operating_status="ONLINE", software_version="v2.3"))
        self.assertTrue(self.log.log_event(LogEntry(event_id="E2", unit_id="ADC-1",
                                                    event_type=EventType.STATUS_REPORT, time=t(10),
                                                    operating_status="ONLINE", availability_status="IN SERVICE",
                                                    software_version="v2.3")))


class TestMalfunctionField(unittest.TestCase):

    def setUp(self):
        self.log = EventLogger()

    def test_unit_entries_record_the_current_malfunction_or_none(self):
        self.log.log_event(dispense("E1", time=t(10), malfunction="drawer_jam"))
        self.log.log_event(dispense("E2", time=t(11), malfunction=None))
        self.assertEqual([e.malfunction_type for e in self.log.get_entries("ADC-1", t(0), t(23))],
                         ["drawer_jam", None])

    def test_system_entries_record_unknown(self):
        entry = self.log.log_system_event("ADC-1", t(10), operating_status="OFFLINE")
        self.assertEqual(entry.malfunction_type, "unknown")

    def test_unit_may_not_send_unknown(self):
        with self.assertRaises(ValueError):
            self.log.log_event(dispense("E1", malfunction="unknown"))


class TestSystemEvents(unittest.TestCase):

    def setUp(self):
        self.log = EventLogger()

    def test_system_entries_get_unique_sys_identifiers(self):
        a = self.log.log_system_event("ADC-1", t(8, 30), operating_status="OFFLINE")
        b = self.log.log_system_event("ADC-2", t(9), availability_status="FROZEN")
        self.assertTrue(a.event_id.startswith("SYS-"))
        self.assertNotEqual(a.event_id, b.event_id)

    def test_unit_cannot_use_sys_prefix(self):
        with self.assertRaises(ValueError):
            self.log.log_event(dispense("SYS-1"))

    def test_system_entry_can_carry_both_statuses(self):
        e = self.log.log_system_event("ADC-1", t(10), "ONLINE", "IN SERVICE")
        self.assertEqual((e.event_type, e.operating_status, e.availability_status),
                         (EventType.STATUS_CHANGE, "ONLINE", "IN SERVICE"))


class TestNeverAltered(unittest.TestCase):

    def test_entries_cannot_be_changed(self):
        log = EventLogger()
        log.log_event(dispense("E1"))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            log.get_entries("ADC-1", t(0), t(23))[0].quantity = 7

    def test_changing_returned_lists_does_not_change_log(self):
        log = EventLogger()
        log.log_event(dispense("E1"))
        log.get_entries("ADC-1", t(0), t(23)).clear()
        log.get_recent(10).clear()
        self.assertEqual(len(log.get_entries("ADC-1", t(0), t(23))), 1)

    def test_no_update_or_delete_operations(self):
        # Invariant: no entry is ever deleted. Adding is the only change to the log.
        public = {name for name in dir(EventLogger) if not name.startswith("_")}
        self.assertEqual(public, {"log_event", "log_system_event", "get_entries",
                                  "get_last_entry", "get_recent"})


class TestQueries(unittest.TestCase):

    def setUp(self):
        self.log = EventLogger()

    def test_range_is_filtered_by_unit_and_time(self):
        self.log.log_event(dispense("E1", time=t(8)))
        self.log.log_event(dispense("E2", time=t(10)))
        self.log.log_event(dispense("E3", unit_id="ADC-2", time=t(10)))
        self.assertEqual([e.event_id for e in self.log.get_entries("ADC-1", t(9), t(17))], ["E2"])

    def test_range_bounds_are_inclusive(self):
        self.log.log_event(dispense("E1", time=t(9)))
        self.log.log_event(dispense("E2", time=t(17)))
        self.assertEqual(len(self.log.get_entries("ADC-1", t(9), t(17))), 2)

    def test_late_arrivals_are_sorted_by_event_time(self):
        self.log.log_event(dispense("E2", time=t(11)))
        self.log.log_event(dispense("E1", time=t(10)))
        self.assertEqual([e.event_id for e in self.log.get_entries("ADC-1", t(9), t(17))], ["E1", "E2"])

    def test_lookback_finds_status_before_period(self):
        self.log.log_system_event("ADC-1", t(8, 30), operating_status="OFFLINE")
        last = self.log.get_last_entry("ADC-1", EventType.STATUS_CHANGE, t(9))
        self.assertEqual(last.operating_status, "OFFLINE")

    def test_lookback_returns_none_when_nothing_earlier(self):
        self.log.log_event(dispense("E1", time=t(10)))
        self.assertIsNone(self.log.get_last_entry("ADC-1", EventType.STATUS_CHANGE, t(9)))

    def test_recent_returns_newest_last(self):
        for i in range(5):
            self.log.log_event(dispense("E%d" % i, time=t(10, i)))
        self.assertEqual([e.event_id for e in self.log.get_recent(2)], ["E3", "E4"])


if __name__ == "__main__":
    unittest.main()
