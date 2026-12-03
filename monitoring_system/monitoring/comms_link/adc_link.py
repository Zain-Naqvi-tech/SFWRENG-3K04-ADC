"""M9 ADC Link (FR-COM-01).

Hides: the message validation rules and the bookkeeping for each unit's
sequence numbers. Uses the Codec (format) and Transport (delivery), so it does
not know either of those.
Anticipated change: new message types or stricter validation rules.

Interface
  on(msg_type, handler)            handler(Message) -> optional dict to log; may raise MessageRejected
  on_contact(fn)                   fn(unit_id) called for every valid message (used by M10)
  on_message(fn)                   fn(Message) called for every valid message, before its handler
  send_unit_command(unit_id, command_id, command)
  send_login_response(unit_id, request_id, decision)

Validation (REQ FR-COM-01)
  valid      registered unitId AND correct format AND seq > last seq  -> handle, ACK
  duplicate  seq <= last seq                                             -> ACK only
  invalid    unregistered or malformed                                   -> NACK, log
"""
from . import codec


class MessageRejected(Exception):
    """Raised by a handler when a well-formed message is not acceptable (e.g. bad severity)."""


class ADCLink:
    def __init__(self, transport, registry, audit, clock):
        self._transport = transport
        self._registry = registry
        self._audit = audit
        self._clock = clock
        self._handlers = {}
        self._contact_listeners = []
        self._message_listeners = []
        self._last_seq = {}
        transport.set_receiver(self._receive)

    def on(self, msg_type, handler):
        self._handlers[msg_type] = handler

    def on_contact(self, fn):
        self._contact_listeners.append(fn)

    def on_message(self, fn):
        self._message_listeners.append(fn)

    # ---------- inbound ----------
    def _receive(self, sender_id, raw):
        try:
            msg = codec.decode(raw)
        except codec.DecodeError as err:
            self._nack(sender_id, None, str(err))
            return
        if msg.unit_id != sender_id or not self._registry.is_registered(msg.unit_id):
            self._nack(sender_id, msg.seq, "unregistered unitId")
            return
        last = self._last_seq.get(msg.unit_id)
        if last is not None and msg.seq <= last:
            self._send(msg.unit_id, "ACK", ackSeq=msg.seq, duplicate=True)
            return
        self._last_seq[msg.unit_id] = msg.seq
        for fn in self._contact_listeners:
            fn(msg.unit_id)
        for fn in self._message_listeners:
            fn(msg)
        handler = self._handlers.get(msg.type)
        try:
            if handler is not None:
                handler(msg)
        except MessageRejected as err:
            self._nack(msg.unit_id, msg.seq, str(err))
            return
        self._send(msg.unit_id, "ACK", ackSeq=msg.seq)

    def _nack(self, unit_id, seq, reason):
        self._audit.record("SYSTEM", unit_id, "REJECT_MESSAGE", "NACK", reason)
        self._send(unit_id, "NACK", ackSeq=seq, reason=reason)

    # ---------- outbound ----------
    def _send(self, unit_id, msg_type, **fields):
        fields["timestamp"] = round(self._clock.now(), 1)
        self._transport.send(unit_id, codec.encode(msg_type, unit_id, **fields))

    def send_unit_command(self, unit_id, command_id, command):
        self._send(unit_id, "UNIT_COMMAND", commandId=command_id, command=command)

    def send_login_response(self, unit_id, request_id, decision):
        self._send(unit_id, "LOGIN_RESPONSE", requestId=request_id,
                   decision="APPROVE" if decision.approved else "DENY",
                   permittedActions=decision.actions, reason=decision.reason)
