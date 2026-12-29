from psycopg2.errors import UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, TransactionCase
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger
from odoo.tools.binary import BinaryBytes


MODULE = "golok_vocational_training_management"


class TestEnrollment(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.a, cls.b = cls.env["res.company"].create([{"name": "Admissions A"}, {"name": "Admissions B"}])
        cls.users = {}
        for role in ("admin", "admission", "coordinator", "viewer", "unassigned"):
            cls.users[role] = new_test_user(
                cls.env, login=f"vti_admit_{role}", context={"no_reset_password": True},
                groups=f"{MODULE}.group_{role}" if role != "unassigned" else "base.group_user",
                company_id=cls.a.id,
                company_ids=[Command.set((cls.a | cls.b).ids if role == "admin" else cls.a.ids)],
            )
        cls.admin = cls.users["admin"]
        cls.officer = cls.users["admission"]
        cls.ctx = cls.env(user=cls.admin, context={"allowed_company_ids": [cls.a.id, cls.b.id]})
        cls.office = cls.env(user=cls.officer, context={"allowed_company_ids": [cls.a.id]})
        cls.institute = cls.ctx["golok.vti.institute"].create({
            "name": "Training Institute", "minimum_attendance": 75, "require_fee_clearance": True,
        })
        cls.trade = cls.ctx["golok.vti.trade"].create({"name": "Electrician"})
        cls.course = cls.ctx["golok.vti.course"].create({
            "name": "Basic Electrical Training", "trade_id": cls.trade.id,
            "theory_minutes": 1200, "practical_minutes": 2400, "fee": 15000,
            "requirement_ids": [Command.create({"name": "Wiring", "kind": "practical"})],
            "curriculum_ids": [Command.create({"name": "Safety", "kind": "theory"})],
        })
        cls.year = cls.ctx["golok.vti.year"].create({
            "name": "2027", "date_start": "2027-01-01", "date_end": "2027-12-31",
        })
        cls.batch_vals = dict(course_id=cls.course.id, year_id=cls.year.id, capacity=30,
                              date_start="2027-01-10", date_end="2027-06-30")
        cls.source, cls.target = cls.ctx["golok.vti.batch"].create([
            dict(cls.batch_vals, name=name, code=name) for name in ("EL-001", "EL-002")
        ])
        cls.partner = cls.env["res.partner"].create({"name": "Rahul Patel"})
        cls.students = cls.office["golok.vti.student"]
        cls.student = cls.students.create({"partner_id": cls.partner.id})
        cls.enrollments = cls.office["golok.vti.enrollment"]
        cls.wizards = cls.ctx["golok.vti.transfer.wizard"]

    def draft(self, student=None, batch=None):
        return self.enrollments.create({
            "student_id": (student or self.student).id, "batch_id": (batch or self.source).id,
        })

    def wizard(self, enrollment, destination, reason="Requested change"):
        return self.wizards.create({
            "enrollment_id": enrollment.id, "source_id": enrollment.batch_id.id,
            "destination_id": destination.id, "reason": reason,
        })

    def test_t06_student(self):
        self.assertEqual(self.student.name, "Rahul Patel")
        self.assertEqual(self.student.partner_id, self.partner)
        self.assertTrue(self.student.code.startswith(f"{self.a.id}-STU-"))
        partner = self.env["res.partner"].create({"name": "Another Student"})
        with Form(self.students) as form:
            form.partner_id = partner
        self.assertNotEqual(form.record.code, self.student.code)
        with self.assertRaises(UniqueViolation), mute_logger("odoo.sql_db"):
            self.students.create({"partner_id": self.partner.id})
        with self.assertRaises(ValidationError):
            self.student.write({"code": "CHANGED"})
        with self.assertRaises(AccessError):
            self.student.unlink()

    def test_t07_protected_documents(self):
        payload = BinaryBytes(b"Student document", filename="record.txt")
        doc = self.office["golok.vti.document"].create({
            "name": "record.txt", "file": payload, "student_id": self.student.id,
        })
        self.env.flush_all()
        attachment = self.env["ir.attachment"].search([
            ("res_model", "=", doc._name), ("res_id", "=", doc.id), ("res_field", "=", "file"),
        ])
        attachment.ensure_one()
        self.assertFalse(attachment.public)
        self.assertEqual(attachment.with_user(self.officer).raw.content, payload.content)
        for role in ("coordinator", "viewer", "unassigned"):
            with self.assertRaises(AccessError):
                doc.with_user(self.users[role]).read(["file"])
            with self.assertRaises(AccessError):
                attachment.with_user(self.users[role]).read(["raw"])
        with self.assertRaises(AccessError):
            self.student.with_user(self.users["viewer"]).read(["document_ids"])

    def test_t08_confirm_and_release(self):
        with Form(self.enrollments) as form:
            form.student_id = self.student
            form.batch_id = self.source.with_env(self.office)
        enrollment = form.record
        self.assertEqual(enrollment.state, "draft")
        self.assertEqual(self.source.available_places, 30)
        enrollment.action_confirm()
        self.assertEqual(enrollment.confirmed_by, self.officer)
        self.assertEqual(self.source.occupied_places, 1)
        enrollment.action_start()
        self.assertEqual(self.source.available_places, 29)
        enrollment.action_cancel()
        self.assertEqual(self.source.available_places, 30)
        self.assertEqual(enrollment.state, "cancelled")

    def test_t09_admission_terms(self):
        enrollment = self.draft()
        self.course.write({"fee": 14500})
        enrollment.action_confirm()
        self.assertEqual(enrollment.fee, 14500)
        self.assertEqual(enrollment.currency_id, self.a.currency_id)
        self.assertEqual(enrollment.theory_minutes, 1200)
        self.assertTrue(enrollment.policy["require_practical_minutes"])
        self.assertTrue(enrollment.policy["require_approved_passes"])
        self.assertIn("Wiring", enrollment.terms_summary)
        self.assertIn("Safety", enrollment.terms_summary)
        self.institute.write({"minimum_attendance": 85, "require_fee_clearance": False})
        self.assertEqual(enrollment.policy["minimum_attendance"], 75)
        self.assertTrue(enrollment.policy["require_fee_clearance"])
        for key in ("fee", "policy", "requirements", "practical_minutes", "batch_id", "confirmed_by"):
            with self.assertRaises(AccessError):
                enrollment.with_user(self.admin).write({key: False})
        with self.assertRaises(AccessError):
            enrollment.with_user(self.users["coordinator"]).read(["fee"])

    def test_t10_scoped_history(self):
        enrollment = self.draft()
        enrollment.action_confirm()
        self.assertEqual(self.student.enrollment_count, 1)
        self.assertEqual(self.enrollments.search(self.student.action_enrollments()["domain"]), enrollment)
        self.assertEqual(self.enrollments.search(self.source.action_enrollments()["domain"]), enrollment)
        self.assertEqual(enrollment.history_ids.sorted("id").mapped("event"), ["created", "confirmed"])
        with self.assertRaises(AccessError):
            enrollment.history_ids.with_user(self.admin).write({"reason": "Rewrite"})
        with self.assertRaises(AccessError):
            self.student.with_user(self.users["unassigned"]).action_enrollments()
        self.student.action_archive()
        self.assertEqual(enrollment.student_id, self.student)
        with self.assertRaises(ValidationError):
            self.draft()

    def test_t15_t74_live_capacity(self):
        contacts = self.env["res.partner"].create([{"name": f"Applicant {n}"} for n in range(30)])
        students = self.students.create([{"partner_id": p.id} for p in contacts])
        for student in students[:24]:
            self.draft(student).action_confirm()
        self.assertEqual(self.source.available_places, 6)
        with self.assertRaises(ValidationError):
            self.source.write({"capacity": 23})
        for student in students[24:]:
            self.draft(student).action_confirm()
        extra = self.draft()
        with self.assertRaises(ValidationError):
            extra.action_confirm()
        self.assertEqual(extra.state, "draft")
        self.assertEqual(self.source.available_places, 0)
        self.assertEqual(self.source.occupied_places, 30)

    def test_t16_t162_transfer_history(self):
        enrollment = self.draft()
        enrollment.action_confirm()
        enrollment.action_start()
        before = (enrollment.id, enrollment.fee, enrollment.requirements, enrollment.confirmed_at)
        self.course.write({"fee": 20000, "practical_minutes": 3000})
        action = enrollment.with_user(self.admin).action_transfer()
        with Form(self.wizards.with_context(**action["context"])) as form:
            form.destination_id = self.target
            form.reason = "Evening batch"
        form.record.action_apply()
        self.assertEqual(enrollment.batch_id, self.target)
        self.assertEqual(enrollment.state, "in_progress")
        self.assertEqual(before, (enrollment.id, enrollment.fee, enrollment.requirements, enrollment.confirmed_at))
        self.assertEqual(self.source.available_places, 30)
        self.assertEqual(self.target.available_places, 29)
        event = enrollment.history_ids.sorted("id")[-1]
        self.assertEqual(event.event, "transferred")
        self.assertEqual(event.source_id, self.source)
        self.assertEqual(event.destination_id, self.target)
        self.assertEqual(event.actor_id, self.admin)
        self.assertTrue(event.event_at)
        self.assertEqual(event.reason, "Evening batch")
        with self.assertRaises(ValidationError):
            form.record.action_apply()

    def test_t70_state_permissions(self):
        with self.assertRaises(AccessError):
            self.enrollments.create(dict(student_id=self.student.id, batch_id=self.source.id, state="confirmed"))
        enrollment = self.enrollments.with_context(default_state="confirmed", default_fee=1).create({
            "student_id": self.student.id, "batch_id": self.source.id,
        })
        self.assertEqual(enrollment.state, "draft")
        self.assertFalse(enrollment.fee)
        with self.assertRaises(ValidationError):
            enrollment.action_start()
        with self.assertRaises(AccessError):
            enrollment.write({"state": "in_progress"})
        with self.assertRaises(AccessError):
            enrollment.with_user(self.users["viewer"]).action_confirm()
        enrollment.action_confirm()
        with self.assertRaises(ValidationError):
            enrollment.action_confirm()
        with self.assertRaises(AccessError):
            enrollment.action_transfer()
        with self.assertRaises(AccessError):
            self.wizard(enrollment, self.target).with_user(self.officer).action_apply()
        enrollment.action_cancel()
        with self.assertRaises(ValidationError):
            enrollment.action_start()

    def test_t75_wrong_course_and_full_batch(self):
        enrollment = self.draft()
        enrollment.action_confirm()
        other = self.course.create({"name": "Advanced", "trade_id": self.trade.id})
        invalid = self.source.create(dict(self.batch_vals, course_id=other.id, name="Wrong"))
        with self.assertRaises(ValidationError):
            self.wizard(enrollment, invalid).action_apply()
        with self.assertRaises(ValidationError):
            self.wizard(enrollment, self.target, "  ").action_apply()
        self.target.write({"capacity": 1})
        contact = self.env["res.partner"].create({"name": "Current occupant"})
        self.draft(self.students.create({"partner_id": contact.id}), self.target).action_confirm()
        with self.assertRaises(ValidationError):
            self.wizard(enrollment, self.target).action_apply()
        self.assertEqual(enrollment.batch_id, self.source)
        self.assertEqual(len(enrollment.history_ids), 2)

    def test_t163_archive(self):
        enrollment = self.draft()
        self.course.action_archive()
        with self.assertRaises(ValidationError):
            enrollment.action_confirm()
        with self.assertRaises(ValidationError):
            self.draft()
        self.course.action_unarchive()
        enrollment.action_confirm()
        self.course.action_archive()
        self.assertEqual(enrollment.course_title, "Basic Electrical Training")
        self.assertEqual(enrollment.practical_minutes, 2400)
        self.assertEqual(enrollment.course_id, self.course)

    def test_t164_t169_old_terms(self):
        enrollment = self.draft()
        enrollment.action_confirm()
        self.course.write({"fee": 23000, "practical_minutes": 3600})
        self.course.requirement_ids.write({"pass_marks": 60})
        self.env.flush_all()
        enrollment.invalidate_recordset()
        self.assertEqual(enrollment.practical_minutes, 2400)
        self.assertEqual(enrollment.requirements["assessments"][0][-1], 40)
        self.assertEqual(enrollment.fee, 15000)
        self.assertEqual(enrollment.requirements["practical_minutes"], 2400)

    def test_foreign_company(self):
        self.ctx["golok.vti.institute"].with_company(self.b).create({"name": "Other"})
        foreign = self.ctx["golok.vti.student"].with_company(self.b).create({"partner_id": self.partner.id})
        with self.assertRaises(AccessError):
            self.students.browse(foreign.id).read(["name"])
        with self.assertRaises(UserError):
            self.ctx["golok.vti.enrollment"].create({"student_id": foreign.id, "batch_id": self.source.id})
        with self.assertRaises(AccessError):
            foreign.with_env(self.office).action_enrollments()
        other_trade = self.trade.with_company(self.b).create({"name": "Foreign trade"})
        other_course = self.course.with_company(self.b).create({
            "name": "Foreign course", "trade_id": other_trade.id,
        })
        other_year = self.year.with_company(self.b).create({
            "name": "2027", "date_start": "2027-01-01", "date_end": "2027-12-31",
        })
        other_batch = self.source.with_company(self.b).create(dict(
            self.batch_vals, name="Foreign batch", course_id=other_course.id, year_id=other_year.id,
        ))
        enrollment = self.draft()
        enrollment.action_confirm()
        with self.assertRaises(ValidationError):
            self.wizard(enrollment, other_batch).action_apply()
        self.assertEqual(enrollment.batch_id, self.source)
        self.assertEqual(other_batch.available_places, 30)

    def test_single_active_enrollment_per_course(self):
        first = self.draft()
        second = self.draft(batch=self.target)
        first.action_confirm()
        with self.assertRaisesRegex(ValidationError, "active enrollment"):
            second.action_confirm()
        # Simulate a competing writer that passed the pre-check before the first commit.
        with self.assertRaises(UniqueViolation), mute_logger("odoo.sql_db"):
            self.env.cr.execute(
                "UPDATE golok_vti_enrollment SET state = 'confirmed' WHERE id = %s", [second.id],
            )
        self.assertEqual(self.target.occupied_places, 0)
        first.action_cancel()
        second.action_confirm()
        self.assertEqual(self.target.occupied_places, 1)

    def test_referenced_batch_and_history(self):
        enrollment = self.draft()
        enrollment.action_confirm()
        self.wizard(enrollment, self.target).action_apply()
        other = self.course.create({"name": "Alternate", "trade_id": self.trade.id})
        for batch in (self.source, self.target):
            with self.assertRaises(ValidationError):
                batch.write({"course_id": other.id})
            with self.assertRaises(AccessError):
                batch.unlink()
        self.source.action_archive()
        self.assertIn(self.source, enrollment.history_ids.mapped("source_id"))
        with self.assertRaises(AccessError):
            enrollment.history_ids.with_user(self.admin).unlink()
        with self.assertRaises(AccessError):
            enrollment.unlink()
