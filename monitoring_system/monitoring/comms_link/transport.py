"""M4 Transport.

Hides: how bytes travel between the Monitoring System and the ADC units
(currently in-process for the demo).
Anticipated change: integration with the ADC sub-team over a real network
(TCP, UDP, HTTP...). A new Transport subclass replaces InMemoryTransport and
nothing else changes.

Interface
  set_receiver(fn)            fn(sender_unit_id, raw) is called for every inbound message
  send(unit_id, raw)       deliver raw to that unit (may be lost, NAT-3)
"""


class Transport:
    def set_receiver(self, fn):
        raise NotImplementedError

    def send(self, unit_id, raw):
        raise NotImplementedError


class InMemoryTransport(Transport):
    """Connects simulated ADC units in the same Python process."""

    def __init__(self):
        self._receiver = None
        self._units = {}  # unit_id -> function(raw) on the ADC side

    # Monitoring System side
    def set_receiver(self, fn):
        self._receiver = fn

    def send(self, unit_id, raw):
        deliver = self._units.get(unit_id)
        if deliver is not None:
            deliver(raw)  # a disconnected unit drops it (NAT-3)

    # ADC side (used by the simulator only)
    def attach_unit(self, unit_id, deliver_fn):
        self._units[unit_id] = deliver_fn

    def from_unit(self, unit_id, raw):
        if self._receiver is not None:
            self._receiver(unit_id, raw)
