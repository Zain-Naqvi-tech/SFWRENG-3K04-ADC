"""M18 Report Generator (FR-INV-03, FR-REC-01) on its own, and with the Event Logger."""
import unittest
from datetime import date, datetime, timedelta

from monitoring.event_logger.event_logger import EventLogger, EventType, LogEntry
from monitoring.report_generator.report_generator import ReportGenerator

MED = "acetaminophen 500 mg"
_ids = iter(range(1, 10**6))


def t(hour, minute=0, second=0):
    return datetime(2026, 11, 6, hour, minute, second)


def entry(event_type, time, unit_id="ADC-1", **details):
    return LogEntry(event_id="E%d" % next(_ids), unit_id=unit_id, event_type=event_type, time=time, **details)


def restock(time, quantity=20, **kw):
    return entry(EventType.RESTOCK, time, slot="S4", medication=MED, lot_number="L123",
                 quantity=quantity, expiry_date=date(2027, 3, 15), user="tech1", **kw)


def dispense(time, quantity=2, **kw):
    return entry(EventType.DISPENSE, time, slot="S4", medication=MED, quantity=quantity,
                 user="nurse1", **kw)


def removal(time, quantity=5):
    return entry(EventType.REMOVAL, time, slot="S4", medication=MED, lot_number="L123", quantity=quantity)


def service(time, state, unit_id="ADC-1"):
    """A status change of the service state only."""
    return entry(EventType.STATUS_CHANGE, time, unit_id=unit_id, availability_status=state)


def connection(time, state, unit_id="ADC-1"):
    """A status change of the connection only."""
    return entry(EventType.STATUS_CHANGE, time, unit_id=unit_id, operating_status=state)


def status(time, op="ONLINE", av="IN SERVICE"):
    """A status change giving both, as the Monitor Controller logs them."""
    return entry(EventType.STATUS_CHANGE, time, operating_status=op, availability_status=av)


def version(time, v):
    """A status report, as logged for each heartbeat."""
    return entry(EventType.STATUS_REPORT, time, operating_status="ONLINE", availability_status="IN SERVICE",
                 software_version=v)


def alarm(time, malfunction="drawer_jam", severity="HIGH"):
    return entry(EventType.ALARM, time, malfunction_type=malfunction, severity=severity)


class TestOperationReport(unittest.TestCase):

    def setUp(self):
        self.rg = ReportGenerator()

    def report(self, entries):
        return self.rg.operation_report("ADC-1", t(9), t(17), entries)

    def test_lists_restocks_dispenses_and_removals(self):
        rows = self.report([restock(t(10)), dispense(t(11)), removal(t(12))]).rows
        self.assertEqual([r.event_type for r in rows],
                         [EventType.RESTOCK, EventType.DISPENSE, EventType.REMOVAL])

    def test_quantity_shown_for_each_type(self):
        rows = self.report([restock(t(10), quantity=20), dispense(t(11), quantity=3),
                            removal(t(12), quantity=5)]).rows
        self.assertEqual([r.quantity for r in rows], [20, 3, 5])

    def test_ignores_alarms_status_and_versions(self):
        rows = self.report([alarm(t(10)), version(t(10), "v2.3"), service(t(11), "FROZEN"),
                            dispense(t(12))]).rows
        self.assertEqual(len(rows), 1)

    def test_rows_are_in_time_order(self):
        rows = self.report([dispense(t(12)), restock(t(10))]).rows
        self.assertEqual([r.time for r in rows], [t(10), t(12)])

    def test_ignores_other_units_and_times_outside_the_period(self):
        rows = self.report([dispense(t(10), unit_id="ADC-2"), dispense(t(8)), dispense(t(18)),
                            dispense(t(10))]).rows
        self.assertEqual(len(rows), 1)

    def test_missing_user_is_allowed(self):
        report = self.report([removal(t(10))])
        self.assertIsNone(report.rows[0].user)
        self.assertIn("—", report.to_text())

    def test_empty_period(self):
        report = self.report([])
        self.assertEqual(report.rows, ())
        self.assertIn("No restocks", report.to_text())


