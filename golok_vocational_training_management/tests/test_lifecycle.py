from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase

from .certificate_fixture import CertificateJourney, MODULE


class TestLifecycle(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.j = CertificateJourney(cls.env)
        cls.e = cls.j.e
        cls.view = cls.j.review(cls.e)
        cls.manager = cls.j.db["res.users"].create({
            "name": "Institute Manager", "login": "p11_manager", "company_id": cls.e.company_id.id,
            "company_ids": [Command.set(cls.e.company_id.ids)],
            "group_ids": [Command.set([cls.env.ref(MODULE + ".group_manager").id])],
        })
        cls.audit = cls.j.db["golok.vti.audit"].with_user(cls.manager)
        cls.j.train(cls.e, range(14))

    def issue(self):
        self.j.train(self.e, [14])
        self.j.complete(self.e)
        self.j.assess(self.e)
        self.payment = self.j.pay()
        action = self.view.action_issue_certificate()
        return self.view.env[action["res_model"]].browse(action["res_id"])

    def cancel(self, cert, reason="Wrong spelling"):
        target = cert.with_user(self.manager)
        action = target.action_cancel_dialog()
        target.env[action["res_model"]].with_context(**action["context"]).create({"reason": reason}).action_apply()

    def logs(self, event):
        return self.audit.search([("event", "=", event), ("enrollment_id", "=", self.e.id)])

    def activities(self, key):
        return self.e.activity_search([MODULE + ".activity_" + key])

    def test_t52_t53_t54_t96_t166_register(self):
        cert = self.issue()
        snapshot = (cert.name, cert.student_name, cert.issued_on, cert.qr_reference)
        with self.assertRaises(AccessError):
            cert.action_cancel_dialog()
        with self.assertRaises(ValidationError):
            self.cancel(cert, "  ")
        with self.assertRaises(ValidationError):
            cert.action_reissue()
        self.cancel(cert)
        self.assertEqual(cert.cancelled_by, self.manager)
        self.assertEqual(cert.cancel_reason, "Wrong spelling")
        self.assertTrue(cert.cancelled_at)
        self.assertEqual(snapshot, (cert.name, cert.student_name, cert.issued_on, cert.qr_reference))
        self.assertEqual(self.logs("cancelled").actor_id, self.manager)
        html, _ = cert.env["ir.actions.report"]._render_qweb_html(cert.action_print()["report_name"], cert.ids)
        self.assertIn(b"CANCELLED", html)
        with self.assertRaises(ValidationError):
            self.view.action_issue_certificate()
        replacement = cert.browse(cert.action_reissue()["res_id"])
        self.assertEqual(replacement.previous_id, cert)
        # T61: both historical and active rows remain searchable in the register.
        for state, expected in (("issued", replacement), ("cancelled", cert)):
            self.assertEqual(cert.search([("state", "=", state), ("enrollment_id", "=", self.e.id)]), expected)
            self.assertEqual(cert.search([("qr_reference", "=", expected.qr_reference)]), expected)
        self.assertNotEqual(replacement.name, cert.name)
        self.assertNotEqual(replacement.qr_reference, cert.qr_reference)
        self.assertEqual(self.logs("reissued").before, cert.name)
        self.assertEqual(self.logs("reissued").after, replacement.name)
        self.assertEqual(self.view.certificate_ids.filtered(lambda c: c.state == "issued"), replacement)
        with self.assertRaises(ValidationError):
            cert.action_reissue()

    def test_t64_t168_completed_attendance(self):
        cert = self.issue()
        line = self.e.attendance_ids.filtered(lambda a: a.kind == "additional")
        coordinator = self.j.users["coordinator"]
        line.with_user(coordinator)._correct("late", 180, "Left early")
        self.assertEqual((self.e.practical_done, cert.practical_minutes), (2340, 2400))
        entry = self.logs("attendance")
        self.assertEqual(entry.actor_id, coordinator)
        self.assertTrue(entry.create_date)
        self.assertIn("240", entry.before)
        self.assertIn("180", entry.after)
        self.assertIn("Left early", str(self.e.message_ids[0].body))
        with self.assertRaises(AccessError):
            entry.write({"reason": "Overwrite"})
        self.e._sync_reminders()
        self.assertEqual(len(self.activities("review")), 1)
        self.cancel(cert)
        with self.assertRaisesRegex(ValidationError, "60 minutes"):
            cert.action_reissue()
        line.with_user(coordinator)._correct("present", 240, "Verified log")
        self.e._sync_reminders()
        self.assertFalse(self.activities("review") or self.activities("hours"))
        self.assertTrue(cert.action_reissue()["res_id"])

    def test_t64_result_policy(self):
        cert = self.issue()
        row = self.e.assessment_ids.sorted("id")[0].with_user(self.j.users["coordinator"])
        old = row.approved_id
        action = row.action_correction()
        wizard = row.env[action["res_model"]].with_context(**action["context"]).create({"reason": "Transcription"})
        attempt = self.j.db["golok.vti.attempt"].browse(wizard.action_apply()["res_id"])
        teacher = attempt.with_user(self.j.users["instructor"])
        teacher.write({"score": 20})
        teacher.action_submit()
        self.assertEqual(row.approved_id, old)
        attempt.with_user(self.j.users["exam"]).action_approve()
        self.assertEqual(old.score, 72)
        self.assertEqual(self.e.result, "fail")
        self.assertEqual(cert.result, "pass")
        entry = self.logs("result")
        self.assertEqual(entry.actor_id, self.j.users["exam"])
        self.assertEqual(entry.reason, "Transcription")
        self.assertIn("72", entry.before)
        self.assertIn("20", entry.after)
        self.e._sync_reminders()
        self.assertTrue(self.activities("review"))
        institute = self.j.batch.institute_id.with_user(self.manager)
        institute.write({"minimum_attendance": 80})
        policy = self.audit.search([("institute_id", "=", institute.id), ("event", "=", "policy")], limit=1)
        self.assertIn("80", policy.after)
        self.assertEqual(policy.actor_id, self.manager)
        self.assertIn("minimum_attendance", str(institute.sudo().message_ids[0].body))

    def test_t65_repeated_scheduler(self):
        manual = self.e.activity_schedule(MODULE + ".activity_hours", user_id=self.manager.id,
                                          summary="Manual review", automated=False)
        for _ in range(2):
            self.e._cron_training_reminders()
        for key in ("hours", "results"):
            activity = self.activities(key)
            self.assertEqual(len(activity), 1)
            self.assertEqual(activity.user_id, self.j.users["coordinator"])
        self.issue()
        self.e._sync_reminders()
        self.assertFalse(self.activities("hours") or self.activities("results") or self.activities("review"))
        self.assertTrue(manual.exists())

    def test_t137_t138_t139_t141_t144_t187_scoped_records(self):
        cert = self.issue()
        company = self.e.company_id
        other = self.env["res.company"].create({"name": "Separate training company"})
        attempt = self.e.assessment_ids.sorted("id")[0].approved_id
        self.assertEqual(attempt.approved_by, self.j.users["exam"])
        self.assertEqual(attempt.state, "approved")
        accountant = self.j.plan.env.user
        with self.assertRaises(AccessError):
            attempt.with_user(accountant).write({"score": 99})
        with self.assertRaises(AccessError):
            attempt.with_user(accountant).action_approve()
        self.assertEqual(attempt.score, 72)
        self.assertEqual(self.view.clearance, "clear")
        self.assertNotIn("15000", str(self.view.read(["clearance", "blocking_reasons"])))
        report = self.j.plan.action_statement()["report_name"]
        certificate = cert.action_print()["report_name"]
        for role in ("lab", "admission", "viewer"):
            user = self.j.db["res.users"].create({
                "name": role, "login": "integrity_" + role, "company_id": company.id,
                "company_ids": [Command.set(company.ids)],
                "group_ids": [Command.set([self.env.ref(MODULE + ".group_" + role).id])],
            })
            with self.assertRaises(AccessError):
                self.j.plan.with_user(user).read(["due"])
            for ref, rows in ((report, self.j.plan), (certificate, cert)):
                with self.assertRaises(AccessError):
                    self.j.db["ir.actions.report"].with_user(user)._render_qweb_html(ref, rows.ids)
        for user in (self.manager, accountant, self.j.users["coordinator"], self.j.users["certificate"]):
            user.sudo().write({"company_ids": [Command.link(other.id)]})
        managed = cert.with_user(self.manager)
        cancel = managed.env["golok.vti.cancel.certificate"].create({
            "certificate_id": cert.id, "reason": "Company switch",
        })
        row = attempt.assessment_id.with_user(self.j.users["coordinator"])
        revise = row.env["golok.vti.result.correction"].create({
            "assessment_id": row.id, "previous_id": attempt.id, "reason": "Check score",
        })
        for wizard in (cancel, revise):
            restricted = wizard.with_context(allowed_company_ids=other.ids)
            with self.assertRaises(AccessError):
                restricted.read(["reason"])
            with self.assertRaises(AccessError):
                restricted.action_apply()
        for ref, rows in ((report, self.j.plan), (certificate, cert)):
            switched = rows.with_context(allowed_company_ids=other.ids)
            self.assertFalse(switched.search([("id", "in", rows.ids)]))
            with self.assertRaises(AccessError):
                switched.env["ir.actions.report"]._render_qweb_html(ref, rows.ids)
        self.assertEqual(cert.state, "issued")
        self.assertEqual(row.approved_id, attempt)

    def test_t178_reversal(self):
        cert = self.issue()
        reference = (cert.name, cert.clearance, cert.qr_reference, cert.issued_on)
        self.payment.sudo().action_draft()
        self.payment.sudo().action_cancel()
        for _ in range(2):
            self.e._sync_reminders()
        activity = self.activities("review")
        self.assertEqual(len(activity), 1)
        self.assertEqual(activity.user_id, cert.issuer_id)
        self.assertEqual(self.view.clearance, "due")
        self.assertEqual(cert.state, "issued")
        self.assertEqual(reference, (cert.name, cert.clearance, cert.qr_reference, cert.issued_on))
        self.cancel(cert)
        with self.assertRaisesRegex(ValidationError, "Fee clearance"):
            cert.action_reissue()

    def test_t161_transfer(self):
        source = self.j.batch
        target = source.create({
            "course_id": source.course_id.id, "name": "Evening", "capacity": 10,
            "date_start": source.date_start, "date_end": source.date_end, "year_id": source.year_id.id,
        })
        self.e._transfer(source, target, "Shift change")
        audit = self.logs("transfer")
        self.assertEqual((audit.before, audit.after, audit.reason), (source.code, target.code, "Shift change"))
        self.assertIn("Shift change", str(self.e.message_ids[0].body))
