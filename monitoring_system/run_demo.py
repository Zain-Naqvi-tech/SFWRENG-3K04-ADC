"""Start the Monitoring System demo.

    python run_demo.py              (time runs 10x faster so timeouts are quick to show)
    python run_demo.py --speed 1    (real time)

Then open http://localhost:8000 in a browser. No packages to install.
"""
import argparse
import threading
import time
import webbrowser
from datetime import timedelta

from monitoring.common import config
from monitoring.common.clock import SystemClock
from monitoring.comms_link.transport import InMemoryTransport
from monitoring.dashboard.web_ui import make_server
from monitoring.monitor_controller.system import MonitoringSystem
from adc_sim.simulator import SimulatedADC

UNITS = [("ADC-1", "Ward 3B"), ("ADC-2", "Ward 3B"), ("ADC-3", "Ward 5A")]
ACCOUNTS = [
    ("itadmin", "admin123", "IT_ADMINISTRATOR", True),
    ("manager", "manager123", "HOSPITAL_MANAGER", True),
    ("nurse1", "nurse123", "NURSE", True),
    ("pmanager", "pharm123", "PHARMACY_MANAGER", True),
    ("tech1", "tech123", "PHARMACY_TECHNICIAN", True),
    ("former", "old123", "NURSE", False),
]


# Starting stock: (unit, slot, medication, lot, quantity, expires this many days after the start).
# ADC-1 S2 is 8 days from expiry, so one "skip forward a day" raises a near-expiry alert,
# and dispensing 2 from it raises a low-stock alert (12 -> 10).
# ADC-3 S1 starts below the threshold, so a low-stock alert shows straight away.
STARTING_STOCK = [
    ("ADC-1", "S1", "acetaminophen 500 mg", "L100", 30, 120),
    ("ADC-1", "S2", "ibuprofen 200 mg", "L200", 12, 8),
    ("ADC-1", "S3", "amoxicillin 250 mg", "L300", 40, 60),
    ("ADC-2", "S1", "morphine 10 mg", "L400", 15, 90),
    ("ADC-3", "S1", "insulin glargine", "L500", 8, 30),
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--speed", type=float, default=10.0, help="how many system seconds pass per real second")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    clock = SystemClock(speed=args.speed)
    transport = InMemoryTransport()
    system = MonitoringSystem(clock, transport, audit_path="audit_log.jsonl")
    for user, pw, role, active in ACCOUNTS:
        system.access.add_account(user, pw, role, active)
    sims = {}
    for cid, loc in UNITS:
        system.register_unit(cid, loc)
        sims[cid] = SimulatedADC(cid, transport, clock)
        sims[cid].tick()   # first heartbeat: the unit reports its software version
    # Starting stock: a pharmacy technician logs in at each cabinet, restocks it, and logs out.
    for cid, slot, med, lot, qty, days in STARTING_STOCK:
        sims[cid].login("tech1", "tech123")
        sims[cid].restock(slot, med, lot, qty, config.START_TIME.date() + timedelta(days=days))
        sims[cid].logout()

    def ticker():
        while True:
            with system.lock:
                for sim in sims.values():
                    sim.tick()
                system.tick()
            time.sleep(0.1)

    threading.Thread(target=ticker, daemon=True).start()
    server = make_server(system, sims, port=args.port)
    url = "http://localhost:%d" % args.port
    print("Monitoring System running at %s  (time speed x%g, Ctrl+C to stop)" % (url, args.speed))
    print("Sign in as itadmin / admin123 to acknowledge alarms and return units to service,")
    print("or as pmanager / pharm123 for inventory alerts and the operation report.")
    print("Cabinet logins (simulator panel): nurse1 / nurse123, tech1 / tech123, pmanager, itadmin.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
