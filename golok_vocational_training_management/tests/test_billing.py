from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, TransactionCase

from .billing_fixture import MODULE, apply_credit, billing_fixture, register


class TestBilling(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plan, cls.enrollment, cls.bank = billing_fixture(cls.env)
        cls.company = cls.plan.company_id
        cls.course = cls.enrollment.course_id

    def invoice(self, post=True):
        action = self.plan.action_invoice()
        self.assertEqual(action["res_id"], self.plan.invoice_id.id)
        if post:
            self.plan.invoice_id.action_post()
        return self.plan.invoice_id

    def test_t41_t42_t164_agreement(self):
        self.assertEqual(self.plan.currency_id.name, "INR")
        self.assertEqual([v for _, v in self.plan.components], [2000, 12000, 1000])
        self.assertEqual(self.plan.agreed, 15000)
        self.assertEqual([amount for _, amount in self.plan._installments()], [5000] * 3)
        self.course.write({"fee": 17000})
        self.course.fee_component_ids[0].write({"amount": 4000})
        self.assertEqual(self.plan.components[0][1], 2000)
        self.assertEqual(self.plan.base_fee, 15000)
        self.invoice()
        self.assertEqual(sorted(self.plan._receivables().mapped("amount_currency")), [5000] * 3)

    def test_t43_t115_link(self):
        inv = self.invoice(False)
        self.assertEqual(self.invoice(False), inv)
        self.assertEqual(inv.move_type, "out_invoice")
        self.assertEqual(inv.invoice_line_ids, self.plan.invoice_line_ids)
        self.assertEqual(inv.invoice_line_ids.mapped("price_total"), [2000, 12000, 1000])
        with self.assertRaises(AccessError):
            self.plan.write({"invoice_id": False})
        with self.assertRaises(ValidationError):
            self.plan.write({"discount": 500})
        inv.invoice_line_ids[0].write({"price_unit": 3000})
        with self.assertRaises(ValidationError):
            inv.action_post()

    def test_t44_t45_t121_native(self):
        inv = self.invoice()
        payment = register(self.plan, self.bank, 10000)
        self.assertEqual(self.plan.payment_ids, payment)
        self.assertEqual((self.plan.paid, self.plan.residual), (10000, 5000))
        credit = apply_credit(self.plan)
        self.assertEqual(credit.move_type, "out_refund")
        self.assertEqual(credit.reversed_entry_id, inv)
        self.assertIn(credit, self.plan.refund_ids)
        self.assertEqual((self.plan.paid, self.plan.credited, self.plan.reconciled), (10000, 2000, 12000))
        self.assertEqual((self.plan.due, inv.amount_residual), (3000, 3000))

    def test_t46_t117_unbilled(self):
        self.assertEqual((self.plan.unbilled, self.plan.residual), (15000, 0))
        inv = self.invoice(False)
        self.assertEqual(inv.state, "draft")
        self.assertEqual((self.plan.paid, self.plan.reconciled, self.plan.due), (0, 0, 15000))
        self.assertEqual((self.plan.unbilled, self.plan.residual), (15000, 0))
        inv.action_post()
        self.assertEqual((self.plan.unbilled, self.plan.residual), (0, 15000))

    def test_t47_statement_receipt(self):
        with self.assertRaises(ValidationError):
            self.plan.action_receipts()
        self.invoice()
        payment = register(self.plan, self.bank, 10000)
        action = self.plan.action_receipts()
        self.assertEqual(action["report_name"], self.env.ref("account.action_report_payment_receipt").report_name)
        self.assertEqual(action["context"]["active_ids"], payment.ids)
        ref = self.plan.action_statement()["report_name"]
        html, _ = self.plan.env["ir.actions.report"]._render_qweb_html(ref, self.plan.ids)
        for value in (self.plan.reference, "Rahul Patel", "Admission", "Posted residual", "5,000.00"):
            self.assertIn(value.encode(), html)
        with Form(self.plan) as form:
            self.assertEqual(form.agreed, 15000)

    def test_t89_t90_adjustments(self):
        self.plan.write({"discount": 1000})
        self.assertEqual(self.plan.agreed, 14000)
        self.plan.write({"discount": 0, "charge": 500})
        self.assertEqual(self.plan.agreed, 15500)
        with self.assertRaises(ValidationError):
            self.plan.write({"discount": -1})
        self.assertEqual(self.invoice().amount_total, 15500)

    def test_discount_invoice(self):
        self.plan.write({"discount": 1000})
        inv = self.invoice()
        self.assertEqual(inv.amount_total, 14000)
        self.assertEqual(self.plan.residual, 14000)
        self.assertEqual(sorted(self.plan._receivables().mapped("amount_currency")), [4000, 5000, 5000])

    def test_t118_reversal(self):
        self.invoice()
        payment = register(self.plan, self.bank, 10000)
        self.assertEqual(self.plan.residual, 5000)
        payment.sudo().action_draft()
        payment.sudo().action_cancel()
        self.assertEqual((self.plan.paid, self.plan.due), (0, 15000))
        self.assertFalse(self.plan.payment_ids)
        with self.assertRaises(ValidationError):
            self.plan.action_receipts()

    def test_t120_currency(self):
        self.plan.write({"charge": 0.016})
        self.invoice()
        self.assertEqual(self.plan.residual, 15000.02)
        other, _, bank = billing_fixture(self.env, "JPY")
        other.write({"charge": 0.6})
        other.action_invoice()
        other.invoice_id.action_post()
        register(other, bank, 10000)
        self.assertEqual(other.currency_id.name, "JPY")
        self.assertEqual(other.residual, 5001)

    def test_t122_company(self):
        other = self.env["res.company"].with_context(install_demo=True).create({"name": "Unrelated Institute"})
        term = self.env["account.payment.term"].create({"name": "Other", "company_id": other.id})
        with self.assertRaises(UserError):
            self.plan.sudo().write({"payment_term_id": term.id})
        inv = self.invoice(False)
        self.assertEqual(inv.company_id, self.company)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            inv.sudo().write({"company_id": other.id})
            self.plan.sudo()._verify_invoice()
        with self.assertRaises(AccessError):
            self.plan.write({"company_id": other.id})

    def test_t151_roles(self):
        for group in (MODULE + ".group_accountant", "account.group_account_invoice"):
            user = self.enrollment.env["res.users"].create({
                "name": group, "login": "vti_test_" + group, "company_id": self.company.id,
                "company_ids": [Command.set(self.company.ids)],
                "group_ids": [Command.set([self.env.ref(group).id])],
            })
            restricted = self.plan.with_user(user)
            with self.assertRaises(AccessError):
                restricted.action_invoice()
            with self.assertRaises(AccessError):
                restricted.read(["agreed"])
        self.assertFalse(self.plan.invoice_id)

    def test_t159_transfer(self):
        inv = self.invoice()
        register(self.plan, self.bank, 10000)
        batch = self.enrollment.batch_id
        new = batch.create({"name": "Evening", "course_id": self.course.id, "capacity": 3,
                            "year_id": batch.year_id.id, "date_start": batch.date_start, "date_end": batch.date_end})
        self.enrollment._transfer(batch, new, "Evening class")
        self.assertEqual(self.plan.invoice_id, inv)
        self.assertEqual((self.plan.paid, self.plan.due), (10000, 5000))
