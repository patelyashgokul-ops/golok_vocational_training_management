from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, TransactionCase
from odoo.tests.common import new_test_user


MODULE = "golok_vocational_training_management"


class ResourceCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.a, cls.b = cls.env["res.company"].create([{"name": "Resources A"}, {"name": "Resources B"}])
        cls.users = {}
        for role in ("admin", "coordinator", "lab", "instructor", "viewer", "unassigned"):
            cls.users[role] = new_test_user(
                cls.env, login=f"vt_res_{role}", context={"no_reset_password": True},
                name="Amit Shah" if role == "instructor" else f"Resources {role}",
                groups=f"{MODULE}.group_{role}" if role != "unassigned" else "base.group_user",
                company_id=cls.a.id,
                company_ids=[Command.set((cls.a | cls.b).ids if role in ("admin", "instructor") else cls.a.ids)],
            )
        cls.admin = cls.users["admin"]
        cls.ctx = cls.env(user=cls.admin, context={"allowed_company_ids": [cls.a.id, cls.b.id]})
        for company in (cls.a, cls.b):
            cls.ctx["golok.vti.institute"].with_company(company).create({"name": company.name})
        cls.trade = cls.ctx["golok.vti.trade"].create({"name": "Electrician"})
        cls.course = cls.ctx["golok.vti.course"].create({
            "name": "Basic Electrical Training", "trade_id": cls.trade.id,
            "theory_minutes": 1200, "practical_minutes": 2400,
        })
        cls.year = cls.ctx["golok.vti.year"].create({
            "name": "2027", "date_start": "2027-01-01", "date_end": "2027-12-31",
        })
        cls.instructor_vals = {
            "name": "Amit Shah", "user_id": cls.users["instructor"].id,
            "qualification": "Electrical diploma", "specialization": "Industrial wiring",
            "trade_ids": [Command.set(cls.trade.ids)],
        }
        cls.teacher = cls.ctx["golok.vti.instructor"].create(cls.instructor_vals)
        cls.lab = cls.ctx["golok.vti.lab"].create({
            "name": "Electrical Lab 01", "capacity": 20, "equipment_summary": "Ten wiring benches",
        })
        cls.batch_vals = {
            "name": "Electrician 2027", "code": "EL-001", "course_id": cls.course.id,
            "year_id": cls.year.id, "capacity": 30, "date_start": "2027-02-01", "date_end": "2027-06-30",
        }
        cls.batch = cls.ctx["golok.vti.batch"].create(cls.batch_vals)
        cls.blocks = cls.ctx["golok.vti.block"]
        cls.window = {"name": "Maintenance", "start_at": "2027-03-01 09:00:00", "end_at": "2027-03-01 11:00:00"}

    def as_role(self, record, role):
        return record.with_user(self.users[role]).with_context(allowed_company_ids=[self.a.id])


