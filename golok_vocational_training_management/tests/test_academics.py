from psycopg2.errors import UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, TransactionCase
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger


MODULE = "golok_vocational_training_management"
ACADEMICS = ("trade", "course", "curriculum", "requirement")


class TestAcademics(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.a, cls.b = cls.env["res.company"].create([
            {"name": "Academics A"}, {"name": "Academics B"},
        ])
        cls.users = {}
        for role in ("admin", "coordinator", "viewer", "unassigned"):
            cls.users[role] = new_test_user(
                cls.env, login=f"vti_academic_{role}",
                groups="base.group_user" if role == "unassigned" else f"{MODULE}.group_{role}",
                context={"no_reset_password": True},
                company_id=cls.a.id,
                company_ids=[Command.set((cls.a | cls.b).ids if role == "admin" else cls.a.ids)],
            )
        cls.admin = cls.users["admin"]
        cls.coordinator = cls.users["coordinator"]
        for company in (cls.a, cls.b):
            cls.env["golok.vti.institute"].with_user(cls.admin).with_company(company).create({
                "name": company.name,
            })
        cls.trade = cls.env["golok.vti.trade"].with_user(cls.admin).create({
            "name": "Electrician", "code": "el",
        })
        cls.course_model = cls.env["golok.vti.course"].with_user(cls.admin)
        cls.course_values = {
            "name": "Basic Electrical Training", "trade_id": cls.trade.id,
            "theory_minutes": 1200, "practical_minutes": 2400, "fee": 15000,
        }
        cls.course = cls.course_model.create(cls.course_values)

    def test_t11_trade(self):
        self.assertEqual(self.trade.code, "EL")
        self.assertEqual(self.trade.company_id, self.a)
        self.assertIn(self.course, self.trade.course_ids)
        with Form(self.trade.browse()) as form:
            form.name = "Electrical Maintenance"
        self.assertTrue(form.record.code.startswith(f"{self.a.id}-TR-"))

    def test_t12_course(self):
        service = self.env["product.template"].create({
            "name": "Training Service", "type": "service", "company_id": self.a.id,
        })
        with Form(self.course_model) as form:
            form.name = "Basic Electrical Training"
            form.trade_id = self.trade
            form.qualification = "Secondary school"
            form.theory_minutes = 1200
            form.practical_minutes = 2400
            form.fee = 15000
            form.fee_product_tmpl_id = service
        course = form.record
        self.assertEqual(course.duration_hours, 60)
        self.assertEqual(course.fee_product_tmpl_id, service)
        self.assertEqual(course.fee, 15000)
        self.assertEqual(course.currency_id, self.a.currency_id)
        self.assertTrue(course.code.startswith(f"{self.a.id}-CRS-"))
        with self.assertRaises(UniqueViolation), mute_logger("odoo.sql_db"):
            self.course_model.create(dict(self.course_values, code=course.code.lower()))

    def test_t13_curriculum(self):
        with Form(self.course) as form:
            with form.curriculum_ids.new() as unit:
                unit.name = "Safe wiring"
                unit.kind = "practical"
            with form.requirement_ids.new() as requirement:
                requirement.name = "Wiring test"
                requirement.kind = "practical"
                requirement.max_marks = 50
                requirement.pass_marks = 20
        course = self.course.with_user(self.coordinator)
        self.assertTrue(course.curriculum_ids.mandatory)
        self.assertEqual(course.curriculum_ids.name, "Safe wiring")
        self.assertTrue(course.requirement_ids.mandatory)
        self.assertEqual((course.requirement_ids.max_marks, course.requirement_ids.pass_marks), (50, 20))
        self.assertEqual((course.theory_minutes, course.practical_minutes), (1200, 2400))
        self.assertEqual(course._training_requirements()["assessments"][0][1:], (
            "Wiring test", "practical", True, 50, 20,
        ))
        with self.assertRaises(AccessError):
            course.requirement_ids.write({"mandatory": False})

    def test_t71_duplicate_trade(self):
        with self.assertRaises(UniqueViolation), mute_logger("odoo.sql_db"):
            self.trade.create({"name": "Duplicate", "code": " el "})
        other = self.trade.with_company(self.b).create({"name": "Electrician", "code": "EL"})
        self.assertEqual(other.code, self.trade.code)
        self.assertNotEqual(other.company_id, self.trade.company_id)

    def test_t72_negative_values(self):
        for field in ("practical_minutes", "theory_minutes", "fee"):
            with self.subTest(field=field):
                with self.assertRaises(ValidationError):
                    self.course.write({field: -1})
                with self.assertRaises(ValidationError):
                    self.course_model.create(dict(self.course_values, **{field: -1}))
        self.course.write({"fee": 0, "theory_minutes": 0, "practical_minutes": 15})
        self.assertEqual(self.course.duration_hours, 0.25)

    def test_t73_thresholds(self):
        model = self.env["golok.vti.requirement"].with_user(self.admin)
        vals = {"name": "Final", "kind": "internal", "course_id": self.course.id}
        for maximum, cutoff in ((0, 0), (-1, 0), (50, 51), (50, -1)):
            with self.assertRaises(ValidationError):
                model.create(dict(vals, max_marks=maximum, pass_marks=cutoff))
        item = model.create(dict(vals, max_marks=50, pass_marks=50))
        with self.assertRaises(ValidationError):
            item.write({"max_marks": 49})
        item.write({"pass_marks": 0})
        self.assertEqual(item.pass_marks, 0)

    def test_t163_archived_course(self):
        self.course.write({"curriculum_ids": [Command.create({"name": "Theory", "kind": "theory"})]})
        unit = self.course.curriculum_ids
        self.course.action_archive()
        self.assertFalse(self.course_model.search([("id", "=", self.course.id)]))
        self.assertEqual(unit.course_id, self.course)
        self.assertEqual(self.course.practical_minutes, 2400)
        with self.assertRaises(ValidationError):
            self.course._training_requirements()
        with self.assertRaises(ValidationError):
            unit.write({"mandatory": False})
        with self.assertRaises(ValidationError):
            unit.create({"course_id": self.course.id, "name": "New", "kind": "theory"})
        with self.assertRaises(ValidationError):
            self.course.write({"theory_minutes": 10})
        with self.assertRaises(AccessError):
            self.course.unlink()
        self.course.action_unarchive()
        self.trade.action_archive()
        with self.assertRaises(ValidationError):
            self.course._training_requirements()
        with self.assertRaises(ValidationError):
            self.course_model.create(self.course_values)

    def test_t169_detached_requirements(self):
        self.course.write({"requirement_ids": [Command.create({"name": "Final", "kind": "theory"})]})
        previous = self.course._training_requirements()
        self.course.write({"practical_minutes": 3600})
        self.course.requirement_ids.write({"pass_marks": 60})
        self.assertEqual(previous["practical_minutes"], 2400)
        self.assertEqual(previous["assessments"][0][-1], 40)
        self.assertEqual(self.course._training_requirements()["practical_minutes"], 3600)
        self.assertEqual(self.course._training_requirements()["assessments"][0][-1], 60)

    def test_company_consistency(self):
        other_trade = self.trade.with_company(self.b).create({"name": "Second"})
        both = self.course_model.with_context(allowed_company_ids=[self.a.id, self.b.id])
        with self.assertRaises(UserError):
            both.create(dict(self.course_values, trade_id=other_trade.id))
        other = both.with_company(self.b).create(dict(self.course_values, trade_id=other_trade.id))
        other.with_company(self.a).write({
            "curriculum_ids": [Command.create({"name": "Wiring", "kind": "practical"})],
        })
        self.assertEqual(other.curriculum_ids.company_id, self.b)
        for suffix in ("curriculum", "requirement"):
            model = both.env[f"golok.vti.{suffix}"]
            vals = {"name": "Other", "kind": "theory", "course_id": other.id}
            with self.assertRaises(UserError):
                model.create(dict(vals, company_id=self.a.id))
            item = model.with_company(self.b).create(vals)
            with self.assertRaises(AccessError):
                self.env[item._name].with_user(self.coordinator).browse(item.id).read(["name"])
        with self.assertRaises(AccessError):
            self.course_model.with_user(self.coordinator).browse(other.id).read(["name"])

    def test_invalid_fee_product(self):
        product = self.env["product.template"].create({"name": "Tools", "type": "consu"})
        with self.assertRaises(ValidationError):
            self.course.write({"fee_product_tmpl_id": product.id})
        foreign = self.env["product.template"].create({
            "name": "External service", "type": "service", "company_id": self.b.id,
        })
        with self.assertRaises(UserError):
            self.course.with_context(allowed_company_ids=[self.a.id, self.b.id]).write({
                "fee_product_tmpl_id": foreign.id,
            })

    def test_role_access_and_views(self):
        for suffix in ACADEMICS:
            model = self.env[f"golok.vti.{suffix}"]
            with self.assertRaises(AccessError):
                model.with_user(self.users["unassigned"]).search([])
            for user in (self.coordinator, self.users["viewer"]):
                restricted = model.with_user(user)
                self.assertTrue(restricted.has_access("read"))
                for operation in ("create", "write", "unlink"):
                    self.assertFalse(restricted.has_access(operation))
                for kind in ("form", "list", "kanban", "search"):
                    view = self.env.ref(f"{MODULE}.view_{suffix}_{kind}")
                    self.assertTrue(restricted.get_view(view.id, kind)["arch"])
        menus = self.env["ir.ui.menu"].with_user(self.coordinator)._visible_menu_ids()
        self.assertIn(self.env.ref(f"{MODULE}.menu_course").id, menus)
        self.assertNotIn(self.env.ref(f"{MODULE}.menu_configuration").id, menus)
        with self.assertRaises(AccessError):
            self.course.with_user(self.coordinator).read(["fee"])
        with self.assertRaises(AccessError):
            self.course.with_user(self.coordinator).action_archive()
