"""Monitor Controller: creates the modules and connects them through their interfaces.

This is the only place that knows which concrete module talks to which. It
routes data between modules and makes no decisions of its own: every rule
lives in the module that hides it. The dashboard (web_ui) and the tests only
use the operations below.

Operations
  register_unit(unit_id, location)
  sign_in(user_id, password) -> role                         raises OperationRejected
  acknowledge_alarm(user_id, alarm_key)                      raises OperationRejected
  request_release(user_id, unit_id)                       raises OperationRejected
  operation_report(user_id, unit_id, start, end)          raises OperationRejected
  maintenance_report(user_id, unit_id, start, end)        raises OperationRejected
  skip_day()                                                 demo control: the date moves on one day
  now() -> datetime                                          the current calendar date and time
  tick()
  snapshot() -> dict                                         everything the dashboard shows

Routing of unit messages (each one has already passed FR-COM-01 in the Comms Link)
  every message      -> Alarm Manager (the unit's current malfunction)
  RESTOCK / DISPENSE / REMOVAL
                     -> Event Logger, then Inventory Manager, then Alert Unit
  MALFUNCTION        -> Event Logger, then Alarm Manager (raises the alarm), then service controller
  LOGIN_REQUEST      -> Access Control, then Event Logger and Audit Log
  HEARTBEAT          -> Event Logger: a status report (operating, availability, software version)
  Each event is logged first and routed on only if the Event Logger accepted it,
  so a resent event never changes anything twice.

Status changes: on every tick, each unit's connection (ONLINE or OFFLINE) and
confirmed service state (IN SERVICE, FROZEN, SHUT DOWN) are compared with the
last ones logged, and any change is logged. A lost connection is logged at the
time of the unit's last message.

Time: the clock counts seconds. Calendar time = config.START_TIME + clock
seconds + days skipped. Only the date moves when a day is skipped, so the
connection and escalation timers are unaffected.
"""
import threading
from datetime import timedelta

from ..access_control.access_control import AccessControl
from ..alarm_manager.alarm_manager import AlarmManager
from ..alarm_manager.service_controller import ServiceStateController, ReleaseRejected
from ..alert_unit.alert_unit import AlertUnit
from ..alert_unit.notifier import Notifier
from ..common import config
from ..common.registry import UnitRegistry
from ..communication_monitor.connection_monitor import ConnectionMonitor
from ..comms_link.adc_link import ADCLink, MessageRejected
from ..dashboard import status_view
from ..event_logger.audit_log import AuditLog
from ..event_logger.event_logger import EventLogger, EventType, LogEntry
from ..inventory_manager.inventory_manager import InventoryManager
from ..report_generator.report_generator import ReportGenerator

# Service states that are logged. Pending and unconfirmed states are not,
# because the unit has not confirmed them (INV-ALM-02b).
LOGGED_SERVICE_STATES = ("IN SERVICE", "FROZEN", "SHUT DOWN")

INVENTORY_EVENTS = {"RESTOCK": EventType.RESTOCK, "DISPENSE": EventType.DISPENSE,
                    "REMOVAL": EventType.REMOVAL}


class OperationRejected(Exception):
    """A user operation was refused. The message is the reason shown to the user."""


