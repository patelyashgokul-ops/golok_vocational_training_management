"""Shared acceptance checks. The caller owns the transaction and rolls it back."""
from odoo.exceptions import ValidationError

MODULE = "golok_vocational_training_management"


class SkillCraftJourney:
    def __init__(self, env, case, report=lambda *args: None):
        self.case = case
        self.report = report
        company = env.ref(MODULE + ".skillcraft_company")
        self.company = company
        self.db = env(context={"allowed_company_ids": company.ids, "tz": "Asia/Kolkata", "lang": "en_US"})
        self.scope = [("company_id", "=", company.id)]
        self.coord = self.role("coordinator")
        self.rahul = self.learner("Rahul Patel")
        self.mira = self.learner("Mira Shah")
        self.lab = self.coord["golok.vti.lab"].search(self.scope + [("name", "=", "Electrician Lab")])
        self.lab.ensure_one()

    def role(self, alias):
        user = self.db["res.users"].search([("login", "=", f"skillcraft.{alias}@example.invalid")])
        user.ensure_one()
        self.case.assertEqual(user.company_ids, self.company)
        result = self.db(user=user)
        self.case.assertFalse(result.su)
        return result

    def learner(self, name):
        record = self.coord["golok.vti.enrollment"].search(self.scope + [("student_id.name", "=", name)])
        record.ensure_one()
        return record

    def plan(self, learner):
        plan = self.role("accountant")["golok.vti.fee"].search(self.scope + [("reference", "=", learner.name)])
        plan.ensure_one()
        self.case.assertEqual(plan.invoice_id.state, "posted")
        self.case.assertEqual(plan.currency_id.name, "INR")
        return plan

    def baseline(self):
        check = self.case.assertEqual
        check(self.company.currency_id.name, "INR")
        check(set(self.coord["golok.vti.trade"].search(self.scope).mapped("name")),
              {"Electrician", "Fitter", "Welder", "Computer", "Automobile"})
        for model, count in (("course", 5), ("instructor", 6), ("lab", 5), ("batch", 6)):
            check(self.coord["golok.vti." + model].search_count(self.scope), count)
        e = self.rahul
        check((e.course_title, e.batch_id.code, e.state), ("Basic Electrical Training", "EL-001", "in_progress"))
        check((e.practical_minutes, e.practical_done, e.practical_remaining), (2400, 2160, 240))
        check((e.theory_minutes, e.theory_done, e.result), (1200, 1200, "pending"))
        check(len(e.assessment_ids), 3)
        self.case.assertFalse(e.assessment_ids.approved_id)
        lines = e.attendance_ids
        check(len(lines), 14)
        check(len(lines.session_id), 14)
        check(len(lines.filtered(lambda l: l.session_id.kind == "practical")), 9)
        for line in lines:
            check((line.state, line.status, line.credited_minutes, line.actual_minutes),
                  ("completed", "present", 240, 240))
        plan = self.plan(e)
        check((plan.paid, plan.due), (15000, 0))
        review = e.with_env(self.role("certificate"))
        check(review.clearance, "clear")
        self.case.assertFalse(review.eligible or review.certificate_ids)
        self.report("T68 PASS", e.name, "9 practical sessions, 36/40 h, theory 20/20 h, INR 15000 paid, pending")

    def schedule(self, learner, alias):
        action = learner.action_additional()
        wizard = self.coord[action["res_model"]].with_context(**action["context"])
        teacher = self.coord["golok.vti.instructor"].search(
            self.scope + [("user_id", "=", self.role(alias).uid)])
        teacher.ensure_one()
        result = wizard.create({
            "instructor_id": teacher.id, "lab_id": self.lab.id,
            "planned_start": "2026-07-27 04:00:00", "planned_end": "2026-07-27 08:00:00",
        }).action_schedule()
        return self.coord[result["res_model"]].browse(result["res_id"])

    def transfer(self):
        e = self.mira
        admin = self.role("admin")
        old = e.batch_id
        target = admin["golok.vti.batch"].search(self.scope + [("code", "=", "EL-002")])
        target.ensure_one()
        check = self.case.assertEqual
        check(old.course_id, target.course_id)
        plan = self.plan(e)
        prior = e.assessment_ids.approved_id
        prior.ensure_one()
        ids = (plan.id, plan.invoice_id.id, prior.id, set(e.attendance_ids.ids))
        check((e.practical_done, plan.paid, plan.due, prior.score), (2160, 10000, 5000, 72))
        action = e.with_env(admin).action_transfer()
        admin[action["res_model"]].with_context(**action["context"]).create({
            "destination_id": target.id, "reason": "Evening shift requested",
        }).action_apply()
        self.db.flush_all()
        self.db.invalidate_all()
        check(e.batch_id, target)
        plan = self.plan(e)
        check((plan.id, plan.invoice_id.id, e.assessment_ids.approved_id.id, set(e.attendance_ids.ids)), ids)
        check((e.practical_done, plan.paid, plan.due, e.assessment_ids.approved_id.score), (2160, 10000, 5000, 72))
        check(e.attendance_ids.session_id.batch_id, old)
        check(self.rahul.batch_id, old)
        self.report("Transfer PASS", e.name, old.code, target.code, "36 h, INR 10000 paid, 5000 due, score 72")

    def complete(self):
        e = self.rahul
        review = e.with_env(self.role("certificate"))
        session = self.schedule(e, "el")
        self.case.assertEqual((session.state, e.practical_done), ("scheduled", 2160))
        self.report("Scheduled", session.id, "36 h, no credit")
        with self.case.assertRaisesRegex(ValidationError, "facility"):
            self.schedule(self.mira, "evening")
        self.report("Overlap PASS, different instructor and student, same lab")
        taught = session.with_env(self.role("el"))
        taught.write({"actual_start": session.planned_start})
        taught.action_start()
        taught.write({"actual_end": session.planned_end})
        taught.attendance_ids.write({"status": "present", "minutes": 240})
        self.case.assertEqual(e.practical_done, 2160)
        taught.action_complete()
        self.case.assertEqual((e.practical_done, e.practical_remaining), (2400, 0))
        e.action_complete_training()
        self.case.assertEqual(e.state, "completed")
        self.case.assertFalse(review.eligible)
        with self.case.assertRaises(ValidationError):
            review.action_issue_certificate()
        self.report("Completion PASS, 40 h, pending results block issuance")
        examiner = self.role("exam")
        for row in e.assessment_ids.sorted("id"):
            action = row.action_attempt()
            entry = taught.env[action["res_model"]].browse(action["res_id"])
            entry.write({"score": {"theory": 72, "practical": 85, "internal": 42}[row.kind]})
            entry.action_submit()
            self.case.assertFalse(review.eligible)
            entry.with_env(examiner).action_approve()
        self.case.assertEqual((e.result, e.marks, e.maximum, e.percentage), ("pass", 199, 250, 79.6))
        self.case.assertTrue(review.eligible, review.blocking_reasons)
        action = review.action_issue_certificate()
        cert = review.env[action["res_model"]].browse(action["res_id"])
        with self.case.assertRaisesRegex(ValidationError, "already"):
            review.action_issue_certificate()
        self.case.assertEqual(review.certificate_ids, cert)
        self.case.assertEqual(cert.state, "issued")
        self.case.assertTrue(cert.qr_image)
        self.report("T180 PASS", cert.name, "199/250, approved, one issued, duplicate denied", cert.qr_reference)
        return cert
