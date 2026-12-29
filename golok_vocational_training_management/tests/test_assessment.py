from lxml.html import fromstring

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form
from odoo.tests.common import new_test_user

from .test_attendance import AttendanceCase, MODULE


class TestAssessment(AttendanceCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users["exam"] = new_test_user(
            cls.env, login="vt_assessment_officer", context={"no_reset_password": True},
            groups=f"{MODULE}.group_exam", company_id=cls.a.id, company_ids=[Command.set(cls.a.ids)],
        )
        cls.course.write({"requirement_ids": [
            Command.create({"name": kind.title(), "kind": kind, "max_marks": maximum, "pass_marks": cutoff})
            for kind, maximum, cutoff in [("theory", 100, 40), ("practical", 100, 40), ("internal", 50, 20)]
        ]})
        cls.one = cls._participants(1)
        cls.one.action_start()
        cls.learner = cls.one.with_env(cls.sessions.env)
        cls.learner.action_prepare_assessments()
        cls.rows = cls.learner.assessment_ids.sorted("id")
        cls.rows.write({"instructor_id": cls.teacher.id})

    def attempt(self, i=0, score=72):
        action = self.rows[i].action_attempt()
        attempt = self.as_role(self.env[action["res_model"]].browse(action["res_id"]), "instructor")
        attempt.write({"score": score})
        return attempt

    def approve(self, i, score):
        attempt = self.attempt(i, score)
        attempt.action_submit()
        self.as_role(attempt, "exam").action_approve()
        return attempt

    def test_t35_t85_snapshot(self):
        attempt = self.approve(0, 42)
        self.course.requirement_ids[0].write({"max_marks": 120, "pass_marks": 80})
        self.assertEqual((attempt.max_marks, attempt.pass_marks), (100, 40))
        self.assertTrue(attempt.passed)
        with self.assertRaises(AccessError):
            self.rows[0].write({"pass_marks": 0})
        with self.assertRaises(ValidationError):
            self.learner.action_prepare_assessments()

    def test_t36_t86_bounds(self):
        attempt = self.attempt(score=0)
        for bad in (-1, 101, float("nan"), float("inf")):
            with self.assertRaises(ValidationError):
                attempt.write({"score": bad})
        attempt.action_submit()
        self.as_role(attempt, "exam").action_approve()
        self.assertFalse(attempt.passed)
        self.assertEqual(self.learner.result, "fail")

    def test_t37_required(self):
        for i, score in enumerate([100, 100, 19]):
            self.approve(i, score)
        self.assertEqual(self.learner.percentage, 87.6)
        self.assertEqual(self.learner.result, "fail")

    def test_t38_t87_review(self):
        self.approve(0, 72)
        self.approve(1, 85)
        attempt = self.attempt(2, 45)
        self.assertEqual(self.learner.result, "pending")
        attempt.action_submit()
        self.assertEqual(self.learner.result, "pending")
        officer = self.as_role(attempt, "exam")
        officer.action_return()
        self.assertEqual(attempt.state, "returned")
        with Form(attempt) as form:
            form.score = 42
        attempt.action_submit()
        officer.action_approve()
        self.assertEqual(self.learner.result, "pass")
        self.assertEqual(self.learner.marks, 199)
        # T60: the same report filter changes after approval.
        self.assertEqual(self.learner.search([("result", "=", "pass")]), self.learner)
        self.assertNotIn(self.learner, self.learner.search([("result", "=", "pending")]))

    def test_t39_lineage(self):
        first = self.approve(0, 18)
        self.approve(1, 85)
        self.approve(2, 42)
        retry = self.attempt(0, 72)
        retry.action_submit()
        self.assertEqual(self.learner.result, "fail")
        self.assertEqual(self.learner.marks, 145)
        self.as_role(retry, "exam").action_approve()
        self.assertEqual(self.rows[0].approved_id.previous_id.id, first.id)
        self.assertEqual((first.score, first.state), (18, "approved"))
        self.assertEqual((self.learner.marks, self.learner.result), (199, "pass"))
        with self.assertRaises(ValidationError):
            self.rows[0].action_attempt()

    def test_t40_marksheet(self):
        for i, score in enumerate([72, 85, 42]):
            self.approve(i, score)
        self.assertEqual((self.learner.marks, self.learner.maximum, self.learner.percentage), (199, 250, 79.6))
        self.assertEqual(self.learner.result, "pass")
        report = self.learner.env["ir.actions.report"]
        action = self.learner.action_marksheet()
        self.assertEqual(action["report_type"], "qweb-pdf")
        ref = action["report_name"]
        html, _ = report._render_qweb_html(ref, self.learner.ids)
        content = fromstring(html).text_content()
        for value in ("199/250", "79.6%", "Pass"):
            self.assertIn(value, content)
        # Exercise the direct report route's permission check too. The external
        # PDF test runs with a live asset server outside the test transaction.
        with self.assertRaises(AccessError):
            self.as_role(report, "instructor")._render_qweb_html(ref, self.learner.ids)

    def test_t88_protection(self):
        attempt = self.attempt()
        with self.assertRaises(AccessError):
            self.as_role(attempt, "second").write({"score": 91})
        with self.assertRaises(AccessError):
            self.as_role(attempt, "exam").write({"score": 91})
        with self.assertRaises(ValidationError):
            self.rows[0].action_attempt()
        attempt.action_submit()
        for role in ("instructor", "coordinator", "viewer"):
            with self.assertRaises(AccessError):
                self.as_role(attempt, role).action_approve()
        self.as_role(attempt, "exam").action_approve()
        for role in ("instructor", "exam", "admin"):
            record = self.as_role(attempt, role)
            for vals in ({"score": 91}, {"state": "draft"}):
                with self.assertRaises(AccessError):
                    record.write(vals)
            with self.assertRaises(AccessError):
                record.unlink()
        self.assertEqual(attempt.score, 72)

    def test_t165_transfer(self):
        attempt = self.approve(0, 32)
        target = self.batch.create(dict(self.batch_vals, name="Evening", code="EL-002",
                                        instructor_ids=[Command.set(self.second.ids)]))
        self.one._transfer(self.batch, target, "Work shift")
        row = self.rows[0]
        self.assertEqual(row.approved_id.batch_id, self.batch)
        self.assertEqual(attempt.score, 32)
        with self.assertRaises(ValidationError):
            row.action_attempt()
        row.write({"instructor_id": self.second.id})
        action = row.action_attempt()
        retry = row.attempt_ids.filtered(lambda a: a.id == action["res_id"])
        self.assertEqual(retry.batch_id, target)
        self.assertEqual(retry.previous_id.id, attempt.id)
        self.assertEqual(row.approved_id.batch_id, self.batch)

    def test_t17_training_and_batch(self):
        with self.assertRaises(AccessError):
            self.as_role(self.one, "viewer").action_complete_training()
        for day in range(10):
            self.finish(day)
        with self.assertRaises(ValidationError):
            self.learner.action_complete_training()
        for day in range(10, 15):
            self.finish(day, kind="theory", lab_id=False)
        self.learner.action_complete_training()
        self.assertEqual(self.one.state, "completed")
        self.assertEqual(self.one.history_ids[0].event, "completed")
        self.assertEqual(self.learner.result, "pending")
        batch = self.as_role(self.batch, "coordinator")
        action = batch.action_complete_batch()
        unfinished = self.learner.search(action["domain"])
        self.assertIn(self.two, unfinished)
        self.assertNotIn(self.one, unfinished)
        self.assertEqual(batch.unfinished_count, len(unfinished))
        self.assertEqual(self.two.state, "confirmed")
        with self.assertRaises(ValidationError):
            self.batch._reserve_place()
        self.learner.attendance_ids.filtered(lambda line: line.kind == "theory")[0]._correct(
            "absent", 0, "Late correction")
        self.assertEqual(self.learner.theory_done, 960)
        self.assertFalse(self.one.eligible)
