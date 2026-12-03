"""M3 Message Codec.

Hides: the format of messages exchanged with ADC units (currently JSON).
Anticipated change: the ADC sub-team asks for a different format or new fields.
Only this module changes; the rest of the system works with Message objects.

Interface
  decode(raw) -> Message          raises DecodeError if the message is malformed
  encode(msg_type, unit_id, **fields) -> str
"""
import json
from dataclasses import dataclass, field
from datetime import date

# Fields every ADC -> Monitoring System message must carry (D1 assumption 1).
# Deliverable 3: the cabinet is named "cabinetId", as agreed with the ADC sub-team.
COMMON_FIELDS = ("type", "cabinetId", "seq", "timestamp")

# State every inbound message must report, kept in Message.fields. The field
# must be present: a string naming the unit's current malfunction, or null for
# none. A message without it is rejected, so a missing field can never be read
# as "no fault".
STATE_FIELDS = ("malfunctionType",)

# Extra fields required for each inbound message type.
INBOUND_TYPES = {
    "HEARTBEAT": ("softwareVersion",),
    "MALFUNCTION": ("alarmId",),            # malfunctionType must also be non-null
    "RESTOCK": ("userId", "slot", "medication", "lotNumber", "quantity", "expiryDate"),
    "DISPENSE": ("userId", "slot", "medication", "quantity"),
    "REMOVAL": ("userId", "slot", "medication", "lotNumber", "quantity"),
    "COMMAND_CONFIRM": ("commandId",),
    "LOGIN_REQUEST": ("requestId", "userId", "credentials"),
}

# Fields that must be non-empty text, and fields that must be whole numbers above zero.
TEXT_FIELDS = ("userId", "slot", "medication", "lotNumber", "softwareVersion")
POSITIVE_INT_FIELDS = ("quantity",)
# Reserved for entries the Monitoring System creates itself; a unit may not send it.
RESERVED_MALFUNCTION = "unknown"

# Outbound types the Monitoring System sends.
OUTBOUND_TYPES = ("ACK", "NACK", "UNIT_COMMAND", "LOGIN_RESPONSE")


class DecodeError(Exception):
    """The raw message could not be decoded into a valid Message."""


@dataclass
class Message:
    type: str
    unit_id: str
    seq: int
    timestamp: float
    fields: dict = field(default_factory=dict)


def decode(raw):
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise DecodeError("not valid JSON")
    if not isinstance(data, dict):
        raise DecodeError("message must be a JSON object")
    for name in COMMON_FIELDS:
        if name not in data:
            raise DecodeError("missing field '%s'" % name)
    msg_type = data["type"]
    if msg_type not in INBOUND_TYPES:
        raise DecodeError("unknown message type '%s'" % msg_type)
    for name in INBOUND_TYPES[msg_type]:
        if name not in data:
            raise DecodeError("missing field '%s' for %s" % (name, msg_type))
    for name in STATE_FIELDS:
        if name not in data:
            raise DecodeError("missing field '%s'" % name)
    malfunction = data["malfunctionType"]
    if malfunction is not None and (not isinstance(malfunction, str) or not malfunction):
        raise DecodeError("malfunctionType must be a non-empty string or null")
    if msg_type == "MALFUNCTION" and malfunction is None:
        raise DecodeError("a MALFUNCTION report must name its malfunctionType")
    if malfunction == RESERVED_MALFUNCTION:
        raise DecodeError("malfunctionType '%s' is reserved" % RESERVED_MALFUNCTION)
    for name in TEXT_FIELDS:
        if name in data and (not isinstance(data[name], str) or not data[name]):
            raise DecodeError("%s must be non-empty text" % name)
    for name in POSITIVE_INT_FIELDS:
        if name in data and (not isinstance(data[name], int) or isinstance(data[name], bool)
                             or data[name] <= 0):
            raise DecodeError("%s must be a whole number above zero" % name)
    if not isinstance(data["seq"], int) or isinstance(data["seq"], bool):
        raise DecodeError("seq must be an integer")
    if not isinstance(data["cabinetId"], str):
        raise DecodeError("cabinetId must be a string")
    extra = {k: v for k, v in data.items() if k not in COMMON_FIELDS}
    if "expiryDate" in extra:
        try:
            extra["expiryDate"] = date.fromisoformat(extra["expiryDate"])
        except (TypeError, ValueError):
            raise DecodeError("expiryDate must be a date like 2027-03-15")
    return Message(msg_type, data["cabinetId"], data["seq"], float(data["timestamp"]), extra)


def encode(msg_type, unit_id, **fields):
    if msg_type not in OUTBOUND_TYPES and msg_type not in INBOUND_TYPES:
        raise ValueError("unknown message type '%s'" % msg_type)
    body = {"type": msg_type, "cabinetId": unit_id}
    body.update(fields)
    return json.dumps(body)
