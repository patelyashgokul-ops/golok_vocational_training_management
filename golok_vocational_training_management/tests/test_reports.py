from lxml.html import fromstring

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tools.safe_eval import safe_eval

from .billing_fixture import billing_fixture, register
from .test_attendance import AttendanceCase, MODULE


class TestReports(AttendanceCase):
    def source(self, name, role="coordinator"):
        user = self.users[role]
        action = self.env["ir.actions.actions"].with_user(user)._for_xml_id(f"{MODULE}.action_{name}")
        model = self.as_role(self.env[action["res_model"]], role)
        return model, safe_eval(action["domain"] or "[]")

    def test_t56_student_trade_batch(self):
        model, domain = self.source("academic_report")
        other = self._participants(1)
        target = self.batch.create(dict(self.batch_vals, code="EL-003", name="Weekend"))
        other._transfer(self.batch, target, "Later hours")
        filtered = domain + [("report_trade_id", "=", self.trade.id), ("batch_id", "=", self.batch.id)]
        self.assertEqual(model.search(filtered), self.one | self.two)
        self.assertEqual(model._read_group(filtered, ["report_trade_id", "batch_id"],
                                           ["__count", "practical_minutes:sum"]), [(self.trade, self.batch, 2, 4800)])
        self.assertEqual(model.search(filtered + [("student_id", "=", self.one.student_id.id)]), self.one)
        self.assertEqual(model.search(filtered + [("report_year_id", "=", self.year.id)]), self.one | self.two)

    def test_t57_t58_delivered(self):
        self.finish(0, kind="additional", enrollment_ids=[Command.set((self.one | self.two).ids)])
        self.finish(1, duration=120)
        self.book(kind="additional", planned_start=self.start.replace(day=4), planned_end=self.end.replace(day=4))
        self.draft(kind="additional")
        self.draft(kind="additional").action_cancel()
        sessions, domain = self.source("utilization")
        self.assertEqual(sessions._read_group(domain, ["instructor_id", "lab_id"],
                                              ["delivered_minutes:sum"]), [(self.teacher, self.lab, 360)])
        sessions, domain = self.source("makeup_report")
        self.assertEqual(sessions._read_group(domain, [], ["planned_minutes:sum", "delivered_minutes:sum"]),
                         [(360, 240)])
        lines, domain = self.source("attendance_report")
        self.assertEqual(lines._read_group(domain, [], ["credited_minutes:sum"]), [(600,)])
        self.assertEqual((self.one.practical_done, self.one.practical_remaining), (360, 2040))

    def test_t66_t152_t175_drilldown(self):
        for role, expected in (("admin", self.teacher | self.second), ("instructor", self.teacher)):
            batch = self.as_role(self.batch, role)
            action = batch.action_instructors()
            self.assertEqual(batch.env[action["res_model"]].search(action["domain"]), expected)
            self.assertEqual(batch.instructor_count, len(expected))
        for role, resource in (("instructor", self.teacher), ("lab", self.lab), ("viewer", self.lab)):
            self.assertEqual(self.as_role(resource, role).delivered_count, 0)
        lesson = self.finish(0)
        self.book(planned_start=self.start.replace(day=5), planned_end=self.end.replace(day=5))
        for role, resource in (("instructor", self.teacher), ("lab", self.lab), ("viewer", self.lab)):
            scoped = self.as_role(resource, role)
            action = scoped.action_delivered()
            rows = scoped.env[action["res_model"]].search(action["domain"])
            self.assertEqual(rows, lesson)
            self.assertEqual(scoped.delivered_count, len(rows))
        with self.assertRaises(AccessError):
            self.as_role(self.teacher, "second").action_delivered()

    def test_t143_scoped_export(self):
        teacher = self.users["instructor"]
        teacher.write({"group_ids": [Command.link(self.env.ref("base.group_allow_export").id)]})
        visible = self.finish(0)
        hidden = self.book(name="Hidden session", instructor_id=self.second.id,
                           planned_start=self.start.replace(day=4), planned_end=self.end.replace(day=4))
        model = self.as_role(self.sessions, "instructor")
        self.assertEqual(model.search([]).export_data(["name"])["datas"], [[visible.name]])
        with self.assertRaises(AccessError):
            model.browse(hidden.id).export_data(["name"])
        with self.assertRaises(AccessError):
            model.browse(visible.id).export_data(["student_ids/name"])

    def test_t144_t177_progress(self):
        self.finish(0)
        name = "Rahul " + "Very Long Student Name " * 8 + "Patel"
        self.one.student_id.partner_id.sudo().write({"name": name})
        coordinator = self.as_role(self.one, "coordinator")
        ref = coordinator.action_print_progress()["report_name"]
        report = coordinator.env["ir.actions.report"]
        html, _ = report._render_qweb_html(ref, coordinator.ids)
        text = fromstring(html).text_content()
        for item in (name, "40:00", "4:00", "36:00", "Wiring practice"):
            self.assertIn(item, text)
        for role in ("second", "unassigned"):
            with self.assertRaises(AccessError):
                self.as_role(report, role)._render_qweb_html(ref, coordinator.ids)

    def test_t59_currency_totals(self):
        first, _, bank = billing_fixture(self.env, "INR")
        second, _, _ = billing_fixture(self.env, "JPY")
        first.action_invoice()
        first.invoice_id.action_post()
        register(first, bank, 10000)
        plans = self.env["golok.vti.fee"].browse([first.id, second.id])
        by_currency = {cur.name: values for cur, values in plans._currency_totals()}
        self.assertEqual((by_currency["INR"]["paid"], by_currency["INR"]["due"]), (10000, 5000))
        self.assertEqual((by_currency["JPY"]["unbilled"], by_currency["JPY"]["due"]), (15000, 15000))
        with self.assertRaises(AccessError):
            plans.with_env(first.env)._currency_totals()
        ref = first.action_fee_summary()["report_name"]
        with self.assertRaises(AccessError):
            self.as_role(self.env["ir.actions.report"], "viewer")._render_qweb_html(ref, plans.ids)
        html, _ = self.env["ir.actions.report"]._render_qweb_html(ref, plans.ids)
        self.assertIn(b"JPY", html)
        self.assertIn(b"INR", html)

    def test_t60_filters(self):
        model, domain = self.source("results_report")
        self.assertEqual(model.search(domain + [("result", "=", "pending")]), self.one | self.two)
        self.assertFalse(model.search(domain + [("result", "=", "pass")]))
        self.assertFalse(self.as_role(model, "admin").search(domain + [("eligible", "=", True)]))
