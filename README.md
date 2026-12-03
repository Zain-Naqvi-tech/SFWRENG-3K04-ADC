# ADC + Monitoring System, integrated (Deliverable 3)

Our ADC (Part A, Sub-team 78) connected to the Part B Monitoring System, using the JSON format agreed
between the teams. The original code of both teams is untouched in its own folders. This is a separate copy.

```
SFWRENG-3K04-Integrated/
  adc/                 our cabinet          (run main.py)
  monitoring_system/   the Part B system    (their run_demo.py still runs on its own)
```

## Run it (VS Code)

1. **File → Open Folder**, and pick `SFWRENG-3K04-Integrated`.
2. Open `adc/main.py` and click **Run Python File** (the ▶ at the top right).
   Or in the terminal: `cd adc`, then `python main.py`.

**Both open side by side on one screen:** the cabinet window on the left half, and the Monitoring System
dashboard on the right half, in its own Chrome (or Edge) window. On a small screen, the cabinet window is
drawn a little smaller so nothing is cut off. If neither browser is found, the dashboard opens in a normal
tab at http://localhost:8000.
On the dashboard, sign in (top right) as **itadmin / admin123**. Our cabinet, **ADC-78-01**, is the only one:
their simulated cabinets and their purple simulator panel are not used, since the real ADC takes their place.

Python 3.9 or newer, nothing to install. Port 8000 must be free, so close their `run_demo.py` if it's running.
Every start resets both systems, so the demo always begins the same way.

## The demo (in this order)

Cabinet logins: nurse `N001`/`1111`, pharmacist `P001`/`3333`, technician `T001`/`4444`.

| # | On the cabinet | On the Monitoring System dashboard |
|---|---|---|
| 1 | Just start it. The Activity panel shows our first messages, each with **ACK** | ADC-78-01 is **ONLINE**. Its stock (D1 to D4) is in the inventory table. D4 (MORP) has an **expired** alert, as on the cabinet |
| 2 | Log in `P001`. **4 - Restock**: `LORA`, `2000`, `2099-01-01`, `10` | D1 LORA goes **20 → 30**. The event log shows a restock by P001 |
| 3 | Log in `N001`. **3 - Dispense**: `P-1001`, `LORA`, `2`, then **Take dose and close** | D1 goes **30 → 29** |
| 4 | **3 - Dispense**: `P-1002`, `AMOX`, `500`, then **Take dose, leave drawer open**. The cabinet goes SAFE, then the top bar turns dark blue: **FROZEN** | A **drawer_jam HIGH** alarm. The cabinet goes FREEZE PENDING, then **FROZEN** once we confirm |
| 5 | Log in `T001`. **28 - Repair all**, then **7 - Resolve fault**: `F-1` | **Acknowledge** the alarm: it becomes RESOLVED. Then **Return to service** on ADC-78-01 |
| 5 | The cabinet goes back to **Operational** by itself. **No restart needed** | ADC-78-01 is **IN SERVICE** |
| 6 | **20 - Network down/up** (down). Log in `P001`, restock `ACET`, `2001`, `2099-01-01`, `5`. "Saved locally", messages waiting | Nothing arrives. D2 stays at 30 |
| 6 | **24 - Skip 5 minutes**, twice. (Both systems share the clock, so this moves their time too) | ADC-78-01 goes **UNRESPONSIVE**, then **OFFLINE** |
| 6 | **20 - Network down/up** (up). The waiting messages go out | ADC-78-01 is **ONLINE** again, and D2 goes **30 → 35** |
| 7 | Restock `AMOX`, `3001`, `2098-06-30`, `5` (a different expiry date) | Their records refuse it. Our Activity panel shows their **NACK** and the reason |
| 8 | **Do this last.** Log in `N001`. Dispense `P-1001`, `ACET`, `1000`, then **Take dose and close, but the lock jams** | A **lock_failure CRITICAL** alarm. They send SHUTDOWN, and we confirm: **SHUT DOWN** |
| 8 | "SHUTDOWN command received" and a **Close** button. The cabinet window closes | The dashboard keeps running. Press **Ctrl+C** in the terminal to stop it |

## What crosses the boundary

| Direction | Message | When |
|---|---|---|
| ADC → MS | `HEARTBEAT` | Every 5 minutes, and as soon as a fault is fixed |
| ADC → MS | `MALFUNCTION` | As soon as a fault is found |
| ADC → MS | `RESTOCK`, `DISPENSE` | As soon as one is confirmed at the cabinet |
| ADC → MS | `COMMAND_CONFIRM` | After we carry out their command |
| MS → ADC | `UNIT_COMMAND`: `FREEZE`, `SHUTDOWN`, `RELEASE` | After a HIGH or CRITICAL alarm, or Return to service |
| MS → ADC | `ACK` / `NACK` | The reply to every message we send |

