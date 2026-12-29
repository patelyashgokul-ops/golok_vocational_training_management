from datetime import timedelta

from psycopg2.errors import UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form
from odoo.tools import mute_logger

from .test_scheduling import MODULE, SchedulingCase


class AttendanceCase(SchedulingCase):
    def begin(self, day=0, duration=240, **values):
        start = self.start + timedelta(days=day)
        session = self.book(planned_start=start, planned_end=start + timedelta(minutes=duration), **values)
        teacher = self.as_role(session, "instructor")
        teacher.write({"actual_start": start})
        teacher.action_start()
        teacher.write({"actual_end": session.planned_end})
        return teacher

    def finish(self, day=0, duration=240, **values):
        session = self.begin(day, duration, **values)
        session.attendance_ids.write({"status": "present", "minutes": duration})
        session.action_complete()
        return session

    def makeup(self, start, enrollments):
        action = enrollments.with_env(self.sessions.env).action_additional()
        model = self.sessions.env[action["res_model"]].with_context(**action["context"])
        with Form(model) as form:
            form.instructor_id = self.teacher.with_env(self.sessions.env)
            form.lab_id = self.lab.with_env(self.sessions.env)
            form.planned_start = start
            form.planned_end = start + timedelta(hours=4)
        return form.record


class TestAttendance(AttendanceCase):
    def test_t20_teaching_load(self):
        students = self._participants(20)
        session = self.finish(enrollment_ids=[Command.set(students.ids)])
        self.assertEqual(len(session.attendance_ids), 20)
        self.assertEqual(self.teacher.teaching_minutes, 240)
        self.assertEqual(self.teacher.teaching_hours, 4)
        self.assertEqual(sum(students.mapped("practical_done")), 4800)

    def test_t27_t104_required_times_and_roster(self):
        session = self.as_role(self.book(enrollment_ids=[Command.set((self.one | self.two).ids)]), "instructor")
        with self.assertRaises(ValidationError):
            session.action_start()
        session.write({"actual_start": self.start})
        session.action_start()
        with self.assertRaises(ValidationError):
            session.action_complete()
        session.write({"actual_end": self.end})
        session.attendance_ids[0].write({"status": "present", "minutes": 120})
        with self.assertRaises(ValidationError):
            session.action_complete()
        self.assertEqual(session.state, "in_progress")
        self.assertEqual(self.one.practical_done, 0)
        session.attendance_ids[1].write({"status": "absent"})
        session.action_complete()

    def test_t29_t79_unique_assigned(self):
        session = self.begin()
        session.action_attendance()
        self.assertEqual(len(session.attendance_ids), 1)
        self.assertEqual(session.attendance_ids.student_code, self.one.student_id.code)
        model = self.env["golok.vti.attendance"]
        vals = {"session_id": session.id, "enrollment_id": self.one.id, "student_id": self.one.student_id.id}
        with self.assertRaises(UniqueViolation), mute_logger("odoo.sql_db"):
            model.sudo().create(vals)
        with self.assertRaises(ValidationError):
            model.sudo().create(dict(vals, enrollment_id=self.two.id, student_id=self.two.student_id.id))
        with self.assertRaises(AccessError):
            session.attendance_ids.create(vals)
        with self.assertRaises(AccessError):
            session.attendance_ids.write({"student_id": self.two.student_id.id})

    def test_t30_t103_partial(self):
        session = self.begin()
        session.attendance_ids.write({"status": "late", "minutes": 87})
        session.action_complete()
        self.assertEqual(self.one.practical_done, 87)
        self.assertEqual(self.one.practical_remaining, 2313)
        self.assertEqual(self.teacher.teaching_minutes, 240)

    def test_t31_t33_t81_t82_t105_demo(self):
        self.one.student_id.partner_id.sudo().write({"name": "Rahul Patel"})
        for day in range(9):
            self.finish(day)
        self.assertEqual((self.one.practical_done, self.one.practical_remaining), (2160, 240))
        start = self.start + timedelta(days=10)
        wizard = self.makeup(start, self.one)
        self.assertEqual(wizard.enrollment_ids.practical_remaining, 240)
        result = wizard.action_schedule()
        session = self.as_role(self.sessions.browse(result["res_id"]), "instructor")
        self.assertEqual(session.kind, "additional")
        self.assertEqual(session.state, "scheduled")
        self.assertEqual(self.one.practical_done, 2160)
        session.write({"actual_start": start})
        session.action_start()
        session.write({"actual_end": start + timedelta(hours=4)})
        session.attendance_ids.write({"status": "present", "minutes": 240})
        self.assertEqual(self.one.practical_done, 2160)
        session.action_complete()
        with self.assertRaises(ValidationError):
            session.action_complete()
        self.env.flush_all()
        self.one.invalidate_recordset()
        self.assertEqual((self.one.practical_done, self.one.practical_remaining), (2400, 0))
        self.assertEqual(self.one.practical_hours, 40)
        self.assertEqual(self.teacher.teaching_hours, 40)
        with self.assertRaises(ValidationError):
            wizard.action_schedule()

    def test_t32_t84_theory_gate(self):
        self.finish(duration=60, kind="theory", lab_id=False)
        self.assertEqual(self.one.theory_done, 60)
        self.assertEqual(self.one.practical_done, 0)
        for day in range(1, 11):
            self.finish(day)
        self.assertEqual(self.one.practical_remaining, 0)
        self.assertEqual(self.one.theory_remaining, 1140)
        with self.assertRaises(ValidationError):
            self.one._check_required_minutes()
        for day in range(11, 15):
            self.finish(day, kind="theory", lab_id=False)
        self.finish(15, duration=180, kind="theory", lab_id=False)
        self.one._check_required_minutes()
        self.assertEqual(self.one.theory_done, 1200)

    def test_t34_t83_t106_correction(self):
        session = self.finish()
        line = self.as_role(session.attendance_ids, "coordinator")
        self.assertEqual(self.one.practical_remaining, 2160)
        with self.assertRaises(AccessError):
            line.write({"minutes": 120})
        with self.assertRaises(AccessError):
            session.attendance_ids.action_correct()
        action = line.action_correct()
        wizard = line.env[action["res_model"]].with_context(**action["context"])
        with Form(wizard) as form:
            form.minutes = 120
            form.status = "late"
            form.reason = "  "
        with self.assertRaises(ValidationError):
            form.record.action_apply()
        form.record.write({"reason": "Corrected sign-in time"})
        form.record.action_apply()
        self.assertEqual(self.one.practical_remaining, 2280)
        self.assertEqual(self.teacher.teaching_minutes, 240)
        audit = line.env["golok.vti.attendance.audit"].search([("line_id", "=", line.id)])
        self.assertEqual((audit.old_status, audit.old_minutes), ("present", 240))
        self.assertEqual((audit.new_status, audit.new_minutes), ("late", 120))
        self.assertEqual(audit.reason, "Corrected sign-in time")
        self.assertEqual(audit.actor_id, self.users["coordinator"])
        self.assertTrue(audit.create_date)
        with self.assertRaises(AccessError):
            audit.unlink()
        with self.assertRaises(AccessError):
            audit.write({"reason": "Changed"})

    def test_t80_zero_credit(self):
        for day, status in enumerate(("absent", "excused")):
            session = self.begin(day)
            with self.assertRaises(ValidationError):
                session.attendance_ids.write({"status": status, "minutes": 1})
            session.attendance_ids.write({"status": status, "minutes": 0})
            session.action_complete()
            self.assertEqual(session.attendance_ids.credited_minutes, 0)
        self.assertEqual(self.one.practical_done, 0)

    def test_t97_t98_duration(self):
        session = self.begin()
        for value in (-1, 0, 1.5, 241):
            with self.assertRaises(ValidationError):
                session.attendance_ids.write({"status": "present", "minutes": value})
        session.attendance_ids.write({"status": "present", "minutes": 240})
        with self.assertRaises(ValidationError):
            session.write({"actual_end": self.end})
        self.assertEqual(session.actual_minutes, 240)

    def test_t99_quarter_hour(self):
        self.finish(duration=15)
        self.assertEqual(self.one.practical_done, 15)
        self.assertEqual(self.one.practical_hours, 0.25)

    def test_t100_excess(self):
        for day in range(10):
            self.finish(day)
        self.finish(10, duration=120)
        self.assertEqual(self.one.practical_done, 2520)
        self.assertEqual(self.one.practical_hours, 42)
        self.assertEqual(self.one.practical_remaining, 0)

    def test_t101_t102_not_completed(self):
        self.draft()
        self.assertEqual(self.one.practical_done, 0)
        session = self.begin()
        session.attendance_ids.write({"status": "present", "minutes": 240})
        self.as_role(session, "coordinator").action_cancel()
        self.assertEqual(self.one.practical_done, 0)
        self.assertEqual(self.teacher.teaching_minutes, 0)

    def test_t113_overlap(self):
        self.finish()
        with self.assertRaisesRegex(ValidationError, "participant"):
            self.book(lab_id=self.room.id, instructor_id=self.second.id)
        self.assertEqual(self.one.practical_done, 240)
        self.assertEqual(len(self.one.attendance_ids), 1)

    def test_t160_t162_transfer(self):
        for day in range(9):
            self.finish(day)
        target = self.batch.create(dict(self.batch_vals, name="Evening", code="EL-002",
                                        instructor_ids=[Command.set(self.teacher.ids)]))
        original = self.one.attendance_ids.ids
        self.ctx["golok.vti.transfer.wizard"].create({
            "enrollment_id": self.one.id, "source_id": self.batch.id,
            "destination_id": target.id, "reason": "Evening classes",
        }).action_apply()
        self.env.flush_all()
        self.one.invalidate_recordset()
        self.assertEqual(self.one.batch_id, target)
        self.assertEqual(self.one.practical_done, 2160)
        self.assertEqual(set(original), set(self.one.attendance_ids.ids))
        self.assertEqual(self.one.attendance_ids.session_id.batch_id, self.batch)

    def test_instructor_isolation(self):
        session = self.begin()
        line = session.attendance_ids
        self.assertNotIn(line, self.as_role(line, "second").search([]))
        for role in ("second", "viewer", "unassigned", "lab"):
            with self.assertRaises(AccessError):
                self.as_role(line, role).write({"minutes": 240, "status": "present"})
            with self.assertRaises(AccessError):
                self.as_role(session, role).action_complete()
        with self.assertRaises(AccessError):
            session.write({"planned_end": self.end})
        with self.assertRaises(AccessError):
            line.write({"credited_minutes": 240})

    def test_additional_conflict_and_selection(self):
        self.book()
        selected = self.one | self.two
        with self.assertRaises(ValidationError):
            self.makeup(self.start, selected).action_schedule()
        result = self.makeup(self.end, selected).action_schedule()
        self.assertEqual(self.sessions.browse(result["res_id"]).enrollment_ids, selected)
        self.assertEqual(self.one.practical_done, 0)
        self.assertEqual(self.two.practical_done, 0)
        with self.assertRaises(AccessError):
            self.as_role(self.one, "viewer").action_additional()

    def test_views(self):
        for model, key, kind in (
            ("attendance", "attendance_list", "list"), ("enrollment", "progress_list", "list"),
            ("correction.wizard", "correction_form", "form"), ("additional.wizard", "additional_form", "form"),
            ("attendance.audit", "attendance_audit", "list"),
        ):
            view = self.env.ref(f"{MODULE}.view_{key}")
            self.assertTrue(self.sessions.env[f"golok.vti.{model}"].get_view(view.id, kind)["arch"])
