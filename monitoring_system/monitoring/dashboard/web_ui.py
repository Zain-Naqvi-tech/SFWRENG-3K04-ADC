"""M14 Dashboard (FR-COM-04 display, user actions for FR-ALM-03).

Hides: how information is presented to users and how they interact
(currently a web page served from this computer).
Anticipated change: a different user interface (desktop app, ward displays).
It only uses MonitoringSystem operations, never the modules inside it.

The page also contains an "ADC simulator" panel. That panel controls the
simulated cabinets (a test tool) and is clearly separated from the
Monitoring System part of the page.
"""
import json
import os
import secrets
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..monitor_controller.system import OperationRejected

_HTML_PATH = os.path.join(os.path.dirname(__file__), "ui", "dashboard.html")


def make_server(system, simulators, host="127.0.0.1", port=8000):
    sessions = {}   # token -> (user_id, role)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _json(self, code, body, cookie=None):
            data = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            if cookie is not None:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            self.wfile.write(data)

        def _user(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == "session" and value in sessions:
                    return sessions[value]
            return None

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(length) or b"{}")

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                with open(_HTML_PATH, "rb") as fh:
                    data = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")   # always send the current page, never a saved copy
                self.end_headers()
                self.wfile.write(data)
            elif self.path == "/api/state":
                user = self._user()
                with system.lock:
                    state = system.snapshot()
                    state["simulators"] = [s.status() for s in simulators.values()]
                state["user"] = {"id": user[0], "role": user[1]} if user else None
                self._json(200, state)
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            try:
                body = self._body()
            except ValueError:
                return self._json(400, {"error": "bad request"})
            user = self._user()
            try:
                if self.path == "/api/signin":
                    role = system.sign_in(body.get("user", ""), body.get("password", ""))
                    token = secrets.token_hex(16)
                    sessions[token] = (body["user"], role)
                    return self._json(200, {"ok": True}, "session=%s; HttpOnly; Path=/" % token)
                if self.path == "/api/signout":
                    return self._json(200, {"ok": True}, "session=; Path=/; Max-Age=0")
                if self.path == "/api/sim":
                    return self._json(200, self._sim(body))
                if self.path == "/api/skipday":
                    system.skip_day()
                    return self._json(200, {"ok": True})
                if user is None:
                    return self._json(403, {"error": "sign in first"})
                if self.path == "/api/report":
                    try:
                        start = datetime.fromisoformat(body["start"])
                        end = datetime.fromisoformat(body["end"])
                    except (KeyError, TypeError, ValueError):
                        return self._json(400, {"error": "start and end must be dates and times"})
                    make = system.operation_report if body.get("kind") == "operation" else system.maintenance_report
                    return self._json(200, {"text": make(user[0], body.get("unitId", ""), start, end).to_text()})
                if self.path == "/api/ack":
                    system.acknowledge_alarm(user[0], body["key"])
                elif self.path == "/api/release":
                    system.request_release(user[0], body["unitId"])
                else:
                    return self._json(404, {"error": "not found"})
                return self._json(200, {"ok": True})
            except OperationRejected as err:
                return self._json(409, {"error": str(err)})

        def _sim(self, body):
            sim = simulators[body["unitId"]]
            action = body["action"]
            with system.lock:
                if action == "malfunction":
                    return {"alarmId": sim.report_malfunction(body["malfunctionType"])}
                if action == "clear":
                    sim.clear_condition()
                elif action == "disconnect":
                    sim.set_connected(False)
                elif action == "reconnect":
                    sim.set_connected(True)
                elif action == "ignore":
                    sim.set_ignore_commands(True)
                elif action == "obey":
                    sim.set_ignore_commands(False)
                elif action == "malformed":
                    sim.send_malformed()
                elif action == "software":
                    error = sim.update_software(body.get("version", ""))
                    if error:
                        return {"error": error}
                elif action == "login":
                    return {"response": sim.login(body.get("user", ""), body.get("password", ""))}
                elif action == "logout":
                    sim.logout()
                elif action in ("restock", "dispense", "remove"):
                    try:
                        qty = int(body.get("quantity", 0))
                        if action == "restock":
                            error = sim.restock(body["slot"], body["medication"], body["lot"], qty,
                                                date.fromisoformat(body["expiry"]))
                        elif action == "dispense":
                            error = sim.dispense(body["slot"], qty)
                        else:
                            error = sim.remove(body["slot"], body["lot"], qty)
                    except (KeyError, TypeError, ValueError):
                        error = "fill in every field (expiry as a date)"
                    return {"error": error} if error else {"ok": True, "reply": sim.last_reply}
            return {"ok": True}

    return ThreadingHTTPServer((host, port), Handler)