Every message is the agreed JSON, for example:

```json
{"type": "RESTOCK", "cabinetId": "ADC-78-01", "seq": 6, "timestamp": 41.2, "malfunctionType": null,
 "userId": "P001", "slot": "D1", "medication": "LORA", "lotNumber": "2000", "quantity": 10, "expiryDate": "2099-01-01"}
```

Our fault names in their words (in `transmission.py`). Any other fault goes under its own name, and they treat a name they don't know as HIGH.

| Our fault | Their malfunction | Their severity | What they do |
|---|---|---|---|
| LOCK_FAILURE | `lock_failure` | CRITICAL | SHUTDOWN |
| DRAWER_NOT_SECURED | `drawer_jam` | HIGH | FREEZE |
| INVENTORY_CORRUPT | `inventory_database_error` | HIGH | FREEZE |
| POWER_FAILURE | `running_on_battery` | LOW | No command |
| HARDWARE_UNRESPONSIVE | `hardware_unresponsive` (unknown to them) | HIGH | FREEZE |

**Not integrated** (say this at the demo):
- **Logins.** They can approve cabinet logins (`LOGIN_REQUEST`), but our cabinet still checks badges and PINs itself.
- **Removals.** Our cabinet has no "remove expired stock" action, so we never send `REMOVAL`.
- **Authorized orders.** These are not in their interface, so they are still simulated (`monitoring_link.py`).
- **Our other log events** (logins, overrides, mode changes). They have no message type, so they stay in our log.

## What changed, and why

Only what the integration needed. Every change is marked "Deliverable 3" in the code.

**Our ADC (`adc/`)**

| File | Change |
|---|---|
| `monitoring_link.py` | **New** helper. Starts their system with our cabinet as its only one (their simulated cabinets are not started), gives Transmission the real link (same interface as the old stand-in), and opens their dashboard on the right half of the screen |
| `transmission.py` | The agreed JSON format, our fault names in theirs, command confirmations, and their ACK/NACK shown |
| `event_logger.py` | Events go out as they happen, not every 5 minutes. The 5-minute report is now their heartbeat |
| `operational_mode.py` | **New `unfreeze`**: their RELEASE ends a freeze. A restart is no longer the only way out |
| `inventory_manager.py` | Starting stock is reported once, so their records match ours. Drug ID in restocks, to match dispenses |
| `main.py` | Uses the real link, handles RELEASE, confirms every command. Freeze/Shutdown demo buttons removed (their dashboard sends them now) |
| `simulation.py` | The clock gives "seconds since start" (the JSON `timestamp`). The test stand-in uses the new command format |
| `display.py` | Buttons 21 and 23 removed. The window takes the left half of the screen (3 button columns, slightly smaller title), and is drawn smaller on a small screen |
| `display_terminal.py` | Buttons 21 and 23 removed |
| `test_adc.py` | T-COM-01 now expects 1 queued message, not 2: they have no maintenance request message |

**Their Monitoring System (`monitoring_system/`)**

| File | Change |
|---|---|
| `monitoring/comms_link/codec.py` | `unitId` renamed `cabinetId`, the agreed field name |
| `monitoring/dashboard/ui/dashboard.html` | The simulator panel is hidden when there are no simulated cabinets (their own `run_demo.py` still shows it) |
| `adc_sim/simulator.py` | The same rename, so their simulated cabinets still work in their unit tests and their own `run_demo.py` |
| `tests/test_communication.py`, `tests/test_integration.py` | The same rename in their test messages |

## Tests

From `adc/`: `python -m pytest test_adc.py -v` (12 tests, needs `pip install pytest`).
From `monitoring_system/`: `python -m unittest discover -s tests -t .` (their 166 tests).

## Known limits

- **One malfunction at a time.** Their system tracks one malfunction per cabinet. With two faults open, we report the newest one.
- **Shutdown is final.** It closes the cabinet, so it can't receive RELEASE. Do it last.
- **Don't restart while frozen.** The cabinet would come back Operational while their dashboard still says FROZEN. Use Return to service instead.
- **Real-time dashboard.** Their dashboard now runs in real time on our clock, not 10x faster. Use **24 - Skip 5 minutes** to move both.
- **Failed dispenses.** If a dispense fails but a dose was still taken, only our inventory records it. They only hear about completed dispenses.
