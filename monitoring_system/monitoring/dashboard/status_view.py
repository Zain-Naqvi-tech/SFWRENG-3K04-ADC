"""M13 Status View (FR-COM-04, US-COM-03, US-COM-04).

Hides: the rule that turns connection and service state into the
availability shown to staff, and which fields the dashboard shows.
Anticipated change: new availability categories or extra dashboard fields.

Interface
  availability(connection, service) -> "AVAILABLE" | "UNAVAILABLE" | "STATUS UNKNOWN"
  unit_rows(registry, connection_monitor, controller) -> list of dict, one per registered unit

REQ FR-COM-04 (rows are disjoint and cover every case)
  connection UNRESPONSIVE or OFFLINE                 STATUS UNKNOWN
  connection ONLINE and service IN SERVICE           AVAILABLE
  connection ONLINE and service anything else        UNAVAILABLE
"""


def availability(connection, service):
    if connection != "ONLINE":
        return "STATUS UNKNOWN"
    if service == "IN SERVICE":
        return "AVAILABLE"
    return "UNAVAILABLE"


def unit_rows(registry, connection_monitor, controller):
    rows = []
    for unit in registry.all():
        c = unit.unit_id
        conn = connection_monitor.state(c)
        svc = controller.state(c)
        rows.append({
            "unitId": c,
            "location": unit.location,
            "connection": conn,
            "service": svc,
            "pendingCommand": controller.pending_command(c),
            "availability": availability(conn, svc),
            "lastContact": round(connection_monitor.last_contact(c), 1),
            "stale": connection_monitor.is_stale(c),
        })
    return rows
