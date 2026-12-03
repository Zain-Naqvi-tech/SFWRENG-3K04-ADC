"""M11 Alarm Manager (FR-ALM-01, State Machine 2).

Hides: how alarms are stored, how each malfunction is classified and rated
(category and severity), and the rules of the alarm lifecycle
(ACTIVE -> ESCALATED -> ACKNOWLEDGED -> RESOLVED).
Anticipated change: new malfunction types, a different rating for one, a
different escalation policy, or alarms kept in a database.

Interface
  receive(unit_id, alarm_id, malfunction_type) -> Alarm or None   None if duplicate
  observe(unit_id, malfunction_type)        the unit's current malfunction, from any message it sends
  acknowledge(alarm_key, user_id)              raises ValueError if not ACTIVE/ESCALATED
  tick()                                       escalation timer
  classify(malfunction_type) -> (category, severity)
  all_resolved(unit_id) -> bool
  has_unresolved_high_or_critical(unit_id) -> bool
  all() -> list of Alarm

How an alarm resolves
  Every message a unit sends states its current malfunction, or none (NAT).
  An alarm is RESOLVED once it is ACKNOWLEDGED and the unit's latest message no
  longer reports its malfunction. The order does not matter: if the fault was
  fixed before the acknowledgement, the alarm resolves at the acknowledgement.
  Silence never resolves an alarm: only a message that arrived does.
"""
from dataclasses import dataclass

from ..common import config

ACTIVE, ESCALATED, ACKNOWLEDGED, RESOLVED = "ACTIVE", "ESCALATED", "ACKNOWLEDGED", "RESOLVED"

SOFTWARE, HARDWARE, ELECTRICAL = "SOFTWARE", "HARDWARE", "ELECTRICAL"
UNCLASSIFIED = "UNCLASSIFIED"

# Malfunction type -> (category, severity). The severity decides the response
# (FR-ALM-02): LOW no command, HIGH freeze, CRITICAL shut down.
#
#   CRITICAL  medication could be taken without being controlled or recorded,
#             the medication itself may be unsafe, or there is a physical hazard
#   HIGH      the unit cannot dispense or count reliably, but stopping it makes
#             it safe, and the fault can be fixed
#   LOW       dispensing is unaffected; only convenience or record quality suffers
MALFUNCTIONS = {
    # Software
    "touchscreen_unresponsive": (SOFTWARE, "LOW"),
    "clock_drift":              (SOFTWARE, "LOW"),
    "inventory_database_error": (SOFTWARE, "HIGH"),
    "firmware_crash":           (SOFTWARE, "HIGH"),
    "access_check_failure":     (SOFTWARE, "CRITICAL"),
    # Hardware
    "printer_failure":          (HARDWARE, "LOW"),
    "barcode_scanner_failure":  (HARDWARE, "HIGH"),
    "drawer_jam":               (HARDWARE, "HIGH"),
    "count_sensor_fault":       (HARDWARE, "HIGH"),
    "lock_failure":             (HARDWARE, "CRITICAL"),
    "tamper_detected":          (HARDWARE, "CRITICAL"),
    "refrigeration_failure":    (HARDWARE, "CRITICAL"),
    # Electrical
    "running_on_battery":       (ELECTRICAL, "LOW"),
    "battery_low":              (ELECTRICAL, "HIGH"),
    "power_surge":              (ELECTRICAL, "HIGH"),
    "overheating":              (ELECTRICAL, "CRITICAL"),
    "short_circuit":            (ELECTRICAL, "CRITICAL"),
}

# A malfunction the table doesn't know is still a real fault, so it is never
# rejected. It is treated as HIGH: the unit stops dispensing until someone looks.
UNCLASSIFIED_SEVERITY = "HIGH"


@dataclass
class Alarm:
    key: str
    unit_id: str
    alarm_id: str
    malfunction_type: str
    category: str
    severity: str
    status: str
    raised_at: float
    last_escalated_at: float
    acknowledged_by: str = ""
    acknowledged_at: float = None
    resolved_at: float = None


