"""M12 Service State Controller (FR-ALM-02, FR-ALM-03, US-ALM-01, US-ALM-02, State Machine 1).

Hides: the rule for which command each alarm severity causes, and the
command / confirmation protocol (command ids, timeouts, what happens when no
confirmation arrives).
Anticipated change: the severity -> action policy changes (for example
HIGH also shuts down), or a new unit command is added.

Interface
  start_tracking(unit_id)                 new unit starts IN SERVICE
  handle_alarm(unit_id, severity)         FR-ALM-02 decision table
  on_confirm(unit_id, command_id)         a COMMAND_CONFIRM arrived
  request_release(unit_id, user_id)       FR-ALM-03 return to service; raises ReleaseRejected
  tick()                                     applies the confirmation timeout, and resends an
                                             unconfirmed FREEZE / SHUTDOWN every 10 s until it is confirmed
  state(unit_id) -> service state
  pending_command(unit_id) -> "FREEZE" | "SHUTDOWN" | "RELEASE" | None

Invariants enforced here
  INV-ALM-02a  a command is only sent to the unit that raised the alarm
  INV-ALM-02b  FROZEN / SHUT DOWN only after a confirmation
  INV-ALM-02d  a CRITICAL alarm never leaves a unit less restricted than before
  INV-ALM-03a  IN SERVICE again only after a RELEASE confirmation
  INV-ALM-03b  RELEASE never sent while a HIGH or CRITICAL alarm for the unit is unresolved
               (an unresolved LOW alarm does not block it: LOW never restricts a unit)
"""
from dataclasses import dataclass

from ..common import config

IN_SERVICE = "IN SERVICE"
FREEZE_PENDING = "FREEZE PENDING"
FROZEN = "FROZEN"
SHUTDOWN_PENDING = "SHUTDOWN PENDING"
SHUT_DOWN = "SHUT DOWN"
UNCONFIRMED = "UNCONFIRMED"


class ReleaseRejected(Exception):
    """A return-to-service request failed a pre-condition. The message is the reason."""


@dataclass
class _Pending:
    command_id: str
    command: str
    sent_at: float


