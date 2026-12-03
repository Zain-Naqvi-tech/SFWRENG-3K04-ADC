"""
MONITORING LINK (helper file, NOT an ADC module)

Deliverable 3 integration. In Deliverable 2, Transmission talked to a stand-in for the Monitoring System
(MonitoringSystem in simulation.py). This file gives Transmission the REAL Part B Monitoring System instead,
behind the same interface: isOnline, send, getNextCommand, getNextOrder, toggleLink, sendOrder.
So Transmission is the only ADC module that changed for the new message format, and none changed for this.

What this file does:
  1. Starts the Part B Monitoring System in the background, with its own dashboard. The dashboard opens in
     its own window on the right half of the screen, and the cabinet window takes the left half (display.py),
     so both are on one screen.
  2. Registers our cabinet with it, so it accepts our messages. Ours is the only cabinet: their simulated
     cabinets are not started, because the real ADC now takes their place. (adc_sim stays in their folder,
     only because their unit tests use it as the stand-in cabinet.)
  3. Carries messages both ways, but only while the network is up. When it is down, nothing gets through.

Both systems read the same clock, the way two computers on one hospital network would. So "Skip 5 minutes"
on the cabinet moves the Monitoring System's time too, and it notices the missing heartbeats.

Authorized orders are not part of the Part B interface, so they still come from here, exactly as before.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser

import config

# The Part B code is in the monitoring_system folder, next to this adc folder.
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "monitoring_system"))

from monitoring.common.clock import Clock as MonitoringClock               # noqa: E402 (Part B code)
from monitoring.comms_link.transport import InMemoryTransport               # noqa: E402
from monitoring.dashboard.web_ui import make_server                         # noqa: E402
from monitoring.monitor_controller.system import MonitoringSystem           # noqa: E402
from run_demo import ACCOUNTS                                               # noqa: E402 (their staff accounts)

CABINET_LOCATION = "Ward 2A"
PORT = 8000

# Chrome or Edge can open a page as an app window (no tabs or address bar) at a given place and size.
# The first one found is used. If none is found, the dashboard opens in a normal browser tab instead.
APP_BROWSERS = [
    os.path.join(os.environ.get("PROGRAMFILES", ""), "Google", "Chrome", "Application", "chrome.exe"),
    os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
    os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
    os.path.join(os.environ.get("PROGRAMFILES", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
]


class SharedClock(MonitoringClock):
    """The Monitoring System's clock, reading the cabinet's time: seconds since the program started."""

    def __init__(self, adcClock):
        self.__adcClock = adcClock

    def now(self):
        return self.__adcClock.sinceStart()


class MonitoringLink:
    """STATE INVARIANT: while the network is down, no message gets through in either direction."""

    __SHARED_KEY = "adc-monitoring-key"     # orders only, as in Deliverable 2

    def __init__(self, adcClock):
        self.__online = True
        self.__commands = []        # UNIT_COMMAND messages from the Monitoring System, not read yet
        self.__lastReply = None     # the ACK or NACK for the message being sent
        self.__ordersToSend = []
        # The pharmacy's authorized orders, the same as in simulation.py.
        self.sendOrder("O1", "P-1001", "LORA", 2, "2099-12-31")
        self.sendOrder("O2", "P-1001", "ACET", 1000, "2099-12-31")
        self.sendOrder("O3", "P-1002", "AMOX", 500, "2099-12-31")
        self.sendOrder("O4", "P-1002", "MORP", 10, "2099-12-31")
        self.sendOrder("O5", "P-1003", "ACET", 1000, "2020-01-01")      # this order has expired
        self.__startMonitoringSystem(adcClock)

    # ----- Called by Transmission, across the system boundary. -----

    def isOnline(self):
        return self.__online

    def send(self, message):
        # One message to the Monitoring System. Returns its reply (ACK or NACK), or None if the network is down.
        if self.__online == False:
            return None
        with self.__system.lock:
            self.__lastReply = None
            self.__transport.from_unit(config.CABINET_ID, json.dumps(message))
            return self.__lastReply

    def getNextCommand(self):
        with self.__system.lock:
            if self.__online == False or len(self.__commands) == 0:
                return None
            return self.__commands.pop(0)

    def getNextOrder(self):
        if self.__online == False or len(self.__ordersToSend) == 0:
            return None
        return self.__ordersToSend.pop(0)

    # ----- Demo controls. Only main.py calls these. -----

    def toggleLink(self):
        self.__online = not self.__online

    def sendOrder(self, orderID, patientID, drugID, dose, expiry):
        order = {"orderID": orderID, "patientID": patientID, "drugID": drugID, "dose": dose, "expiry": expiry}
        self.__ordersToSend.append({"key": self.__SHARED_KEY, "content": order})

    def runUntilStopped(self):
        # After the cabinet closes, keep the Monitoring System running so its dashboard can still be shown.
        print("The cabinet window is closed. The Monitoring System is still running at http://localhost:" + str(PORT))
        print("Press Ctrl+C here to stop it.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("Stopped.")

    # ================ PRIVATE ================

    def __receive(self, raw):
        # The Monitoring System calls this to send us a message. It only gets through while the network is up.
        if self.__online == False:
            return
        message = json.loads(raw)
        if message["type"] == "UNIT_COMMAND":
            self.__commands.append(message)
        elif message["type"] == "ACK" or message["type"] == "NACK":
            self.__lastReply = message

    def __startMonitoringSystem(self, adcClock):
        # Their run_demo.py start-up, on the shared clock, with our cabinet instead of their simulated ones.
        clock = SharedClock(adcClock)
        self.__transport = InMemoryTransport()
        self.__system = MonitoringSystem(clock, self.__transport, audit_path="audit_log.jsonl")
        for user, password, role, active in ACCOUNTS:
            self.__system.access.add_account(user, password, role, active)
        self.__system.register_unit(config.CABINET_ID, CABINET_LOCATION)
        self.__transport.attach_unit(config.CABINET_ID, self.__receive)

        def keepTicking():
            # Their timers: heartbeat timeouts, command confirmations, alarm escalation.
            while True:
                with self.__system.lock:
                    self.__system.tick()
                time.sleep(0.1)

        server = make_server(self.__system, {}, port=PORT)       # {}: no simulated cabinets
        threading.Thread(target=keepTicking, daemon=True).start()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print("Monitoring System dashboard: http://localhost:" + str(PORT) + "  (sign in as itadmin / admin123)")
        self.__openDashboard("http://localhost:" + str(PORT))

    def __openDashboard(self, url):
        screen = rightHalfOfScreen()
        for browser in APP_BROWSERS:
            if screen != None and os.path.exists(browser):
                left, top, width, height = screen
                profile = os.path.join(tempfile.gettempdir(), "adc-monitoring-dashboard")   # its own window, every time
                subprocess.Popen([browser, "--app=" + url,
                                  "--window-position=" + str(left) + "," + str(top),
                                  "--window-size=" + str(width) + "," + str(height),
                                  "--user-data-dir=" + profile, "--no-first-run", "--no-default-browser-check"])
                return
        webbrowser.open(url)


def rightHalfOfScreen():
    # (left, top, width, height) of the right half of the screen, above the taskbar. None if not on Windows.
    if sys.platform != "win32":
        return None
    import ctypes
    import ctypes.wintypes
    area = ctypes.wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0)     # 0x0030: the work area
    middle = (area.left + area.right) // 2
    return (middle, area.top, area.right - middle, area.bottom - area.top)