class MonitoringSystem:
    def __init__(self, clock, transport, audit_path=None):
        self.lock = threading.RLock()
        self.clock = clock
        self._days_skipped = 0
        self.audit = AuditLog(clock, audit_path)
        self.events = EventLogger()
        self.notifier = Notifier(clock)
        self.registry = UnitRegistry()
        self.access = AccessControl()
        self.link = ADCLink(transport, self.registry, self.audit, clock)
        self.connection = ConnectionMonitor(self.notifier, self.audit, clock)
        self.alarms = AlarmManager(self.notifier, self.audit, clock)
        self.controller = ServiceStateController(self.link, self.alarms, self.connection, self.access,
                                                 self.notifier, self.audit, clock)
        self._today = self.now().date()
        self.inventory = InventoryManager(self._today)
        self.alert_unit = AlertUnit()
        self.reports = ReportGenerator()
        self._logged_status = {}   # unit_id -> (operating, availability) last logged

        self.link.on_contact(self.connection.record_contact)
        # Every message reports the unit's current malfunction (or none); an
        # acknowledged alarm resolves once its malfunction is no longer reported.
        self.link.on_message(lambda msg: self.alarms.observe(msg.unit_id, msg.fields["malfunctionType"]))
        self.link.on("HEARTBEAT", self._on_heartbeat)
        self.link.on("MALFUNCTION", self._on_malfunction)
        self.link.on("COMMAND_CONFIRM",
                     lambda msg: self.controller.on_confirm(msg.unit_id, msg.fields["commandId"]))
        self.link.on("LOGIN_REQUEST", self._on_login_request)
        for msg_type in INVENTORY_EVENTS:
            self.link.on(msg_type, self._on_inventory)

    # ---------- time ----------
    def _real_time(self, seconds):
        return config.START_TIME + timedelta(seconds=seconds, days=self._days_skipped)

    def now(self):
        return self._real_time(self.clock.now())

    # ---------- setup ----------
    def register_unit(self, unit_id, location):
        with self.lock:
            self.registry.register(unit_id, location)
            self.connection.start_tracking(unit_id)
            self.controller.start_tracking(unit_id)
            # The starting status, so every later change has something to compare with.
            self.events.log_system_event(unit_id, self.now(), "ONLINE", "IN SERVICE")
            self._logged_status[unit_id] = ("ONLINE", "IN SERVICE")

    # ---------- logging helpers ----------
    def _unit_entry(self, msg, event_type, event_id=None, **details):
        """A log entry for an event the unit reported in `msg`."""
        return LogEntry(event_id=event_id or "%s-%d" % (msg.unit_id, msg.seq),
                        unit_id=msg.unit_id, event_type=event_type,
                        time=self._real_time(msg.timestamp),
                        malfunction_type=msg.fields["malfunctionType"], **details)

    def _log(self, entry):
        try:
            return self.events.log_event(entry)
        except ValueError as err:
            raise MessageRejected(str(err))

    # ---------- ADC message handlers ----------
    def _on_heartbeat(self, msg):
        # FR-REC-02: every heartbeat is logged as a status report. The unit is
        # communicating (it just sent this); its availability is the service
        # state, in the logged vocabulary (IN SERVICE, FROZEN, SHUT DOWN).
        svc = self.controller.state(msg.unit_id)
        availability = svc if svc in LOGGED_SERVICE_STATES else self._logged_status[msg.unit_id][1]
        self._log(self._unit_entry(msg, EventType.STATUS_REPORT, operating_status="ONLINE",
                                   availability_status=availability,
                                   software_version=msg.fields["softwareVersion"]))

    def _on_malfunction(self, msg):
        f = msg.fields
        _, severity = self.alarms.classify(f["malfunctionType"])
        # The unit reported a malfunction; the system turns it into an alarm.
        # One entry per alarm ID, so a re-sent report (FR-ALM-01 duplicate) is not logged twice.
        entry = self._unit_entry(msg, EventType.ALARM, severity=severity,
                                 event_id="%s-alarm-%s" % (msg.unit_id, f["alarmId"]))
        if not self._log(entry):
            return
        try:
            alarm = self.alarms.receive(msg.unit_id, f["alarmId"], f["malfunctionType"])
        except ValueError as err:
            raise MessageRejected(str(err))
        if alarm is not None:
            self.controller.handle_alarm(alarm.unit_id, alarm.severity)

    def _on_login_request(self, msg):
        f = msg.fields
        decision = self.access.decide_unit_login(f["userId"], f["credentials"],
                                                 self.controller.state(msg.unit_id))
        self.audit.record(f["userId"], msg.unit_id, "UNIT_LOGIN",
                          "APPROVE" if decision.approved else "DENY",
                          ", ".join(decision.actions) if decision.approved else decision.reason)
        self._log(self._unit_entry(msg, EventType.ACCESS, user=f["userId"],
                                   access_action="login_approved" if decision.approved else "login_denied"))
        self.link.send_login_response(msg.unit_id, f["requestId"], decision)

    def _on_inventory(self, msg):
        f, unit_id = msg.fields, msg.unit_id
        entry = self._unit_entry(msg, INVENTORY_EVENTS[msg.type], user=f["userId"], slot=f["slot"],
                                 medication=f["medication"], lot_number=f.get("lotNumber"),
                                 quantity=f["quantity"], expiry_date=f.get("expiryDate"))
        if not self._log(entry):
            return
        try:
            if msg.type == "RESTOCK":
                self.inventory.record_restock(unit_id, f["slot"], f["medication"], f["lotNumber"],
                                              f["quantity"], f["expiryDate"])
            elif msg.type == "DISPENSE":
                self.inventory.record_dispense(unit_id, f["slot"], f["medication"], f["quantity"])
            else:
                self.inventory.record_removal(unit_id, f["slot"], f["medication"], f["lotNumber"],
                                              f["quantity"])
        except ValueError as err:
            # Logged as reported, but the records refuse it: NACK, and the audit log says why.
            raise MessageRejected(str(err))
        self._sync_inventory_alerts()

    # ---------- inventory alerts ----------
    def _sync_inventory_alerts(self):
        raised, cleared = self.alert_unit.sync_inventory_alerts(self.inventory.get_active_issues(), self.now())
        for a in raised:
            words = {"low_stock": "low stock", "near_expiry": "near expiry", "expired": "EXPIRED"}[a.kind]
            self.notifier.notify(a.recipient, a.unit_id,
                                 "%s %s: %s, %d left, expires %s" % (a.slot, words, a.medication,
                                                                     a.remaining_quantity, a.expiry_date or "-"),
                                 "CRITICAL" if a.kind == "expired" else "WARNING")
        for a in cleared:
            self.notifier.notify(a.recipient, a.unit_id, "%s %s alert cleared" % (a.slot, a.kind.replace("_", " ")),
                                 "INFO")

    def _check_date(self):
        today = self.now().date()
        if today != self._today:
            self._today = today
            self.inventory.set_date(today)
            self._sync_inventory_alerts()

    # ---------- status changes ----------
    def _log_status_changes(self):
        for unit in self.registry.all():
            c = unit.unit_id
            last_op, last_av = self._logged_status[c]
            op = "OFFLINE" if self.connection.state(c) == "OFFLINE" else "ONLINE"
            svc = self.controller.state(c)
            av = svc if svc in LOGGED_SERVICE_STATES else last_av
            if (op, av) == (last_op, last_av):
                continue
            if op == "OFFLINE" and last_op != "OFFLINE":
                time = self._real_time(self.connection.last_contact(c))   # when it actually went silent
            else:
                time = self.now()
            self.events.log_system_event(c, time, operating_status=op, availability_status=av)
            self._logged_status[c] = (op, av)

    # ---------- user operations ----------
    def sign_in(self, user_id, password):
        with self.lock:
            role = self.access.authenticate(user_id, password)
            if role is None:
                self.audit.record(user_id, None, "SIGN_IN", "DENIED", "credentials")
                raise OperationRejected("sign-in failed")
            # Only the pharmacy manager and IT administrator use the monitoring system.
            if not self.access.has_permission(user_id, "SIGN_IN"):
                self.audit.record(user_id, None, "SIGN_IN", "DENIED", "role %s" % role)
                raise OperationRejected("%s can't sign in to the monitoring system" % role.replace("_", " ").lower())
            self.audit.record(user_id, None, "SIGN_IN", "OK")
            return role

    def acknowledge_alarm(self, user_id, alarm_key):
        with self.lock:
            if not self.access.has_permission(user_id, "ACKNOWLEDGE_ALARM"):
                self.audit.record(user_id, None, "ACKNOWLEDGE_ALARM", "REJECTED", "not permitted")
                raise OperationRejected("only an IT administrator can acknowledge alarms")
            try:
                self.alarms.acknowledge(alarm_key, user_id)
            except ValueError as err:
                raise OperationRejected(str(err))

    def request_release(self, user_id, unit_id):
        with self.lock:
            try:
                self.controller.request_release(unit_id, user_id)
            except ReleaseRejected as err:
                raise OperationRejected(str(err))

    def _check_report_request(self, user_id, permission, unit_id, start, end, who):
        if not self.access.has_permission(user_id, permission):
            self.audit.record(user_id, unit_id, permission, "REJECTED", "not permitted")
            raise OperationRejected("only the %s can request this report" % who)
        if not self.registry.is_registered(unit_id):
            raise OperationRejected("unknown unit %s" % unit_id)
        if start > end:
            raise OperationRejected("the period must start before it ends")

    def operation_report(self, user_id, unit_id, start, end):
        """FR-INV-03. Requested by the pharmacy manager."""
        with self.lock:
            self._check_report_request(user_id, "REQUEST_OPERATION_REPORT", unit_id, start, end,
                                       "pharmacy manager")
            entries = self.events.get_entries(unit_id, start, end)
            self.audit.record(user_id, unit_id, "OPERATION_REPORT", "OK", "%s to %s" % (start, end))
            return self.reports.operation_report(unit_id, start, end, entries)

    def maintenance_report(self, user_id, unit_id, start, end):
        """FR-REC-01. Requested by the IT administrator."""
        with self.lock:
            self._check_report_request(user_id, "REQUEST_MAINTENANCE_REPORT", unit_id, start, end,
                                       "IT administrator")
            entries = self.events.get_entries(unit_id, start, end)
            before = [self.events.get_last_entry(unit_id, EventType.STATUS_CHANGE, start),
                      self.events.get_last_entry(unit_id, EventType.STATUS_REPORT, start)]
            self.audit.record(user_id, unit_id, "MAINTENANCE_REPORT", "OK", "%s to %s" % (start, end))
            return self.reports.maintenance_report(unit_id, start, end, entries, before)

    def skip_day(self):
        """Demo control: the calendar date moves on one day, so expiry alerts
        can be shown. The clock itself does not jump."""
        with self.lock:
            self._days_skipped += 1
            self.audit.record("DEMO", None, "SKIP_DAY", "OK", str(self.now().date()))
            self._check_date()

    # ---------- regular processing ----------
    def tick(self):
        with self.lock:
            self.connection.tick()
            self.controller.tick()
            self.alarms.tick()
            self._log_status_changes()
            self._check_date()

    def snapshot(self):
        with self.lock:
            alarms = [{
                "key": a.key, "unitId": a.unit_id, "alarmId": a.alarm_id,
                "malfunction": a.malfunction_type, "category": a.category, "severity": a.severity,
                "status": a.status, "raisedAt": round(a.raised_at, 1), "acknowledgedBy": a.acknowledged_by,
            } for a in self.alarms.all()]
            inventory = [{"unitId": s.unit_id, "slot": s.slot, "medication": s.medication,
                          "quantity": s.quantity, "expiryDate": str(s.expiry_date or "-")}
                         for s in self.inventory.get_slot_summaries()]
            inventory_alerts = [{"unitId": a.unit_id, "slot": a.slot, "kind": a.kind,
                                 "medication": a.medication, "quantity": a.remaining_quantity,
                                 "expiryDate": str(a.expiry_date or "-"),
                                 "raisedAt": a.raised_at.strftime("%Y-%m-%d %H:%M")}
                                for a in self.alert_unit.get_active_alerts()]
            return {
                "time": round(self.clock.now(), 1),
                "date": self.now().strftime("%Y-%m-%d %H:%M"),
                "units": status_view.unit_rows(self.registry, self.connection, self.controller),
                "alarms": alarms,
                "inventory": inventory,
                "inventoryAlerts": inventory_alerts,
                "notifications": self.notifier.recent(15),
                "events": [_event_row(e) for e in self.events.get_recent(15)],
                "audit": self.audit.entries(15),
            }


_EVENT_DETAIL_FIELDS = ("operating_status", "availability_status", "software_version", "slot", "medication",
                        "lot_number", "quantity", "expiry_date", "severity", "access_action")


def _event_row(e):
    detail = ", ".join("%s=%s" % (name, getattr(e, name)) for name in _EVENT_DETAIL_FIELDS
                       if getattr(e, name) is not None)
    return {"time": e.time.strftime("%Y-%m-%d %H:%M:%S"), "eventId": e.event_id, "unitId": e.unit_id,
            "type": e.event_type.value, "user": e.user or "-",
            "malfunction": e.malfunction_type or "none", "detail": detail}
