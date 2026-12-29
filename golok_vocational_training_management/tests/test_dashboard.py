from odoo import Command
from odoo.exceptions import AccessError

from .test_attendance import AttendanceCase
from .billing_fixture import billing_fixture, register


class TestDashboard(AttendanceCase):
    def dashboard(self, role="admin"):
        return self.as_role(self.env["golok.vti.dashboard"], role)

    def values(self, role="admin", **filters):
        dashboard = self.dashboard(role)
        cards = dashboard.overview(**filters)["cards"]
        for card in cards:
            action = dashboard.overview(key=card["key"], **filters)
            self.assertEqual(action["views"][0][1], "list")
            rows = dashboard.env[action["res_model"]].search(action["domain"])
            self.assertEqual(len(rows), card["value"], card["key"])
        return {c["key"]: c["value"] for c in cards}

    def test_t55_t170_t175_distinct_and_parity(self):
        self.batch.create(dict(self.batch_vals, name="Evening", code="EL-003",
                               instructor_ids=[Command.set(self.teacher.ids)]))
        self.begin()
        values = self.values(year_id=self.year.id, trade_id=self.trade.id)
        self.assertEqual([values[k] for k in ("students", "courses", "batches", "instructors", "labs", "live")],
                         [2, 1, 2, 2, 1, 1])
        for role in ("lab", "viewer", "coordinator", "instructor"):
            self.assertEqual(self.values(role, year_id=self.year.id)["live"], 1)
        self.assertEqual(self.values("second")["live"], 0)

    def test_t172_t173_dimensions(self):
        other_year = self.year.create({"name": "2028", "date_start": "2028-01-01", "date_end": "2028-12-31"})
        other_trade = self.trade.create({"name": "Plumbing"})
        self.assertEqual(self.values(year_id=self.year.id)["courses"], 1)
        self.assertEqual(self.values(year_id=other_year.id)["courses"], 0)
        self.assertEqual(self.values(trade_id=self.trade.id)["incomplete"], 2)
        self.assertEqual(self.values(trade_id=other_trade.id)["incomplete"], 0)
        both = self.dashboard().with_context(allowed_company_ids=[self.a.id, self.b.id])
        self.assertFalse(any(c["value"] for c in both.overview(company_id=self.b.id)["cards"]))
        with self.assertRaises(AccessError):
            both.overview(company_id=self.b.id, year_id=self.year.id)
        with self.assertRaises(AccessError):
            self.dashboard("viewer").overview(company_id=self.b.id)
        with self.assertRaises(AccessError):
            self.dashboard("instructor").overview(key="eligible")

    def test_t149_t176_billing(self):
        for name in ("INR", "JPY"):
            plan, _, bank = billing_fixture(self.env, name)
            plan.action_invoice()
            plan.invoice_id.action_post()
            register(plan, bank, 10000)
            dashboard = plan.env["golok.vti.dashboard"]
            cards = {c["key"]: c["value"] for c in dashboard.overview()["cards"]}
            self.assertEqual(cards["plans"], 1)
            for metric, amount in (("paid", 10000), ("due", 5000)):
                key = f"{metric}_{plan.currency_id.id}"
                self.assertEqual(cards[key], plan.currency_id.format(amount))
                action = dashboard.overview(key=key)
                self.assertEqual(plan.search(action["domain"]), plan)
                with self.assertRaises(AccessError):
                    self.dashboard("viewer").overview(key=key)
