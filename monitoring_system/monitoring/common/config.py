"""M1 Configuration.

Hides: the timing and policy values chosen in Deliverable 1 ("Defined values").
Anticipated change: the team or the ADC sub-team changes a timeout or threshold.
Only this file changes.
"""
from datetime import datetime

# FR-COM-02 / NAT-2: the ADC sends a heartbeat every HEARTBEAT_INTERVAL_S seconds.
HEARTBEAT_INTERVAL_S = 300                                                  # 5 minutes
# Allowance for network delay before a heartbeat counts as missed (NAT-3).
HEARTBEAT_TOLERANCE_S = 5
# Missed heartbeats in a row before a unit is OFFLINE.
MISSED_HEARTBEATS_FOR_OFFLINE = 2

# Limits used by the Connection Monitor.
UNRESPONSIVE_AFTER_S = HEARTBEAT_INTERVAL_S + HEARTBEAT_TOLERANCE_S         # 305 s: one heartbeat missed
OFFLINE_AFTER_S = MISSED_HEARTBEATS_FOR_OFFLINE * HEARTBEAT_INTERVAL_S       # 600 s: team decision
# FR-COM-02: the OFFLINE notification appears within this long of the last valid message.
OFFLINE_NOTIFY_LIMIT_S = 630

# FR-ALM-02 / FR-ALM-03: time allowed for the ADC to confirm a unit command.
COMMAND_CONFIRM_TIMEOUT_S = 10

# SM2: an unacknowledged alarm is escalated after this long.
ESCALATION_TIME_S = 120

# The calendar date and time when the clock reads 0 (fixed, so the demo and
# tests always start at the same moment). Real time = START_TIME + clock seconds
# + days skipped with the demo's "skip forward a day" control.
START_TIME = datetime(2026, 11, 6, 8, 0)

# FR-ALM-01: the only valid alarm severities.
SEVERITIES = ("LOW", "HIGH", "CRITICAL")