class TestResources(ResourceCase):
    def test_t14_batch(self):
        self.assertEqual(self.batch.code, "EL-001")
        self.assertEqual(self.batch.course_id, self.course)
        self.assertEqual(self.batch.year_id, self.year)
        for vals in ({"date_end": "2027-01-31"}, {"date_start": "2026-12-01"}, {"date_end": "2028-01-01"}):
            with self.assertRaises(ValidationError):
                self.batch.write(vals)
        with self.assertRaises(ValidationError):
            self.year.write({"date_start": "2027-04-01"})
        self.course.action_archive()
        with self.assertRaises(ValidationError):
            self.batch.create(dict(self.batch_vals, code="EL-002"))

    def test_t15_and_t74_places(self):
        self.assertEqual(self.batch._remaining_places(24), 6)
        self.batch._check_places(24, 6)
        for occupied, requested in ((30, 1), (24, 7), (-1, 1), (0, 0)):
            with self.assertRaises(ValidationError):
                self.batch._check_places(occupied, requested)
        for capacity in (-2, 0):
            with self.assertRaises(ValidationError):
                self.batch.write({"capacity": capacity})

    def test_t18_eligible_assignment(self):
        batch = self.as_role(self.batch, "coordinator")
        with Form(batch) as form:
            form.instructor_ids.add(self.as_role(self.teacher, "coordinator"))
        self.assertEqual(batch.instructor_ids, self.teacher)
        self.assertEqual(self.teacher.user_id.name, "Amit Shah")
        self.assertEqual(self.teacher.batch_count, 1)
        other = self.trade.create({"name": "Mechanical"})
        with self.assertRaises(ValidationError):
            self.teacher.write({"trade_ids": [Command.set(other.ids)]})
        with self.assertRaises(ValidationError):
            self.teacher.action_archive()
        with self.assertRaises(AccessError):
            batch.write({"capacity": 99})
        with self.assertRaises(AccessError):
            batch.action_archive()
        batch.write({"instructor_ids": [Command.clear()]})
        self.teacher.write({"trade_ids": [Command.set(other.ids)]})
        with self.assertRaises(ValidationError):
            batch.write({"instructor_ids": [Command.link(self.teacher.id)]})

    def test_profile_validation(self):
        with self.assertRaises(ValidationError):
            self.teacher.write({"user_id": self.users["viewer"].id})
        with self.assertRaises(ValidationError):
            self.teacher.write({"qualification": "  "})
        with self.assertRaises(ValidationError):
            self.teacher.write({"trade_ids": [Command.clear()]})
        self.teacher.action_archive()
        with self.assertRaises(ValidationError):
            self.batch.write({"instructor_ids": [Command.link(self.teacher.id)]})

    def test_t21_lab(self):
        self.assertEqual(self.lab.name, "Electrical Lab 01")
        self.assertEqual(self.lab.equipment_summary, "Ten wiring benches")
        model = self.as_role(self.lab.browse(), "lab")
        with Form(model) as form:
            form.name = "Motor Workshop"
            form.kind = "workshop"
            form.capacity = 8
            form.equipment_summary = "Four motors"
        self.assertEqual(form.record.capacity, 8)
        self.assertEqual(form.record.kind, "workshop")
        self.assertEqual(form.record.institute_id, self.batch.institute_id)

    def test_t22_lab_capacity(self):
        for size in (0, -1):
            with self.assertRaises(ValidationError):
                self.lab.write({"capacity": size})
            with self.assertRaises(ValidationError):
                self.lab.create({"name": "Invalid", "capacity": size})
        self.lab._check_roster_size(20)
        with self.assertRaises(ValidationError):
            self.lab._check_roster_size(21)
        self.assertEqual(self.batch.capacity, 30)

    def test_t24_resource_blocks(self):
        for field, resource in (("instructor_id", self.teacher), ("lab_id", self.lab)):
            vals = dict(self.window, **{field: resource.id})
            first = self.blocks.create(vals)
            with self.assertRaises(ValidationError):
                self.blocks.create(dict(vals, start_at="2027-03-01 10:00:00"))
            adjacent = self.blocks.create(dict(vals, start_at=first.end_at, end_at="2027-03-01 13:00:00"))
            with self.assertRaises(ValidationError):
                adjacent.write({"start_at": "2027-03-01 10:30:00"})
            self.assertEqual(adjacent.start_at, first.end_at)
            self.assertEqual(resource.block_count, 2)
            with self.assertRaises(ValidationError):
                resource._check_slot(first.start_at, first.end_at)
            first.action_archive()
            resource._check_slot(first.start_at, first.end_at)
            replacement = self.blocks.create(vals)
            with self.assertRaises(ValidationError):
                first.action_unarchive()
            replacement.action_archive()
            first.action_unarchive()
        for vals in ({}, {"lab_id": self.lab.id, "instructor_id": self.teacher.id},
                     {"lab_id": self.lab.id, "end_at": self.window["start_at"]}):
            with self.assertRaises(ValidationError):
                self.blocks.create(dict(self.window, **vals))
        self.lab.action_archive()
        with self.assertRaises(ValidationError):
            self.blocks.create(dict(self.window, lab_id=self.lab.id))

    def test_t147_foreign_instructor(self):
        trade = self.trade.with_company(self.b).create({"name": "Electrician B"})
        foreign = self.teacher.with_company(self.b).create(
            dict(self.instructor_vals, trade_ids=[Command.set(trade.ids)])
        )
        with self.assertRaises(UserError):
            self.batch.write({"instructor_ids": [Command.link(foreign.id)]})
        with self.assertRaises(UserError):
            self.blocks.create(dict(self.window, instructor_id=foreign.id))
        with self.assertRaises(AccessError):
            self.as_role(foreign, "coordinator").read(["name"])

    def test_booking_guard_propagates_conflict(self):
        # No session model yet. Verify the extension point aborts the write.
        for field, resource in (("lab_id", self.lab), ("instructor_id", self.teacher)):
            vals = dict(self.window, **{field: resource.id})
            with patch.object(type(resource), "_check_bookings",
                              side_effect=ValidationError("Booking conflict")) as guard:
                with self.assertRaisesRegex(ValidationError, "Booking conflict"):
                    self.blocks.create(vals)
                guard.assert_called_once()
            self.assertFalse(self.blocks.search([(field, "=", resource.id)]))

    def test_t148_foreign_lab(self):
        lab = self.lab.with_company(self.b).create({"name": "Lab B", "capacity": 8})
        with self.assertRaises(UserError):
            self.blocks.create(dict(self.window, lab_id=lab.id))
        with self.assertRaises(AccessError):
            self.as_role(lab, "lab").read(["name"])
        self.assertNotIn(lab, self.as_role(self.lab, "lab").search([]))

    def test_resource_permissions(self):
        blocks = self.as_role(self.blocks, "lab")
        blocks.create(dict(self.window, lab_id=self.lab.id))
        with self.assertRaises(AccessError):
            blocks.create(dict(self.window, instructor_id=self.teacher.id))
        with self.assertRaises(AccessError):
            self.as_role(self.lab, "coordinator").write({"capacity": 50})
        instructor_batches = self.as_role(self.batch, "instructor")
        self.assertNotIn(self.batch, instructor_batches.search([]))
        self.batch.write({"instructor_ids": [Command.link(self.teacher.id)]})
        self.assertIn(self.batch, instructor_batches.search([]))
        for record in (self.lab, self.teacher, self.batch, self.blocks):
            with self.assertRaises(AccessError):
                self.as_role(record, "unassigned").search([])
            self.assertFalse(self.as_role(record, "viewer").has_access("write"))
            self.assertFalse(record.has_access("unlink"))

    def test_actions_and_views(self):
        self.batch.write({"instructor_ids": [Command.link(self.teacher.id)]})
        block = self.blocks.create(dict(self.window, lab_id=self.lab.id))
        for action, expected in (
            (self.lab.action_blocks(), block), (self.batch.action_instructors(), self.teacher),
            (self.teacher.action_batches(), self.batch),
        ):
            self.assertEqual(action["res_model"], expected._name)
            self.assertEqual(expected.search(action["domain"]), expected)
        for suffix in ("instructor", "lab", "block", "batch"):
            model = self.ctx[f"golok.vti.{suffix}"]
            for kind in ("form", "list", "kanban", "search"):
                view = self.env.ref(f"{MODULE}.view_{suffix}_{kind}")
                self.assertTrue(model.get_view(view.id, kind)["arch"])