class ServiceStateController:
    def __init__(self, link, alarms, connection, access, notifier, audit, clock):
        self._link = link
        self._alarms = alarms
        self._connection = connection
        self._access = access
        self._notifier = notifier
        self._audit = audit
        self._clock = clock
        self._state = {}
        self._pending = {}
        self._unconfirmed = {}   # unit_id -> _Pending that timed out (a late confirmation is still accepted)
        self._last_resent = {}   # unit_id -> when its unconfirmed command was last sent
        self._next_id = 1

    def start_tracking(self, unit_id):
        self._state[unit_id] = IN_SERVICE

    def state(self, unit_id):
        return self._state[unit_id]

    def pending_command(self, unit_id):
        p = self._pending.get(unit_id)
        return p.command if p else None

    # ---------- FR-ALM-02 ----------
    def handle_alarm(self, unit_id, severity):
        """Decision table (rows = current state, columns = severity)."""
        state = self._state[unit_id]
        if self.pending_command(unit_id) == "RELEASE":
            state = IN_SERVICE   # the unit may already be running normally, so treat it as in service
        if severity == "LOW":
            return
        if state == IN_SERVICE:
            self._send(unit_id, "FREEZE" if severity == "HIGH" else "SHUTDOWN")
        elif state in (FREEZE_PENDING, FROZEN, UNCONFIRMED) and severity == "CRITICAL":
            self._send(unit_id, "SHUTDOWN")                           # INV-ALM-02d
        # SHUTDOWN PENDING / SHUT DOWN, or HIGH when already restricted: no change

    def _send(self, unit_id, command):
        command_id = "CMD-%d" % self._next_id
        self._next_id += 1
        self._pending[unit_id] = _Pending(command_id, command, self._clock.now())
        self._unconfirmed.pop(unit_id, None)
        if command == "FREEZE":
            self._state[unit_id] = FREEZE_PENDING
        elif command == "SHUTDOWN":
            self._state[unit_id] = SHUTDOWN_PENDING
        self._audit.record("SYSTEM", unit_id, "SEND_COMMAND", "SENT", "%s %s" % (command, command_id))
        # INV-ALM-02a: the target is always the unit_id the alarm (or release request) named.
        self._link.send_unit_command(unit_id, command_id, command)

    def on_confirm(self, unit_id, command_id):
        pending = self._pending.get(unit_id)
        late = self._unconfirmed.get(unit_id)
        if pending is not None and pending.command_id == command_id:
            del self._pending[unit_id]
            self._apply(unit_id, pending.command)
        elif self._state[unit_id] == UNCONFIRMED and late is not None and late.command_id == command_id:
            del self._unconfirmed[unit_id]
            self._apply(unit_id, late.command)
        else:
            self._audit.record("SYSTEM", unit_id, "COMMAND_CONFIRM", "IGNORED",
                               "no pending command with id %s" % command_id)

    def _apply(self, unit_id, command):
        new_state = {"FREEZE": FROZEN, "SHUTDOWN": SHUT_DOWN, "RELEASE": IN_SERVICE}[command]
        self._state[unit_id] = new_state                           # INV-ALM-02b, INV-ALM-03a
        self._audit.record("SYSTEM", unit_id, "COMMAND_CONFIRMED", new_state, command)
        if new_state in (FROZEN, SHUT_DOWN):                          # FR-ALM-03 notification
            for role in ("IT_ADMINISTRATOR", "HOSPITAL_MANAGER"):
                self._notifier.notify(role, unit_id, "Unit is now %s" % new_state, "WARNING")
        else:
            for role in ("IT_ADMINISTRATOR", "HOSPITAL_MANAGER"):
                self._notifier.notify(role, unit_id, "Unit returned to service", "INFO")

    def tick(self):
        now = self._clock.now()
        for unit_id, pending in list(self._pending.items()):
            if now - pending.sent_at < config.COMMAND_CONFIRM_TIMEOUT_S:
                continue
            del self._pending[unit_id]
            if pending.command == "RELEASE":
                # FR-ALM-03: no confirmation, so the unit stays in its safe state.
                self._audit.record("SYSTEM", unit_id, "RELEASE", "FAILED", "no confirmation")
                self._notifier.notify("IT_ADMINISTRATOR", unit_id,
                                      "Release not confirmed. Unit stays %s" % self._state[unit_id], "WARNING")
            else:
                self._state[unit_id] = UNCONFIRMED
                self._unconfirmed[unit_id] = pending
                self._last_resent[unit_id] = pending.sent_at
                self._audit.record("SYSTEM", unit_id, "COMMAND_TIMEOUT", UNCONFIRMED, pending.command)
                self._notifier.notify("IT_ADMINISTRATOR", unit_id,
                                      "%s not confirmed. Unit may still be dispensing" % pending.command,
                                      "CRITICAL")
        self._resend_unconfirmed(now)

    def _resend_unconfirmed(self, now):
        """An UNCONFIRMED unit may never have received its command, or ignored it.
        Send the same command (same command ID) again every 10 s while the unit is
        ONLINE, until the unit confirms it. The confirmation is then accepted as a
        late one, so the unit becomes FROZEN or SHUT DOWN and can be returned to
        service as usual."""
        for unit_id, late in list(self._unconfirmed.items()):
            if self._state[unit_id] != UNCONFIRMED or self._connection.state(unit_id) != "ONLINE":
                continue
            if now - self._last_resent[unit_id] < config.COMMAND_CONFIRM_TIMEOUT_S:
                continue
            if self._last_resent[unit_id] == late.sent_at:      # first resend: note it once, not every 10 s
                self._audit.record("SYSTEM", unit_id, "RESEND_COMMAND", "SENT",
                                   "%s %s, every %d s until confirmed"
                                   % (late.command, late.command_id, config.COMMAND_CONFIRM_TIMEOUT_S))
            self._last_resent[unit_id] = now
            self._link.send_unit_command(unit_id, late.command_id, late.command)

    # ---------- FR-ALM-03 ----------
    def request_release(self, unit_id, user_id):
        reason = None
        if not self._access.has_permission(user_id, "RETURN_TO_SERVICE"):
            reason = "only an IT administrator can return a unit to service"
        elif self._state[unit_id] not in (FROZEN, SHUT_DOWN):
            reason = "unit is %s, not FROZEN or SHUT DOWN" % self._state[unit_id]
        elif unit_id in self._pending:
            reason = "a %s command is already in progress" % self._pending[unit_id].command
        elif self._alarms.has_unresolved_high_or_critical(unit_id):
            reason = "every HIGH or CRITICAL alarm for this unit must be RESOLVED first"     # INV-ALM-03b
        elif self._connection.state(unit_id) != "ONLINE":
            reason = "unit is not ONLINE"
        if reason:
            self._audit.record(user_id, unit_id, "RETURN_TO_SERVICE", "REJECTED", reason)
            raise ReleaseRejected(reason)
        self._audit.record(user_id, unit_id, "RETURN_TO_SERVICE", "REQUESTED", "")
        self._send(unit_id, "RELEASE")
