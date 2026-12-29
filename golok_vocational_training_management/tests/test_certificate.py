from lxml.html import fromstring
from psycopg2.errors import UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase
from odoo.tools import file_open, mute_logger
from odoo.tools.binary import BinaryBytes

from ..models.billing import Fee
from .billing_fixture import MODULE, register
from .certificate_fixture import CertificateJourney


class TestCertificate(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.j = CertificateJourney(cls.env)
        cls.e = cls.j.e
        cls.review = cls.j.review(cls.e)
        cls.plan = cls.j.plan
        cls.j.train(cls.e, range(14))

    def finish(self):
        self.j.train(self.e, [14])
        self.j.complete(self.e)

    def ready(self):
        self.finish()
        self.j.assess(self.e)
        self.j.pay()
        self.assertTrue(self.review.eligible, self.review.blocking_reasons)

    def blocked(self, text):
        self.assertFalse(self.review.eligible)
        self.assertIn(text, self.review.blocking_reasons)
        with self.assertRaisesRegex(ValidationError, text):
            self.review.action_issue_certificate()

    def issue(self, review):
        action = review.action_issue_certificate()
        return review.env[action["res_model"]].browse(action["res_id"])

    def test_t48_t91_t127_hours(self):
        self.assertEqual(self.e.practical_done, 2160)
        self.j.assess(self.e)
        self.j.pay()
        self.assertTrue(self.e.policy["require_practical_minutes"])
        with self.assertRaises(AccessError):
            self.e.write({"policy": {"require_practical_minutes": False}})
        self.blocked("240 minutes")
        self.j.train(self.e, [14])
        self.assertEqual(self.e.practical_done, 2400)
        self.blocked("completion has not been confirmed")

    def test_t49_t92_t128_results(self):
        self.finish()
        self.j.pay()
        self.assertTrue(self.e.policy["require_approved_passes"])
        with self.assertRaises(AccessError):
            self.e.write({"policy": {"require_approved_passes": False}})
        self.blocked("Approved passing")
        self.j.assess(self.e, (99, 99, 19))
        self.blocked("mandatory assessment has failed")

    def test_t93_fee_privacy(self):
        self.finish()
        self.j.assess(self.e)
        self.blocked("Fee clearance")
        self.j.pay(10000)
        self.assertEqual(self.plan.due, 5000)
        self.assertEqual(self.review.clearance, "due")
        self.blocked("Fee clearance")
        self.assertNotIn("5000", self.review.blocking_reasons)
        for field in ("fee", "fee_plan_ids", "fee_product_tmpl_id"):
            with self.assertRaises(AccessError):
                self.review.read([field])
        with self.assertRaises(AccessError):
            self.plan.with_user(self.j.users["certificate"]).read(["due"])
        view = self.review.env.ref(MODULE + ".view_eligibility_list")
        arch = self.review.get_view(view.id, "list")["arch"]
        self.assertIn("clearance", arch)
        self.assertNotIn('name="fee"', arch)
        self.assertEqual(self.review.candidate_name, "Rahul Patel")

    def test_t119_partial_invoice(self):
        self.finish()
        self.j.assess(self.e)
        # Simulate a migrated partial bill. Normal fee creation requires full coverage.
        inv = self.plan.env["account.move"].create({
            "move_type": "out_invoice", "partner_id": self.plan.partner_id.id,
            "invoice_date": self.plan.billing_date,
            "invoice_line_ids": [Command.create({"product_id": self.plan.product_id.id,
                                                  "price_unit": 10000, "quantity": 1})],
        })
        inv.action_post()
        super(Fee, self.plan.sudo()).write({"invoice_id": inv.id, "invoice_line_ids": [Command.set(inv.invoice_line_ids.ids)]})
        register(self.plan, self.j.bank, 10000)
        self.assertEqual((self.plan.paid, self.plan.residual, self.plan.unbilled), (10000, 0, 5000))
        self.blocked("Fee clearance")

    def test_t125_reversal(self):
        self.finish()
        self.j.assess(self.e)
        payment = self.j.pay()
        self.assertTrue(self.review.eligible)
        scope = [("id", "=", self.review.id)]
        self.assertEqual(self.review.search(scope + [("eligible", "=", True)]), self.review)
        payment.sudo().action_draft()
        payment.sudo().action_cancel()
        with self.assertRaisesRegex(ValidationError, "Fee clearance"):
            self.review.action_issue_certificate()
        self.assertFalse(self.review.eligible)
        self.assertEqual(self.review.search(scope + [("eligible", "=", False)]), self.review)
        self.assertFalse(self.review.search(scope + [("eligible", "=", True)]))

    def test_theory_and_attendance_policy(self):
        self.finish()
        self.j.batch.institute_id.write({"minimum_attendance": 100, "require_fee_clearance": False})
        other = self.j.start_another()
        self.j.train(other, range(5, 15), offset=20)
        review = self.j.review(other)
        self.assertIn("1200 minutes", review.blocking_reasons)
        self.j.train(other, range(5), offset=20)
        self.j.train(other, [15], offset=20)
        line = other.attendance_ids.filtered(lambda a: a.session_id.kind == "additional")[:1]
        line.with_user(self.j.users["coordinator"])._correct("absent", 0, "Absence confirmed")
        self.j.complete(other)
        self.j.assess(other)
        self.assertEqual(other.practical_done, 2400)
        self.assertFalse(review.eligible)
        with self.assertRaisesRegex(ValidationError, "Minimum attendance"):
            review.action_issue_certificate()

    def test_t50_t95_t167_issue(self):
        self.ready()
        dashboard = self.review.env["golok.vti.dashboard"]
        def indicators():
            return {c["key"]: c["value"] for c in dashboard.overview()["cards"]}
        self.assertEqual(indicators(), {"eligible": 1, "issued": 0})
        cert = self.issue(self.review)
        self.assertEqual(indicators(), {"eligible": 0, "issued": 1})
        self.assertEqual(cert.issuer_id.id, self.j.users["certificate"].id)
        self.assertTrue(cert.name.startswith(f"{self.e.company_id.id}-VTI-"))
        self.assertEqual((cert.theory_minutes, cert.practical_minutes, cert.percentage), (1200, 2400, 79.6))
        self.blocked("already been issued")
        self.assertEqual(self.review.certificate_ids, cert)
        self.assertEqual(cert.search_count([("enrollment_id", "=", self.e.id)]), 1)

    def test_t154_t155_roles(self):
        self.ready()
        for role in ("instructor", "coordinator", "exam"):
            with self.assertRaises(AccessError):
                self.e.with_user(self.j.users[role]).action_issue_certificate()
        cert = self.issue(self.review)
        with self.assertRaises(AccessError):
            cert.create({"name": "forged"})
        with self.assertRaises(AccessError):
            cert.write({"student_name": "changed"})
        with self.assertRaises(AccessError):
            cert.sudo().unlink()
        with self.assertRaises(AccessError):
            cert.with_user(self.j.users["instructor"]).action_print()

    def test_t51_t123_t131_snapshot(self):
        self.ready()
        with file_open("base/static/img/logo_sample.png", "rb") as stream:
            self.j.batch.institute_id.write({"certificate_logo": BinaryBytes(stream.read(), filename="test.png")})
        cert = self.issue(self.review)
        self.assertTrue(cert._has_logo())
        logo = cert.logo.content
        identity = (cert.name, cert.issued_on)
        report = cert.env["ir.actions.report"]
        ref = cert.action_print()["report_name"]

        def render():
            html, _ = report._render_qweb_html(ref, cert.ids)
            return fromstring(html).text_content()

        original = render()
        for text in ("Rahul Patel", "Electrical Training", "Electrician", "Golok Training Institute",
                     "Meera Shah", "Principal", "40 h", "20 h", "79.6%", cert.name):
            self.assertIn(text, original)
        self.e.student_id.partner_id.write({"name": "Changed learner"})
        self.e.course_id.write({"name": "Changed training"})
        self.e.course_id.trade_id.write({"name": "Changed trade"})
        self.j.batch.institute_id.write({"name": "Changed institute", "certificate_signatory": "Changed principal",
                                         "certificate_logo": False})
        self.env.invalidate_all()
        self.assertEqual(cert.logo.content, logo)
        self.assertEqual(render(), original)
        self.assertEqual(identity, (cert.name, cert.issued_on))

    def test_t94_t129_t130_t126_other_enrollment(self):
        self.ready()
        first = self.issue(self.review)
        self.j.batch.institute_id.write({"require_fee_clearance": False})
        self.e.course_id.write({"requirement_ids": [Command.create({
            "name": "Optional", "kind": "internal", "mandatory": False,
        })]})
        other = self.j.start_another()
        self.j.train(other, range(15), offset=20)
        self.j.complete(other)
        self.j.assess(other, (72, 85, 42, 0))
        self.assertFalse(other.assessment_ids.sorted("id")[-1].approved_id.passed)
        self.assertEqual(other.fee_plan_ids.due, 15000)
        review = self.j.review(other)
        self.assertEqual(review.clearance, "optional")
        self.assertTrue(review.eligible)
        with self.assertRaises(UniqueViolation), mute_logger("odoo.sql_db"), self.env.cr.savepoint():
            first.sudo().copy({"enrollment_id": other.id, "name": first.name})
        second = self.issue(review)
        self.assertNotEqual(first.name, second.name)
        self.assertEqual(first.student_code, second.student_code)
