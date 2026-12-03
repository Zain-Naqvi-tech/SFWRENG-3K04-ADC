"""FR-COM-03 (US-COM-02) decision table and invariants."""
import unittest

from tests.helpers import CRITICAL_FAULT, HIGH_FAULT, LOW_FAULT, Rig


class TestUnitLogin(unittest.TestCase):
    def setUp(self):
        self.r = Rig()

    def test_nurse_approved_with_controlled_access(self):
        resp = self.r.adc["ADC-1"].login("nurse1", "nurse123")
        self.assertEqual(resp["decision"], "APPROVE")
        self.assertIn("DISPENSE_CONTROLLED", resp["permittedActions"])

    def test_technician_gets_no_controlled_access(self):                  # INV-COM-03a
        resp = self.r.adc["ADC-1"].login("tech1", "tech123")
        self.assertEqual(resp["decision"], "APPROVE")
        self.assertNotIn("DISPENSE_CONTROLLED", resp["permittedActions"])

    def test_wrong_password_denied_and_logged(self):
        resp = self.r.adc["ADC-1"].login("nurse1", "wrong")
        self.assertEqual(resp["decision"], "DENY")
        last = self.r.system.audit.entries()[-1]
        self.assertEqual((last["action"], last["outcome"]), ("UNIT_LOGIN", "DENY"))

    def test_inactive_and_unknown_accounts_denied(self):                 # INV-COM-03b
        self.assertEqual(self.r.adc["ADC-1"].login("former", "old123")["decision"], "DENY")
        self.assertEqual(self.r.adc["ADC-1"].login("ghost", "x")["decision"], "DENY")

    def test_no_dispensing_on_frozen_unit(self):                         # INV-COM-03c
        self.r.adc["ADC-1"].report_malfunction(HIGH_FAULT)
        self.r.run(3)
        resp = self.r.adc["ADC-1"].login("nurse1", "nurse123")
        self.assertEqual(resp["decision"], "APPROVE")
        self.assertFalse({"DISPENSE", "DISPENSE_CONTROLLED"} & set(resp["permittedActions"]))


if __name__ == "__main__":
    unittest.main()


class TestCabinetSession(unittest.TestCase):      # stock actions need an approved login at the cabinet
    def setUp(self):
        from datetime import date
        self.r = Rig()
        self.adc = self.r.adc["ADC-1"]
        self.expiry = date(2027, 3, 1)

    def inventory(self):
        return [(s["slot"], s["quantity"]) for s in self.r.system.snapshot()["inventory"]]

    def test_nothing_without_a_login(self):
        self.assertEqual(self.adc.restock("S1", "ibuprofen 200 mg", "L1", 20, self.expiry),
                         "log in at the cabinet first")
        self.assertEqual(self.adc.dispense("S1", 1), "log in at the cabinet first")
        self.assertEqual(self.adc.remove("S1", "L1", 1), "log in at the cabinet first")
        self.assertEqual(self.inventory(), [])                  # nothing was sent

    def test_only_permitted_actions(self):
        self.r.login("ADC-1", "nurse1")
        self.assertEqual(self.adc.restock("S1", "ibuprofen 200 mg", "L1", 20, self.expiry), "nurse1 may not restock")
        self.r.login("ADC-1", "tech1")
        self.assertIsNone(self.adc.restock("S1", "ibuprofen 200 mg", "L1", 20, self.expiry))
        self.assertEqual(self.adc.dispense("S1", 1), "tech1 may not dispense")
        self.assertEqual(self.inventory(), [("S1", 20)])

    def test_actions_are_reported_as_the_logged_in_user(self):
        self.r.login("ADC-1", "pmanager")
        self.adc.restock("S1", "ibuprofen 200 mg", "L1", 20, self.expiry)
        self.assertEqual(self.r.system.events.get_recent(1)[0].user, "pmanager")

    def test_denied_login_and_logout_end_the_session(self):
        self.r.login("ADC-1", "tech1")
        self.assertEqual(self.adc.session["userId"], "tech1")
        self.adc.login("tech1", "wrong")                        # a new attempt ends the old session
        self.assertIsNone(self.adc.session)
        self.r.login("ADC-1", "tech1")
        self.adc.logout()
        self.assertIsNone(self.adc.session)
        self.assertEqual(self.adc.remove("S1", "L1", 1), "log in at the cabinet first")

    def test_no_dispensing_from_a_frozen_cabinet(self):
        self.r.login("ADC-1", "tech1")
        self.adc.restock("S1", "ibuprofen 200 mg", "L1", 20, self.expiry)
        self.r.login("ADC-1", "nurse1")                         # logged in while IN SERVICE
        self.adc.report_malfunction(HIGH_FAULT)
        self.r.run(3)                                           # cabinet now FROZEN
        self.assertEqual(self.adc.dispense("S1", 1), "the cabinet is FROZEN: no dispensing")
        self.assertEqual(self.inventory(), [("S1", 20)])


class TestWhoMaySignInWhere(unittest.TestCase):   # monitor: pharmacy manager + IT admin; cabinet: the 4 unit roles
    def setUp(self):
        self.r = Rig()

    def test_monitor_sign_in_only_for_pharmacy_manager_and_it_admin(self):
        from monitoring.monitor_controller.system import OperationRejected
        self.assertEqual(self.r.system.sign_in("pmanager", "pharm123"), "PHARMACY_MANAGER")
        self.assertEqual(self.r.system.sign_in("itadmin", "admin123"), "IT_ADMINISTRATOR")
        for user, password in (("nurse1", "nurse123"), ("tech1", "tech123"), ("manager", "manager123")):
            with self.assertRaises(OperationRejected) as caught:
                self.r.system.sign_in(user, password)
            self.assertIn("can't sign in to the monitoring system", str(caught.exception))
        self.assertEqual(self.r.system.audit.entries(1)[0]["outcome"], "DENIED")

    def test_cabinet_login_for_the_four_unit_roles_only(self):
        adc = self.r.adc["ADC-1"]
        for user, password in (("nurse1", "nurse123"), ("tech1", "tech123"),
                               ("pmanager", "pharm123"), ("itadmin", "admin123")):
            self.assertEqual(adc.login(user, password)["decision"], "APPROVE", user)
        self.assertEqual(adc.login("itadmin", "admin123")["permittedActions"], ["MAINTENANCE"])
        resp = adc.login("manager", "manager123")
        self.assertEqual((resp["decision"], resp["reason"]), ("DENY", "role has no cabinet access"))
