from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from psycopg2.errors import UniqueViolation

from odoo import Command, sql_db
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, TransactionCase
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger


MODULE = "golok_vocational_training_management"
MODELS = ("institute", "year", "period", "department", "category")
ROLES = ("manager", "admin", "admission", "coordinator", "instructor",
         "lab", "accountant", "exam", "certificate", "viewer")


class TestConfiguration(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.a = cls.env["res.company"].create({"name": "VT First Company"})
        cls.b = cls.env["res.company"].create({"name": "VT Second Company"})
        cls.users = {}
        for role in (*ROLES, "unassigned"):
            groups = "base.group_user" if role == "unassigned" else f"{MODULE}.group_{role}"
            companies = cls.a | cls.b if role == "admin" else cls.a
            cls.users[role] = new_test_user(
                cls.env, login=f"vt_test_{role}", groups=groups,
                context={"no_reset_password": True},
                company_id=cls.a.id, company_ids=[Command.set(companies.ids)],
            )
        cls.institutes = {}
        for company in (cls.a, cls.b):
            cls.institutes[company.id] = cls.env["golok.vti.institute"].with_user(
                cls.users["admin"]
            ).with_company(company).create({"name": company.name, "code": "VT"})
        cls.main = cls.institutes[cls.a.id].with_user(cls.users["manager"])
        cls.other = cls.institutes[cls.b.id]

    def model(self, suffix, role="manager"):
        return self.env[f"golok.vti.{suffix}"].with_user(self.users[role])

    def test_t149_t171_t176_role_overviews(self):
        expected = {
            "manager": "eligible", "admin": "issued", "admission": "students",
            "coordinator": "sessions", "viewer": "labs", "instructor": "live",
            "lab": "labs", "exam": "review", "certificate": "issued",
        }
        for role in ROLES:
            dashboard = self.model("dashboard", role)
            data = dashboard.overview()
            values = {c["key"]: c["value"] for c in data["cards"]}
            if role == "accountant":
                self.assertFalse(values)  # No native billing grant.
            else:
                self.assertIn(expected[role], values)
            self.assertFalse(any(values.values()))
            self.assertFalse({"plans", "paid", "due", "residual", "balances"} & values.keys())
            for key in ("plans", "paid_1", "due_1"):
                with self.assertRaises(AccessError):
                    dashboard.overview(key=key)
        with self.assertRaises(AccessError):
            self.model("dashboard", "unassigned").overview()

    def test_t01_institute(self):
        self.assertEqual(self.main.company_id, self.a)
        self.assertEqual(self.other.company_id, self.b)
        with self.assertRaises(UniqueViolation), mute_logger("odoo.sql_db"):
            self.model("institute").create({"name": "Second"})
        with self.assertRaises(ValidationError):
            self.main.with_user(self.users["admin"]).write({"company_id": self.b.id})
        activity = self.main.activity_schedule(
            "mail.mail_activity_data_todo", summary="Review institute settings",
            user_id=self.users["manager"].id,
        )
        self.assertIn(activity, self.main.activity_ids)

    def test_t02_dates(self):
        year = self.model("year")
        with self.assertRaises(ValidationError):
            year.create({"name": "Invalid", "date_start": "2027-02-01", "date_end": "2027-01-01"})
        y = year.create({"name": "2027", "date_start": "2027-01-01", "date_end": "2027-12-31"})
        period = self.model("period")
        vals = {"name": "January", "year_id": y.id, "date_start": "2027-01-01"}
        for end in ("2026-12-31", "2028-01-01"):
            with self.assertRaises(ValidationError):
                period.create(dict(vals, date_end=end))
        p = period.create(dict(vals, date_end="2027-01-31"))
        p.action_archive()
        with self.assertRaises(ValidationError):
            y.write({"date_start": "2027-02-01"})

    def test_t03_archive(self):
        dept = self.model("department").create({"name": "Technical"})
        category = self.model("category").create({"name": "Electrical", "department_id": dept.id})
        dept.action_archive()
        self.assertFalse(dept.active)
        self.assertEqual(category.department_id, dept)
        with self.assertRaises(AccessError):
            dept.unlink()
        dept.action_unarchive()
        self.assertTrue(dept.active)

    def test_t04_codes(self):
        departments = self.model("department")
        first, second = departments.create([{"name": "A"}, {"name": "B"}])
        self.assertNotEqual(first.code, second.code)
        self.assertTrue(first.code.startswith(f"{self.a.id}-DEP-"))
        first.write({"code": " abc "})
        self.assertEqual(first.code, "ABC")
        with self.assertRaises(UniqueViolation), mute_logger("odoo.sql_db"):
            departments.create({"name": "Collision", "code": "abc"})
        with self.assertRaises(ValidationError):
            second.write({"code": " "})
        other = self.model("department", "admin").with_company(self.b)
        self.assertEqual(other.create({"name": "A", "code": "abc"}).code, "ABC")

    def test_t05_policy(self):
        for value in (-0.1, 100.1):
            with self.assertRaises(ValidationError):
                self.main.write({"minimum_attendance": value})
        for value in (0, 75.5, 100):
            self.main.write({"minimum_attendance": value})
            self.assertEqual(self.main.minimum_attendance, value)
        for key in ("require_practical_minutes", "require_approved_passes"):
            self.assertNotIn(key, self.main._fields)
            self.assertTrue(self.main._policy_defaults()[key])

    def test_t62_role_matrix(self):
        menu = self.env.ref(f"{MODULE}.menu_configuration")
        for role in ROLES:
            can_edit = role in ("manager", "admin")
            with self.subTest(role=role):
                visible = menu.with_user(self.users[role])._visible_menu_ids()
                self.assertEqual(menu.id in visible, can_edit)
                for suffix in MODELS:
                    model = self.model(suffix, role)
                    read = True
                    if role in ("accountant", "certificate"):
                        read = suffix == "institute"
                    if role in ("instructor", "lab", "exam"):
                        read = suffix not in ("department", "category")
                    self.assertEqual(model.has_access("read"), read)
                    for operation in ("write", "create"):
                        self.assertEqual(model.has_access(operation), can_edit)
                    self.assertFalse(model.has_access("unlink"))
                institute = self.main.with_user(self.users[role])
                if can_edit:
                    institute.write({"minimum_attendance": 70})
                else:
                    with self.assertRaises(AccessError):
                        institute.action_archive()
                    with self.assertRaises(AccessError):
                        institute.write({"require_fee_clearance": True})

    def test_t63_company_rules(self):
        manager = self.model("institute")
        self.assertNotIn(self.other, manager.search([]))
        foreign = self.other.with_user(self.users["manager"])
        with self.assertRaises(AccessError):
            foreign.read(["name"])
        with self.assertRaises(AccessError):
            foreign.write({"name": "Denied"})
        with self.assertRaises(AccessError):
            self.model("department").create({
                "name": "Outside", "company_id": self.b.id, "institute_id": self.other.id,
            })
        dept = self.model("department", "admin").with_context(allowed_company_ids=[self.a.id, self.b.id])
        with self.assertRaises(UserError):
            dept.create({"name": "Mismatch", "institute_id": self.other.id})
        other_dept = dept.with_company(self.b).create({"name": "B"})
        category = self.model("category", "admin").with_context(allowed_company_ids=[self.a.id, self.b.id])
        with self.assertRaises(UserError):
            category.create({"name": "Mismatch", "department_id": other_dept.id})
        other_cat = category.create({"name": "B", "company_id": self.b.id, "department_id": other_dept.id})
        dates = {"name": "B", "date_start": "2027-01-01", "date_end": "2027-12-31"}
        other_year = self.model("year", "admin").with_company(self.b).create(dates)
        other_period = self.model("period", "admin").with_company(self.b).create(
            dict(dates, year_id=other_year.id)
        )
        for record in (other_dept, other_cat, other_year, other_period):
            self.assertEqual(record.institute_id, self.other)
            restricted = self.env[record._name].with_user(self.users["manager"])
            self.assertFalse(restricted.search([("id", "=", record.id)]))
            with self.assertRaises(AccessError):
                restricted.browse(record.id).read(["name"])

    def test_t69_concurrent_numbers(self):
        # Use independent connections. Only read committed sequence definitions.
        # PostgreSQL standard sequences allocate numbers even on rollback.
        sequence = self.env.ref(f"{MODULE}.sequence_department")
        self.assertEqual(sequence.implementation, "standard")
        dbname = self.env.cr.dbname
        # Odoo holds the registry lock while running post-install tests. Use
        # the same PostgreSQL allocator as ir.sequence._next_do in each worker.
        sequence_name = f"ir_sequence_{sequence.id:03d}"
        barrier = Barrier(2, timeout=20)

        def allocate():
            cr = sql_db.db_connect(dbname).cursor()
            try:
                barrier.wait()
                cr.execute("SELECT nextval(%s)", [sequence_name])
                return cr.fetchone()[0]
            finally:
                cr.rollback()
                cr.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(allocate) for _ in range(2)]
            numbers = [job.result(timeout=30) for job in futures]
        self.assertTrue(all(numbers))
        self.assertNotEqual(*numbers)

    def test_t140_unassigned(self):
        for suffix in MODELS:
            model = self.model(suffix, "unassigned")
            with self.assertRaises(AccessError):
                model.search([])
            with self.assertRaises(AccessError):
                model.create({"name": "Denied"})
        with self.assertRaises(AccessError):
            self.main.with_user(self.users["unassigned"]).read(["name"])

    def test_t146_switch_and_forms(self):
        for company in (self.a, self.b):
            model = self.model("department", "admin").with_company(company)
            with Form(model) as form:
                self.assertEqual(form.company_id, company)
                self.assertEqual(form.institute_id, self.institutes[company.id])
                form.name = "Department"
        for suffix in MODELS:
            for kind in ("list", "form"):
                view = self.env.ref(f"{MODULE}.view_{suffix}_{kind}")
                self.assertTrue(self.model(suffix).get_view(view.id, kind)["arch"])

    def test_t153_policy_isolation(self):
        before = self.other._policy_defaults()
        self.main.write({"minimum_attendance": 81, "require_fee_clearance": True})
        self.assertEqual(self.main._policy_defaults()["minimum_attendance"], 81)
        self.assertTrue(self.main._policy_defaults()["require_fee_clearance"])
        self.assertEqual(self.other._policy_defaults(), before)
