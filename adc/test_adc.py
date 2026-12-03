"""
ADC unit tests for SFWRENG 3K04 Deliverable 3, Section 3 (ADC testing plan).

Run from the folder that holds the ADC code:
    pip install pytest
    python -m pytest test_adc.py -v

simulation.py stands in for everything outside our software:
  Hardware          stub for the physical locks and sensors (lets us jam a lock, open a drawer)
  MonitoringSystem  stub for the Monitoring System (Part B), so no integration is needed
  FixedClock        driver for time, defined below (lets us skip ahead and hit boundaries exactly)
Each test gets a fresh cabinet in its own temporary folder, so tests never affect each other.
"""
import os
import sys
import time

import pytest

# The ADC code sits next to this file, or one folder up in src/ in the workspace layout.
HERE = os.path.dirname(os.path.abspath(__file__))
for candidate in (HERE, os.path.join(HERE, "..", "src")):
    if os.path.exists(os.path.join(candidate, "dispensing.py")):
        sys.path.insert(0, os.path.abspath(candidate))
        break

from simulation import Hardware, MonitoringSystem
from storage import Storage
from actuator import Actuator
from sensor import Sensor
from drawer import Drawer
from transmission import Transmission
from event_logger import EventLogger
from authenticator import Authenticator
from operational_mode import OperationalMode
from fault_monitor import FaultMonitor
from inventory_manager import InventoryManager
from dispensing import Dispensing

NUMBER_OF_DRAWERS = 4


class FixedClock:
    """Driver for time, with the same interface as Clock in simulation.py. The real Clock adds the
    real microseconds that pass while a test runs, so "exactly 30 s" would really be 30.0001 s.
    This one only moves when a test calls skip(), so boundary tests are exact."""

    def __init__(self):
        self.__start = 1_800_000_000        # a fixed moment (January 2027)
        self.__seconds = self.__start

    def now(self):
        return self.__seconds

    def sinceStart(self):
        return self.__seconds - self.__start

    def today(self):
        return time.strftime("%Y-%m-%d", time.localtime(self.__seconds))

    def toText(self, seconds):
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(seconds))

    def skip(self, seconds):
        self.__seconds = self.__seconds + seconds


@pytest.fixture
def adc(tmp_path, monkeypatch):
    """Builds the cabinet bottom-up, in the same USES order as startSystem() in main.py."""
    monkeypatch.chdir(tmp_path)         # the data_*.json files go in a throwaway folder
    clock = FixedClock()
    storage = Storage()
    storage.reset()
    hardware = Hardware(NUMBER_OF_DRAWERS)
    monitoring = MonitoringSystem()
    actuator = Actuator(hardware)
    sensor = Sensor(hardware)
    drawer = Drawer(actuator, sensor, NUMBER_OF_DRAWERS)
    transmission = Transmission(monitoring, clock, storage)
    logger = EventLogger(transmission, clock, storage)
    auth = Authenticator(logger, clock)
    mode = OperationalMode(auth, logger)
    faults = FaultMonitor(auth, drawer, sensor, mode, logger, transmission, storage, clock)
    inventory = InventoryManager(auth, mode, drawer, faults, logger, storage, clock)
    dispensing = Dispensing(auth, inventory, drawer, mode, faults, logger, transmission, storage, clock)
    mode.completeStartup(faults.checkHardwareStatus())
    assert mode.getCurrentMode() == "NORMAL"
    return {"clock": clock, "hardware": hardware, "monitoring": monitoring, "drawer": drawer,
            "transmission": transmission, "logger": logger, "auth": auth, "mode": mode,
            "faults": faults, "inventory": inventory, "dispensing": dispensing}


def login(adc, badge, pin):
    return adc["auth"].authenticate({"badge": badge, "pin": pin})


def quantity(adc, session, drugID):
    total = 0
    for row in adc["inventory"].getInventory(session):
        if row["drugID"] == drugID:
            total = total + row["quantity"]
    return total


def event_types(adc):
    return [event["type"] for event in adc["logger"].getEventHistory(0, adc["clock"].now() + 1)]