class AlarmManager:
    def __init__(self, notifier, audit, clock):
        self._notifier = notifier
        self._audit = audit
        self._clock = clock
        self._alarms = {}
        self._current = {}   # unit_id -> malfunction in the unit's latest message (None = no fault)

    @staticmethod
    def make_key(unit_id, alarm_id):
        return "%s/%s" % (unit_id, alarm_id)

    @staticmethod
    def classify(malfunction_type):
        return MALFUNCTIONS.get(malfunction_type, (UNCLASSIFIED, UNCLASSIFIED_SEVERITY))

    def receive(self, unit_id, alarm_id, malfunction_type):
        key = self.make_key(unit_id, alarm_id)
        if key in self._alarms:
            return None  # duplicate: ACK, no second alarm
        category, severity = self.classify(malfunction_type)
        if severity not in config.SEVERITIES:
            raise ValueError("malfunction table gives an invalid severity %s" % severity)
        now = self._clock.now()
        alarm = Alarm(key, unit_id, str(alarm_id), malfunction_type, category, severity,
                      ACTIVE, now, now)
        self._alarms[key] = alarm
        detail = "%s %s %s (%s)" % (severity, category, malfunction_type, alarm_id)
        if category == UNCLASSIFIED:
            detail += ", unknown malfunction treated as %s" % severity
        self._audit.record("SYSTEM", unit_id, "ALARM_RECEIVED", ACTIVE, detail)
        self._notifier.notify("IT_ADMINISTRATOR", unit_id,
                              "%s alarm %s: %s (%s)" % (severity, alarm_id, malfunction_type, category),
                              "CRITICAL" if severity == "CRITICAL" else "WARNING")
        return alarm

    def observe(self, unit_id, malfunction_type):
        """Record the malfunction a unit's latest message reports (None = no fault),
        and resolve any acknowledged alarm whose fault is now gone."""
        self._current[unit_id] = malfunction_type
        self._resolve_cleared(unit_id)

    def acknowledge(self, key, user_id):
        alarm = self._alarms.get(key)
        if alarm is None:
            raise ValueError("unknown alarm")
        if alarm.status not in (ACTIVE, ESCALATED):
            raise ValueError("alarm is already %s" % alarm.status)
        alarm.status = ACKNOWLEDGED
        alarm.acknowledged_by = user_id
        alarm.acknowledged_at = self._clock.now()
        self._audit.record(user_id, alarm.unit_id, "ACKNOWLEDGE_ALARM", ACKNOWLEDGED, alarm.alarm_id)
        self._resolve_cleared(alarm.unit_id)   # the fault may already have been fixed

    def _resolve_cleared(self, unit_id):
        if unit_id not in self._current:
            return   # nothing heard from the unit yet, so its faults are unknown
        current = self._current[unit_id]
        for alarm in self._alarms.values():
            if (alarm.unit_id == unit_id and alarm.status == ACKNOWLEDGED
                    and alarm.malfunction_type != current):
                alarm.status = RESOLVED
                alarm.resolved_at = self._clock.now()
                self._audit.record("SYSTEM", unit_id, "ALARM_RESOLVED", RESOLVED, alarm.alarm_id)
                self._notifier.notify("IT_ADMINISTRATOR", unit_id,
                                      "Alarm %s resolved" % alarm.alarm_id, "INFO")

    def tick(self):
        now = self._clock.now()
        for alarm in self._alarms.values():
            if alarm.status in (ACTIVE, ESCALATED) and now - alarm.last_escalated_at >= config.ESCALATION_TIME_S:
                alarm.status = ESCALATED
                alarm.last_escalated_at = now
                self._audit.record("SYSTEM", alarm.unit_id, "ALARM_ESCALATED", ESCALATED, alarm.alarm_id)
                self._notifier.notify("HOSPITAL_MANAGER", alarm.unit_id,
                                      "Alarm %s not acknowledged, escalated" % alarm.alarm_id, "WARNING")

    def all_resolved(self, unit_id):
        return all(a.status == RESOLVED for a in self._alarms.values() if a.unit_id == unit_id)

    def has_unresolved_high_or_critical(self, unit_id):
        return any(a.unit_id == unit_id and a.status != RESOLVED and a.severity in ("HIGH", "CRITICAL")
                   for a in self._alarms.values())

    def all(self):
        return sorted(self._alarms.values(), key=lambda a: a.raised_at)
