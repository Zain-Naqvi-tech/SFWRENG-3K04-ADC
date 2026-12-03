from monitoring.common.clock import ManualClock
from monitoring.comms_link.transport import InMemoryTransport
from monitoring.monitor_controller.system import MonitoringSystem
from adc_sim.simulator import SimulatedADC

# One malfunction of each severity (see the table in monitoring/alarm_manager.py).
LOW_FAULT = "printer_failure"        # HARDWARE, LOW: no command
HIGH_FAULT = "drawer_jam"            # HARDWARE, HIGH: freeze
CRITICAL_FAULT = "lock_failure"      # HARDWARE, CRITICAL: shut down


class Rig:
    """A Monitoring System, two simulated ADCs and a manual clock."""

    def __init__(self):
        self.clock = ManualClock()
        self.transport = InMemoryTransport()
        self.system = MonitoringSystem(self.clock, self.transport)
        self.adc = {}
        for cid, loc in (("ADC-1", "Ward 3B"), ("ADC-2", "Ward 3B")):
            self.system.register_unit(cid, loc)
            self.adc[cid] = SimulatedADC(cid, self.transport, self.clock)
        acc = self.system.access
        acc.add_account("itadmin", "admin123", "IT_ADMINISTRATOR")
        acc.add_account("manager", "manager123", "HOSPITAL_MANAGER")
        acc.add_account("nurse1", "nurse123", "NURSE")
        acc.add_account("tech1", "tech123", "PHARMACY_TECHNICIAN")
        acc.add_account("pmanager", "pharm123", "PHARMACY_MANAGER")
        acc.add_account("former", "old123", "NURSE", active=False)
        self.run(0)

    def run(self, seconds, step=1.0):
        """Advance time, ticking the ADCs and then the Monitoring System each step."""
        steps = int(round(seconds / step))
        for _ in range(max(steps, 1)):
            if seconds:
                self.clock.advance(step)
            for adc in self.adc.values():
                adc.tick()
            self.system.tick()

    PASSWORDS = {"itadmin": "admin123", "manager": "manager123", "nurse1": "nurse123",
                 "tech1": "tech123", "pmanager": "pharm123"}

    def login(self, cid, user):
        """Log `user` in at a simulated cabinet, so it may restock, dispense or remove."""
        response = self.adc[cid].login(user, self.PASSWORDS[user])
        assert response["decision"] == "APPROVE", response
        return response

    def unit_row(self, cid):
        return next(u for u in self.system.snapshot()["units"] if u["unitId"] == cid)

    def alarm(self, cid, alarm_id):
        return next(a for a in self.system.snapshot()["alarms"] if a["unitId"] == cid and a["alarmId"] == alarm_id)