# =====================================================================
# Authenticator.authenticate(): MC/DC on  failedAttempts < 4 and checkCredentials()
# =====================================================================

def test_T_AUT_01_baseline_valid_login(adc):
    """A = True (0 failed attempts), B = True (correct PIN) -> authenticated."""
    result = login(adc, "N001", "1111")
    assert result["verdict"] == "authenticated"
    assert result["sessionId"] is not None
    assert "LOGIN_SUCCESS" in event_types(adc)


def test_T_AUT_02_locked_account_with_correct_pin(adc):
    """A = False (4 failed attempts), B = True (correct PIN) -> locked, and the 5th attempt is flagged."""
    for _ in range(4):
        login(adc, "N001", "0000")
    result = login(adc, "N001", "1111")
    assert result["verdict"] == "locked"
    assert result["sessionId"] is None
    assert "SECURITY_BREACH_FLAG" in event_types(adc)


def test_T_AUT_03_wrong_pin(adc):
    """A = True (0 failed attempts), B = False (wrong PIN) -> rejected, not locked."""
    result = login(adc, "N001", "0000")
    assert result["verdict"] == "rejected"
    assert result["sessionId"] is None
    assert "LOGIN_FAILED" in event_types(adc)


# =====================================================================
# Dispensing.completeDispense(): MC/DC on  locked != "locked" or taken != 1
# =====================================================================

def test_T_DSP_01_baseline_normal_dispense(adc):
    """A = False (drawer locks), B = False (exactly 1 taken) -> completed."""
    session = login(adc, "N001", "1111")["sessionId"]
    request = adc["dispensing"].requestDispense(session, "P-1001", "LORA", 2)
    assert request["verdict"] == "allowed" and request["drawer"] == "D1"
    adc["hardware"].openDrawer("D1")
    adc["hardware"].changeItems("D1", -1)
    adc["hardware"].closeDrawer("D1")
    assert adc["dispensing"].completeDispense(request["requestID"]) == "completed"
    assert adc["drawer"].getDrawerStatus("D1") == "locked"
    assert quantity(adc, session, "LORA") == 19
    assert "DISPENSE_COMPLETED" in event_types(adc)


def test_T_DSP_02_lock_fails_after_dispense(adc):
    """A = True (lock jams), B = False (exactly 1 taken) -> failed, LOCK_FAILURE, safe state."""
    session = login(adc, "N001", "1111")["sessionId"]
    request = adc["dispensing"].requestDispense(session, "P-1001", "LORA", 2)
    adc["hardware"].openDrawer("D1")
    adc["hardware"].changeItems("D1", -1)
    adc["hardware"].closeDrawer("D1")
    adc["hardware"].jamLock("D1")
    assert adc["dispensing"].completeDispense(request["requestID"]) == "failed"
    fault_types = [fault["faultType"] for fault in adc["faults"].getActiveFaults()]
    assert "LOCK_FAILURE" in fault_types
    assert adc["mode"].getCurrentMode() == "SAFE"
    assert "DISPENSE_COMPLETED" not in event_types(adc)


def test_T_DSP_03_nothing_taken(adc):
    """A = False (drawer locks), B = True (0 taken) -> failed, order back to ACTIVE, stock unchanged."""
    session = login(adc, "N001", "1111")["sessionId"]
    request = adc["dispensing"].requestDispense(session, "P-1001", "LORA", 2)
    adc["hardware"].openDrawer("D1")
    adc["hardware"].closeDrawer("D1")
    assert adc["dispensing"].completeDispense(request["requestID"]) == "failed"
    assert adc["drawer"].getDrawerStatus("D1") == "locked"
    assert quantity(adc, session, "LORA") == 20
    assert "DISPENSE_COMPLETED" not in event_types(adc)
    # The order is still usable, so the patient can still get their dose.
    retry = adc["dispensing"].requestDispense(session, "P-1001", "LORA", 2)
    assert retry["verdict"] == "allowed"


# =====================================================================
# Other safety and boundary cases
# =====================================================================

