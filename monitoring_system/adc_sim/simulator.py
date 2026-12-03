"""Simulated ADC unit used to demonstrate and test the Monitoring System.

NOT part of the Monitoring System. It stands in for the ADC sub-team's software
and speaks the agreed JSON message format directly (it does not import the
Monitoring System's codec), so it behaves like an independent system.

Demo controls: report_malfunction, clear_condition, set_connected (communication loss),
set_ignore_commands (unit never confirms), update_software, login, logout, send_malformed,
and the inventory actions restock, dispense and remove.

Login session: like a real cabinet, the unit only lets someone restock, dispense
or remove after the Monitoring System approves their login, and only the actions
the login response permits. Each action is reported with the logged-in user's ID.
Dispensing also needs the cabinet to be in NORMAL mode (not frozen or shut down).

Stock: the cabinet keeps its own physical stock and reports every restock,
dispense and removal (NAT). A dispense takes from the lowest lot number first
(NAT), the same rule the Monitoring System applies to its records.

Malfunctions: the unit has at most one active malfunction at a time (NAT), and
every message it sends states it in "malfunctionType" (null when there is none).
"""
import json

HEARTBEAT_INTERVAL_S = 300  # must match the agreed interface (NAT-2): every 5 minutes
RESPONSE_DELAY_S = 2        # time the cabinet takes to carry out a command

# Malfunctions this cabinet can report. "unknown_fault" is not in the Monitoring
# System's table, to show how an unclassified malfunction is handled.
FAULT_TYPES = (
    "touchscreen_unresponsive", "clock_drift", "inventory_database_error",
    "firmware_crash", "access_check_failure",
    "printer_failure", "barcode_scanner_failure", "drawer_jam", "count_sensor_fault",
    "lock_failure", "tamper_detected", "refrigeration_failure",
    "running_on_battery", "battery_low", "power_surge", "overheating", "short_circuit",
    "unknown_fault",
)


