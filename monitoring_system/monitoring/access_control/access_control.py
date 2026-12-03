"""M8 Access Control (FR-COM-03, US-COM-02).

Hides: how accounts, passwords, roles and permissions are stored and checked.
Anticipated change: roles or permissions change, or the hospital switches to
badge / single sign-on authentication.

Interface
  add_account(user_id, password, role, active=True)
  authenticate(user_id, password) -> role or None
  has_permission(user_id, permission) -> bool
  decide_unit_login(user_id, credentials, service_state) -> LoginDecision
"""
import hashlib
import os
from dataclasses import dataclass, field

# Actions a user may perform at an ADC unit, by role. Only these four roles may log
# in at a cabinet; any other role (the hospital manager) is denied.
ROLE_UNIT_ACTIONS = {
    "NURSE": {"DISPENSE", "DISPENSE_CONTROLLED", "VIEW_INVENTORY"},
    "PHARMACY_MANAGER": {"RESTOCK", "REMOVE", "VIEW_INVENTORY"},
    "PHARMACY_TECHNICIAN": {"RESTOCK", "REMOVE", "VIEW_INVENTORY"},
    "IT_ADMINISTRATOR": {"MAINTENANCE"},
}

# Actions a user may perform in the Monitoring System itself, by role.
# Only the pharmacy manager and IT administrator may sign in to the monitoring
# system (SIGN_IN); the other roles have no permissions there. The hospital
# manager still receives notifications (escalations), sent by role.
ROLE_SYSTEM_PERMISSIONS = {
    "NURSE": set(),
    "PHARMACY_MANAGER": {"SIGN_IN", "VIEW_INVENTORY_ALERTS", "REQUEST_OPERATION_REPORT"},
    "PHARMACY_TECHNICIAN": set(),
    "IT_ADMINISTRATOR": {"SIGN_IN", "ACKNOWLEDGE_ALARM", "RETURN_TO_SERVICE",
                         "REQUEST_MAINTENANCE_REPORT"},
    "HOSPITAL_MANAGER": set(),
}

DISPENSING_ACTIONS = {"DISPENSE", "DISPENSE_CONTROLLED"}


@dataclass
class LoginDecision:
    approved: bool
    actions: list = field(default_factory=list)
    reason: str = ""


@dataclass
class _Account:
    role: str
    salt: bytes
    digest: bytes
    active: bool


def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 10000)


class AccessControl:
    def __init__(self):
        self._accounts = {}

    def add_account(self, user_id, password, role, active=True):
        if role not in ROLE_SYSTEM_PERMISSIONS:        # every role is listed there
            raise ValueError("unknown role %s" % role)
        salt = os.urandom(16)
        self._accounts[user_id] = _Account(role, salt, _hash(password, salt), active)

    def role_of(self, user_id):
        acct = self._accounts.get(user_id)
        return acct.role if acct else None

    def authenticate(self, user_id, password):
        acct = self._accounts.get(user_id)
        if acct is None or not acct.active or not isinstance(password, str):
            return None
        return acct.role if _hash(password, acct.salt) == acct.digest else None

    def has_permission(self, user_id, permission):
        acct = self._accounts.get(user_id)
        return bool(acct and acct.active and permission in ROLE_SYSTEM_PERMISSIONS[acct.role])

    def decide_unit_login(self, user_id, credentials, service_state):
        """FR-COM-03 decision table. service_state is the unit's current service state."""
        acct = self._accounts.get(user_id)
        if acct is None:
            return LoginDecision(False, [], "unknown user")
        if not acct.active:
            return LoginDecision(False, [], "account inactive")          # INV-COM-03b
        if self.authenticate(user_id, credentials) is None:
            return LoginDecision(False, [], "credentials do not match")
        if acct.role not in ROLE_UNIT_ACTIONS:
            return LoginDecision(False, [], "role has no cabinet access")
        actions = set(ROLE_UNIT_ACTIONS[acct.role])                     # INV-COM-03a
        if service_state != "IN SERVICE":
            actions -= DISPENSING_ACTIONS                                 # INV-COM-03c
        return LoginDecision(True, sorted(actions), "")