def test_T_DSP_04_expired_order_refused(adc):
    """Order O5 (P-1003, ACET, 1000 mg) expired on 2020-01-01 -> rejected, every drawer stays locked."""
    session = login(adc, "N001", "1111")["sessionId"]
    result = adc["dispensing"].requestDispense(session, "P-1003", "ACET", 1000)
    assert result["verdict"] == "rejected"
    assert "expired" in result["reason"]
    for drawerID in adc["drawer"].listDrawers():
        assert adc["drawer"].getDrawerStatus(drawerID) == "locked"


def test_T_DSP_05_same_order_twice(adc):
    """A completed order is requested again -> rejected as already dispensed, D1 stays locked."""
    session = login(adc, "N001", "1111")["sessionId"]
    request = adc["dispensing"].requestDispense(session, "P-1001", "LORA", 2)
    adc["hardware"].openDrawer("D1")
    adc["hardware"].changeItems("D1", -1)
    adc["hardware"].closeDrawer("D1")
    assert adc["dispensing"].completeDispense(request["requestID"]) == "completed"
    again = adc["dispensing"].requestDispense(session, "P-1001", "LORA", 2)
    assert again["verdict"] == "rejected"
    assert "already been dispensed" in again["reason"]
    assert adc["drawer"].getDrawerStatus("D1") == "locked"


def test_T_AUT_04_session_timeout_boundary(adc):
    """Boundary: 179 s idle is still valid, exactly 180 s idle ends the session."""
    session = login(adc, "N001", "1111")["sessionId"]
    adc["clock"].skip(179)
    assert adc["auth"].isAuthorized(session, "DISPENSE") == True     # this also resets the timer
    adc["clock"].skip(180)
    assert adc["auth"].isAuthorized(session, "DISPENSE") == False
    assert "SESSION_EXPIRED" in event_types(adc)


def test_T_FLT_01_drawer_open_limit_boundary(adc):
    """Boundary: open for 30 s is allowed, open for 31 s raises DRAWER_NOT_SECURED and the safe state."""
    session = login(adc, "N001", "1111")["sessionId"]
    adc["dispensing"].requestDispense(session, "P-1001", "LORA", 2)
    adc["hardware"].openDrawer("D1")
    adc["faults"].checkHardwareStatus()             # the 30 s timer starts here
    adc["clock"].skip(30)
    adc["faults"].checkHardwareStatus()
    assert adc["faults"].getActiveFaults() == []
    assert adc["mode"].getCurrentMode() == "NORMAL"
    adc["clock"].skip(1)
    assert adc["faults"].checkHardwareStatus() == "fault_detected"
    fault_types = [fault["faultType"] for fault in adc["faults"].getActiveFaults()]
    assert "DRAWER_NOT_SECURED" in fault_types
    assert adc["mode"].getCurrentMode() == "SAFE"
    assert adc["auth"].getUserIdentity(session) == "rejected"      # every session was ended


def test_T_COM_01_link_down_then_restored(adc):
    """Off-normal: with the link down a fault alarm is queued, not lost. It goes out when the link returns."""
    adc["transmission"].synchronizePendingMessages()
    adc["monitoring"].toggleLink()                  # link down
    assert adc["transmission"].checkConnection() == "disconnected"
    adc["faults"].reportFault("POWER_FAILURE", "POWER", "test")
    assert adc["transmission"].getPendingCount() == 1          # the MALFUNCTION (Part B has no maintenance request)
    assert adc["mode"].getCurrentMode() == "NORMAL"            # a MAJOR fault does not stop the cabinet
    adc["monitoring"].toggleLink()                  # link back up
    assert adc["transmission"].synchronizePendingMessages() == "sent"
    assert adc["transmission"].getPendingCount() == 0


def test_T_COM_02_unknown_command_rejected(adc):
    """Off-normal: the Monitoring System stub sends an unrecognized command -> rejected, mode unchanged."""
    adc["monitoring"].sendCommand("REBOOT")
    assert adc["transmission"].receiveCommand() == "rejected"
    assert adc["mode"].getCurrentMode() == "NORMAL"