class SimulatedADC:
    def __init__(self, unit_id, transport, clock):
        self.unit_id = unit_id
        self._transport = transport
        self._clock = clock
        self.connected = True
        self.ignore_commands = False
        self.mode = "NORMAL"
        self.malfunction = None          # the unit's current malfunction, or None
        self.software_version = "v2.3"
        self.stock = {}                  # slot -> {"medication", "expiry", "lots": {lot: quantity}}
        self._seq = 0
        self._alarm_no = 0
        self._last_heartbeat = None
        self._queue = []                 # (due_time, message dict) waiting to be handled
        self.last_alarm_id = None
        self.last_login_response = None
        self.last_reply = None
        self.session = None              # {"userId", "actions"} after an approved login, else None
        transport.attach_unit(unit_id, self._deliver)

    # ---------- sending ----------
    def _send(self, msg_type, **fields):
        if not self.connected:
            return                      # message lost (communication failure)
        self._seq += 1
        body = {"type": msg_type, "cabinetId": self.unit_id, "seq": self._seq,
                "timestamp": round(self._clock.now(), 1), "malfunctionType": self.malfunction}
        body.update(fields)
        self._transport.from_unit(self.unit_id, json.dumps(body))

    # ---------- receiving ----------
    def _deliver(self, raw):
        if not self.connected:
            return
        msg = json.loads(raw)
        kind = msg["type"]
        if kind == "UNIT_COMMAND":
            self._queue.append((self._clock.now() + RESPONSE_DELAY_S, msg))
        elif kind == "LOGIN_RESPONSE":
            self.last_login_response = msg
        elif kind in ("ACK", "NACK"):
            self.last_reply = msg

    def tick(self):
        now = self._clock.now()
        if self.connected and (self._last_heartbeat is None or now - self._last_heartbeat >= HEARTBEAT_INTERVAL_S):
            self._last_heartbeat = now
            self._send("HEARTBEAT", softwareVersion=self.software_version)
        due = [item for item in self._queue if item[0] <= now]
        self._queue = [item for item in self._queue if item[0] > now]
        for _, msg in due:
            if not self.ignore_commands:
                self.mode = {"FREEZE": "FROZEN", "SHUTDOWN": "SHUT DOWN", "RELEASE": "NORMAL"}[msg["command"]]
                self._send("COMMAND_CONFIRM", commandId=msg["commandId"])

    # ---------- demo controls ----------
    def report_malfunction(self, malfunction_type):
        """A malfunction starts and the unit reports it. It replaces any earlier one (one at a time).
        The Monitoring System raises the alarm; the unit only reports."""
        self._alarm_no += 1
        self.last_alarm_id = "A%d" % self._alarm_no
        self.malfunction = malfunction_type
        self._send("MALFUNCTION", alarmId=self.last_alarm_id)
        return self.last_alarm_id

    def clear_condition(self):
        """The malfunction is fixed. The unit reports it straight away in a
        heartbeat rather than waiting for the next scheduled one."""
        self.malfunction = None
        self._last_heartbeat = self._clock.now()
        self._send("HEARTBEAT", softwareVersion=self.software_version)

    def update_software(self, version):
        """New software is installed on the unit. It reports the new version
        straight away in a heartbeat rather than waiting for the next scheduled one."""
        version = str(version).strip()
        if not version:
            return "enter a software version"
        self.software_version = version
        self._last_heartbeat = self._clock.now()
        self._send("HEARTBEAT", softwareVersion=self.software_version)
        return None

    # ---------- inventory ----------
    def _not_allowed(self, *actions):
        """Error text if no one is logged in, or the login doesn't permit any of
        `actions`; None if it does."""
        if self.session is None:
            return "log in at the cabinet first"
        if not any(a in self.session["actions"] for a in actions):
            return "%s may not %s" % (self.session["userId"], actions[0].lower())
        return None

    def restock(self, slot, medication, lot_number, quantity, expiry_date):
        """Place a quantity of one lot in a slot. expiry_date is a datetime.date.
        Returns an error text if the logged-in user may not restock."""
        error = self._not_allowed("RESTOCK")
        if error:
            return error
        user = self.session["userId"]
        s = self.stock.setdefault(slot, {"medication": medication, "expiry": expiry_date, "lots": {}})
        if not s["lots"]:
            s["medication"], s["expiry"] = medication, expiry_date
        s["lots"][lot_number] = s["lots"].get(lot_number, 0) + quantity
        self._send("RESTOCK", userId=user, slot=slot, medication=medication, lotNumber=lot_number,
                   quantity=quantity, expiryDate=expiry_date.isoformat())
        return None

    def dispense(self, slot, quantity):
        """Dispense from a slot, lowest lot number first. Returns an error text if
        the logged-in user may not dispense, the cabinet is frozen or shut down, or
        the slot doesn't physically hold that much (it can't be dispensed)."""
        error = self._not_allowed("DISPENSE", "DISPENSE_CONTROLLED")
        if error:
            return error
        if self.mode != "NORMAL":
            return "the cabinet is %s: no dispensing" % self.mode
        user = self.session["userId"]
        s = self.stock.get(slot)
        if s is None or sum(s["lots"].values()) < quantity:
            return "slot %s doesn't hold %d units" % (slot, quantity)
        remaining = quantity
        for lot in sorted(s["lots"]):
            taken = min(remaining, s["lots"][lot])
            s["lots"][lot] -= taken
            remaining -= taken
            if s["lots"][lot] == 0:
                del s["lots"][lot]
            if remaining == 0:
                break
        self._send("DISPENSE", userId=user, slot=slot, medication=s["medication"], quantity=quantity)
        return None

    def remove(self, slot, lot_number, quantity):
        """Take a quantity of one lot out without dispensing it (expired or recalled).
        Returns an error text if the logged-in user may not remove."""
        error = self._not_allowed("REMOVE")
        if error:
            return error
        user = self.session["userId"]
        s = self.stock.get(slot)
        if s is None or s["lots"].get(lot_number, 0) < quantity:
            return "slot %s doesn't hold %d of lot %s" % (slot, quantity, lot_number)
        s["lots"][lot_number] -= quantity
        if s["lots"][lot_number] == 0:
            del s["lots"][lot_number]
        self._send("REMOVAL", userId=user, slot=slot, medication=s["medication"], lotNumber=lot_number,
                   quantity=quantity)
        return None

    def set_connected(self, connected):
        self.connected = connected
        if connected:
            self._last_heartbeat = None   # reconnect: send a heartbeat straight away
            self.tick()
        else:
            self._queue = []

    def set_ignore_commands(self, ignore):
        self.ignore_commands = ignore

    def login(self, user_id, credentials):
        """Ask the Monitoring System to approve a login. Any earlier session ends
        first. If approved, the user stays logged in with the permitted actions."""
        self.session = None
        self.last_login_response = None
        self._send("LOGIN_REQUEST", requestId="R%d" % (self._seq + 1), userId=user_id, credentials=credentials)
        r = self.last_login_response
        if r is not None and r["decision"] == "APPROVE":
            self.session = {"userId": user_id, "actions": list(r["permittedActions"])}
        return r

    def logout(self):
        """End the cabinet session. (Local to the cabinet: no message is sent.)"""
        self.session = None

    def send_malformed(self):
        if self.connected:
            self._transport.from_unit(self.unit_id, '{"type": "MALFUNCTION", "cabinetId": "%s"' % self.unit_id)

    def status(self):
        return {"unitId": self.unit_id, "connected": self.connected, "ignoreCommands": self.ignore_commands,
                "mode": self.mode, "malfunction": self.malfunction, "softwareVersion": self.software_version, "faultTypes": list(FAULT_TYPES),
                "stock": [{"slot": slot, "medication": s["medication"], "expiry": s["expiry"].isoformat(),
                           "lots": dict(sorted(s["lots"].items()))} for slot, s in sorted(self.stock.items())],
                "lastAlarmId": self.last_alarm_id, "lastLogin": self.last_login_response, "session": self.session,
                "lastReply": self.last_reply}
