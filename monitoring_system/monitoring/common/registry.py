"""M7 Unit Registry.

Hides: how the list of ADC units and their fixed details is kept.
Anticipated change: units are added, moved or loaded from a hospital asset list.
No fixed number of units is assumed (best-practices document).

Interface
  register(unit_id, location)
  is_registered(unit_id) -> bool
  get(unit_id) -> Unit                raises KeyError if unknown
  all() -> list of Unit                  sorted by unit_id
"""
from dataclasses import dataclass


@dataclass
class Unit:
    unit_id: str
    location: str


class UnitRegistry:
    def __init__(self):
        self._units = {}

    def register(self, unit_id, location):
        if unit_id in self._units:
            raise ValueError("unitId %s already registered (NAT-4)" % unit_id)
        self._units[unit_id] = Unit(unit_id, location)

    def is_registered(self, unit_id):
        return unit_id in self._units

    def get(self, unit_id):
        return self._units[unit_id]

    def all(self):
        return [self._units[k] for k in sorted(self._units)]
