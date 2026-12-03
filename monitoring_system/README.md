# Part B Monitoring System (3K04 Deliverable 2)

Python 3.9+ with the standard library only. Nothing to install.

## Run the demo
    python run_demo.py          (or python3 run_demo.py)

The dashboard opens at http://localhost:8000. Time runs 10x faster so timeouts
are quick to show (`--speed 1` for real time, `--port 8001` for another port).
With the 5-minute heartbeat, a unit goes OFFLINE 600 s after its last message:
about 60 s of real time at 10x, or 12 s with `--speed 50`.

Sign in (top right) as **itadmin / admin123** to acknowledge alarms, return
units to service and get the maintenance report, or as **pmanager / pharm123**
(pharmacy manager) for the operation report. Only these two roles can sign in to
the monitoring system.

| Account | Password | Role | Monitor sign-in | Cabinet login |
|---|---|---|---|---|
| itadmin | admin123 | IT administrator | yes | yes (maintenance) |
| pmanager | pharm123 | Pharmacy manager | yes | yes (restock, remove) |
| tech1 | tech123 | Pharmacy technician | no | yes (restock, remove) |
| nurse1 | nurse123 | Nurse | no | yes (dispense) |
| manager | manager123 | Hospital manager | no | no (receives escalations only) |
| former | old123 | Nurse, inactive | no | no |

The demo always starts at 2026-11-06 08:00 with some stock already in the cabinets:
ADC-1 S2 (ibuprofen, 12 units) expires in 8 days, and ADC-3 S1 starts below the
low-stock threshold.

The purple **ADC simulator** panel at the bottom stands in for the ADC
sub-team's cabinets. It is a test tool, not part of the Monitoring System.

## Demo scenarios
| Ask | Do this | You should see |
|---|---|---|
| Receive alarm, display (FR-ALM-01) | ADC-1: printer_failure (LOW) | Alarm ACTIVE with its category, IT admin notified, unit stays IN SERVICE |
| Freeze on HIGH (FR-ALM-02) | ADC-1: drawer_jam (HIGH) | FREEZE PENDING, then FROZEN, UNAVAILABLE |
| CRITICAL overrides freeze | ADC-1: drawer_jam, then lock_failure (CRITICAL) | SHUT DOWN |
| Unknown malfunction | ADC-1: unknown_fault | UNCLASSIFIED, treated as HIGH: FROZEN |
| No confirmation (off-normal) | ADC-3: Stop confirming commands, then lock_failure | UNCONFIRMED after 10 s + CRITICAL notification |
| Release refused (FR-ALM-03) | Return to service before resolving | "every HIGH or CRITICAL alarm ... must be RESOLVED first" |
| Release | Acknowledge and Fault fixed, in either order, then Return to service | RESOLVED, then IN SERVICE, AVAILABLE |
| Communication loss (FR-COM-02) | ADC-2: Cut network | UNRESPONSIVE (305 s), OFFLINE + STALE (600 s); Restore network |
| Login at cabinet (FR-COM-03) | Log in as nurse1, tech1, manager, wrong password; also on a frozen unit | approve / approve without controlled / deny (no cabinet access) / deny / no dispensing |
| Monitor sign-in | Sign in (top right) as nurse1 or manager | Refused: can't sign in to the monitoring system |
| Stock actions need a cabinet login | ADC-1: Dispense without logging in; log in as tech1 and Dispense; log in as nurse1 and Dispense | "log in at the cabinet first" / "tech1 may not dispense" / dispensed, reported as nurse1 |
| Malformed message (FR-COM-01) | Send malformed message | REJECT_MESSAGE NACK in the audit log |
| Low stock (FR-INV-02) | ADC-1: log in as nurse1, Dispense slot S2, qty 2 | LOW STOCK alert for S2 (10 left), pharmacy manager notified |
| Alert clears (FR-INV-02) | ADC-1: log in as tech1, Restock S2, ibuprofen 200 mg, lot L200, qty 20, expiry 2026-11-14 | S2 alert cleared |
| Near expiry (FR-INV-02) | Skip forward a day | NEAR EXPIRY alert for ADC-1 S2; units stay ONLINE |
| Expired, then removed | Skip forward 9 days in total, then (as tech1) Remove S2 lot L200 | EXPIRED alert, then cleared (LOW STOCK remains: slot empty) |
| Refused by the records (FR-INV-01) | ADC-1: (as tech1) Restock S2 with a different expiry date | NACK: the slot holds another expiry date |
| Operation report (FR-INV-03) | Sign in as pmanager, Operation report, ADC-1 | Every restock, dispense and removal in the period |
| Maintenance report (FR-REC-01) | Sign in as itadmin, freeze a unit, then Maintenance report | Alarms, total downtime, software version |
| Event log (FR-REC-02) | Any of the above | Each event appears once, with the unit's malfunction (unknown on system entries) |

## Tests
    python -m unittest discover -s tests -t .

## Where things are
`monitoring/` has one folder per component in the architecture diagram. Each
file's docstring says what it hides (its secret) and lists its interface.

| Folder (diagram component) | Modules |
|---|---|
| `comms_link/` | M3 Codec, M4 Transport, M9 ADC Link |
| `monitor_controller/` | `system.py`, the only place that connects the modules |
| `inventory_manager/` | M16 Inventory Manager |
| `alarm_manager/` | M11 Alarm Manager, M12 Service State Controller |
| `communication_monitor/` | M10 Connection Monitor |
| `access_control/` | M8 Access Control |
| `event_logger/` | M15 Event Logger (events at units), M5 Audit Log (what the system and users do) |
| `report_generator/` | M18 Report Generator |
| `alert_unit/` | M17 Inventory Alerts, M6 Notifier |
| `dashboard/` | M14 Dashboard, M13 Status View, `ui/dashboard.html` |
| `common/` (not a diagram component) | M1 Configuration, M2 Clock, M7 Unit Registry |

- `adc_sim/simulator.py` simulated ADC units (test tool).
- `tests/` 152 tests covering every REQ table and invariant, plus the merged system end to end.
- Malfunction categories and ratings: the table at the top of `monitoring/alarm_manager.py`.