class TestMaintenanceReport(unittest.TestCase):

    def setUp(self):
        self.rg = ReportGenerator()

    def report(self, entries, before=(None, None)):
        return self.rg.maintenance_report("ADC-1", t(9), t(17), entries, list(before))

    def test_lists_alarms_with_malfunction_and_severity(self):
        report = self.report([alarm(t(10), "drawer_jam", "HIGH"), alarm(t(12), "printer_failure", "LOW")])
        self.assertEqual([(a.malfunction_type, a.severity) for a in report.alarms],
                         [("drawer_jam", "HIGH"), ("printer_failure", "LOW")])

    def test_no_status_information_means_no_downtime(self):
        self.assertEqual(self.report([]).downtime, timedelta(0))

    def test_frozen_then_in_service(self):
        report = self.report([service(t(10), "FROZEN"), service(t(11), "IN SERVICE")])
        self.assertEqual(report.downtime, timedelta(hours=1))

    def test_frozen_then_shut_down_counts_continuously(self):
        report = self.report([service(t(10), "FROZEN"), service(t(11), "SHUT DOWN"),
                              service(t(12), "IN SERVICE")])
        self.assertEqual(report.downtime, timedelta(hours=2))

    def test_still_down_at_end_counts_to_end(self):
        self.assertEqual(self.report([service(t(16), "SHUT DOWN")]).downtime, timedelta(hours=1))

    def test_offline_counts_as_downtime(self):
        report = self.report([connection(t(10), "OFFLINE"), connection(t(10, 30), "ONLINE")])
        self.assertEqual(report.downtime, timedelta(minutes=30))

    def test_offline_before_period_counts_from_start(self):
        # Silent from 8:30; the period starts at 9:00; back at 11:00.
        report = self.report([status(t(11))], before=(status(t(8, 30), op="OFFLINE"), None))
        self.assertEqual(report.downtime, timedelta(hours=2))

    def test_down_if_either_status_is_down(self):
        report = self.report([status(t(10), av="FROZEN"), status(t(11))])
        self.assertEqual(report.downtime, timedelta(hours=1))

    def test_status_change_keeps_the_other_status(self):
        # Frozen at 10, offline at 11, back online at 12 but still frozen, in service at 13.
        report = self.report([service(t(10), "FROZEN"), connection(t(11), "OFFLINE"),
                              connection(t(12), "ONLINE"), service(t(13), "IN SERVICE")])
        self.assertEqual(report.downtime, timedelta(hours=3))

    def test_version_is_the_last_one_in_period(self):
        report = self.report([version(t(10), "v2.3"), version(t(15), "v2.4")])
        self.assertEqual(report.software_version, "v2.4")

    def test_version_falls_back_to_before_period(self):
        report = self.report([service(t(10), "FROZEN")], before=(None, version(t(8), "v2.3")))
        self.assertEqual(report.software_version, "v2.3")

    def test_no_version_anywhere_is_unknown(self):
        report = self.report([service(t(10), "FROZEN")])
        self.assertIsNone(report.software_version)
        self.assertIn("unknown", report.to_text())

    def test_text_shows_downtime(self):
        report = self.report([service(t(10), "FROZEN"), service(t(11, 30, 15), "IN SERVICE")])
        self.assertIn("1h 30m 15s", report.to_text())


class TestWithEventLogger(unittest.TestCase):
    """The calls the Monitor Controller makes for each report."""

    def test_both_reports_from_the_log(self):
        log = EventLogger()
        log.log_system_event("ADC-1", t(8), "ONLINE", "IN SERVICE")
        for e in [version(t(8), "v2.3"), restock(t(10)), dispense(t(11)),
                  alarm(t(12), "drawer_jam", "HIGH"), dispense(t(10), unit_id="ADC-2")]:
            log.log_event(e)
        log.log_system_event("ADC-1", t(12, 0, 5), "ONLINE", "FROZEN")
        log.log_system_event("ADC-1", t(13), "ONLINE", "IN SERVICE")
        log.log_system_event("ADC-1", t(15), "OFFLINE", "IN SERVICE")

        rg = ReportGenerator()
        entries = log.get_entries("ADC-1", t(9), t(17))
        op = rg.operation_report("ADC-1", t(9), t(17), entries)
        self.assertEqual([r.event_type for r in op.rows], [EventType.RESTOCK, EventType.DISPENSE])

        before = [log.get_last_entry("ADC-1", EventType.STATUS_CHANGE, t(9)),
                  log.get_last_entry("ADC-1", EventType.STATUS_REPORT, t(9))]
        mr = rg.maintenance_report("ADC-1", t(9), t(17), entries, before)
        self.assertEqual(len(mr.alarms), 1)
        # Frozen 12:00:05-13:00, plus offline from 15:00 to the end at 17:00.
        self.assertEqual(mr.downtime, timedelta(hours=2, minutes=59, seconds=55))
        self.assertEqual(mr.software_version, "v2.3")


if __name__ == "__main__":
    unittest.main()
