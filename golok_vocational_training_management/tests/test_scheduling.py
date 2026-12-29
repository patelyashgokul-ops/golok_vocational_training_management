from datetime import datetime, timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form
from odoo.tests.common import new_test_user

from .test_resources import MODULE, ResourceCase


class SchedulingCase(ResourceCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users["second"] = new_test_user(
            cls.env, login="vti_second_teacher", context={"no_reset_password": True},
            groups=f"{MODULE}.group_instructor", company_id=cls.a.id, company_ids=[Command.set(cls.a.ids)],
        )
        cls.second = cls.teacher.create(dict(
            cls.instructor_vals, name="Second teacher", user_id=cls.users["second"].id,
        ))
        cls.room = cls.lab.create({"name": "Electrical Lab 02", "capacity": 20})
        cls.batch.write({"instructor_ids": [Command.set((cls.teacher | cls.second).ids)]})
        cls.sessions = cls.env["golok.vti.session"].with_user(cls.users["coordinator"])
        cls.start = datetime(2027, 3, 1, 9)
        cls.end = datetime(2027, 3, 1, 11)
        cls.one, cls.two = cls._participants(2)

    @classmethod
    def _participants(cls, count):
        contacts = cls.env["res.partner"].create([{"name": f"Learner {i}"} for i in range(count)])
        students = cls.ctx["golok.vti.student"].create([{"partner_id": p.id} for p in contacts])
        enrollments = cls.ctx["golok.vti.enrollment"].create([
            {"student_id": student.id, "batch_id": cls.batch.id} for student in students
        ])
        for enrollment in enrollments:
            enrollment.action_confirm()
        return enrollments

    def draft(self, **values):
        vals = {
            "name": "Wiring practice", "kind": "practical", "batch_id": self.batch.id,
            "instructor_id": self.teacher.id, "lab_id": self.lab.id,
            "planned_start": self.start, "planned_end": self.end,
            "enrollment_ids": [Command.set(self.one.ids)],
        }
        return self.sessions.create({**vals, **values})

    def book(self, **values):
        record = self.draft(**values)
        record.action_schedule()
        return record


class TestScheduling(SchedulingCase):
    def test_t19_instructor(self):
        self.book()
        with self.assertRaisesRegex(ValidationError, "instructor"):
            self.book(lab_id=self.room.id, enrollment_ids=[Command.set(self.two.ids)])

    def test_t23_t107_room(self):
        self.book()
        with self.assertRaisesRegex(ValidationError, "facility"):
            self.book(instructor_id=self.second.id, enrollment_ids=[Command.set(self.two.ids)],
                      planned_start=self.start + timedelta(hours=1), planned_end=self.end + timedelta(hours=1))

    def test_t24_block_both_directions(self):
        scheduled = self.book()
        for field, resource in (("instructor_id", self.teacher), ("lab_id", self.lab)):
            with self.assertRaises(ValidationError):
                self.blocks.create(dict(self.window, **{field: resource.id}))
        scheduled.action_cancel()
        for field, resource in (("instructor_id", self.teacher), ("lab_id", self.lab)):
            block = self.blocks.create(dict(self.window, **{field: resource.id}))
            with self.assertRaises(ValidationError):
                self.book()
            block.action_archive()

    def test_t25_workflow(self):
        record = self.book()
        self.assertEqual(record.state, "scheduled")
        self.assertEqual(record.student_ids, self.one.student_id)
        self.assertEqual(record.participant_count, 1)
        with self.assertRaises(AccessError):
            record.write({"enrollment_ids": [Command.set(self.two.ids)]})
        with self.assertRaises(ValidationError):
            record.action_complete()
        record.write({"actual_start": self.start})
        record.action_start()
        with self.assertRaises(ValidationError):
            record.action_complete()
        record.write({"actual_end": self.end})
        record.attendance_ids.write({"status": "present", "minutes": 120})
        record.action_complete()
        self.assertEqual(record.state, "completed")
        self.assertEqual(record.enrollment_ids, self.one)
        with self.assertRaises(AccessError):
            record.write({"actual_end": self.end + timedelta(minutes=5)})
        with self.assertRaises(ValidationError):
            self.book()
        self.assertEqual(self.one.practical_minutes, 2400)

    def test_t26_t108_reschedule(self):
        self.book()
        later = self.book(planned_start=self.end, planned_end=self.end + timedelta(hours=2))
        self.assertEqual(later.reserved_start, self.end)
        try:
            later.write({"planned_start": self.start + timedelta(hours=1)})
        except ValidationError:
            pass
        else:
            self.fail("Conflicting reschedule accepted")
        self.assertEqual(later.planned_start, self.end)
        self.assertEqual(later.reserved_start, self.end)
        later.write({"planned_start": self.end + timedelta(hours=2), "planned_end": self.end + timedelta(hours=4)})
        self.book(planned_start=self.end, planned_end=self.end + timedelta(hours=2))

    def test_t28_t78_calendar(self):
        action = self.env.ref(f"{MODULE}.action_session")
        self.assertEqual(action.view_mode, "calendar,list,form")
        for kind in ("list", "calendar", "form", "search"):
            view = self.env.ref(f"{MODULE}.view_session_{kind}")
            arch = self.sessions.get_view(view.id, kind)["arch"]
            if kind == "calendar":
                self.assertIn('date_start="planned_start"', arch)
                self.assertIn('date_stop="planned_end"', arch)
        record = self.book()
        for zone, expected in (("Asia/Kolkata", "14:30"), ("America/New_York", "04:00")):
            opened = self.sessions.with_context(tz=zone).browse(record.id)
            local = fields.Datetime.context_timestamp(opened, opened.planned_start)
            self.assertEqual(local.strftime("%H:%M"), expected)
            self.assertEqual(Form(opened).name, "Wiring practice")

    def test_t76_student_conflict(self):
        self.book()
        with self.assertRaisesRegex(ValidationError, "participant"):
            self.book(instructor_id=self.second.id, lab_id=self.room.id)
        self.book(instructor_id=self.second.id, lab_id=self.room.id, enrollment_ids=[Command.set(self.two.ids)])

    def test_t77_t109_cancel(self):
        draft = self.draft()
        first = self.book()
        first.action_cancel()
        self.assertFalse(first.reserved_start)
        draft.action_schedule()
        self.assertEqual(draft.state, "scheduled")
        with self.assertRaises(ValidationError):
            first.action_schedule()

    def test_t110_actual_conflicts(self):
        first = self.book()
        self.book(planned_start=self.end, planned_end=self.end + timedelta(hours=1))
        first.write({"actual_start": self.start})
        first.action_start()
        with self.assertRaises(ValidationError):
            first.write({"actual_end": self.end + timedelta(minutes=1)})
        self.assertFalse(first.actual_end)
        self.assertEqual(first.reserved_end, self.end)
        with self.assertRaises(ValidationError):
            first.write({"actual_end": self.start})
        first.write({"actual_end": self.end})
        first.attendance_ids.write({"status": "present", "minutes": 120})
        first.action_complete()

    def test_t114_capacity(self):
        learners = self._participants(21)
        with self.assertRaises(ValidationError):
            self.book(enrollment_ids=[Command.set(learners.ids)])
        self.assertEqual(self.book(enrollment_ids=[Command.set(learners[:20].ids)]).participant_count, 20)

    def test_t156_archived(self):
        draft = self.draft()
        for record in (self.lab, self.batch, self.one.student_id, self.course):
            record.action_archive()
            with self.assertRaises(ValidationError):
                draft.action_schedule()
            record.action_unarchive()
        self.batch.write({"instructor_ids": [Command.set(self.second.ids)]})
        self.teacher.action_archive()
        with self.assertRaises(ValidationError):
            draft.action_schedule()

    def test_t157_permissions(self):
        planned = self.book()
        for role in ("viewer", "instructor", "lab"):
            restricted = self.as_role(planned, role)
            with self.assertRaises(AccessError):
                restricted.write({"planned_start": self.start + timedelta(hours=1)})
            with self.assertRaises(AccessError):
                restricted.action_cancel()
        self.assertEqual(planned.planned_start, self.start)
        self.assertIn(planned, self.as_role(planned, "instructor").search([]))
        self.assertNotIn(planned, self.as_role(planned, "second").search([]))
        with self.assertRaises(AccessError):
            self.as_role(planned, "lab").read(["enrollment_ids"])
        with self.assertRaises(AccessError):
            self.as_role(planned, "unassigned").search([])
        with self.assertRaises(AccessError):
            planned.write({"state": "cancelled"})
        with self.assertRaises(AccessError):
            self.draft(state="completed")

    def test_invalid_roster_and_dates(self):
        with self.assertRaises(ValidationError):
            self.draft(planned_end=self.start)
        with self.assertRaises(ValidationError):
            self.book(enrollment_ids=[])
        with self.assertRaises(ValidationError):
            self.book(lab_id=False)
        with self.assertRaises(ValidationError):
            self.book(planned_start=datetime(2027, 1, 1))
        foreign = self.lab.with_company(self.b).create({"name": "Other lab", "capacity": 10})
        with self.assertRaises(UserError):
            self.draft(lab_id=foreign.id)
        self.two.action_cancel()
        with self.assertRaises(ValidationError):
            self.book(enrollment_ids=[Command.set(self.two.ids)])
        self.book(kind="theory", lab_id=False)
        self.book(kind="additional", planned_start=self.end, planned_end=self.end + timedelta(hours=4))
