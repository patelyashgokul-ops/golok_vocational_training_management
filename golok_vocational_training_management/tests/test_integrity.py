from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import new_test_user
from odoo.tools.binary import BinaryBytes

from .test_attendance import AttendanceCase, MODULE
from .test_configuration import ROLES


# Independent contract. Grant strings are create, read, update and delete.
LEADS = "admin manager"
STAFF = LEADS + " coordinator"
ACADEMIC = "coordinator admission instructor viewer exam"
MATRIX = [
    ("institute", {"cru": LEADS, "r": ACADEMIC + " lab accountant certificate"}),
    ("year period trade", {"cru": LEADS, "r": ACADEMIC + " lab"}),
    ("course curriculum requirement", {"cru": LEADS, "r": ACADEMIC}),
    ("category department", {"cru": LEADS, "r": "admission coordinator viewer"}),
    ("batch", {"cru": LEADS, "ru": "coordinator", "r": "instructor viewer admission"}),
    ("instructor", {"cru": LEADS, "r": "coordinator instructor lab viewer"}),
    ("block", {"cru": LEADS + " lab", "r": "coordinator instructor viewer"}),
    ("lab", {"cru": LEADS + " lab", "r": "coordinator viewer"}),
    ("student", {"cru": LEADS + " admission", "r": "coordinator viewer"}),
    ("enrollment", {"cru": LEADS + " admission", "r": "coordinator viewer certificate"}),
    ("document", {"cru": LEADS + " admission"}),
    ("history", {"r": STAFF + " admission viewer"}),
    ("session", {"cru": STAFF, "ru": "instructor", "r": "lab viewer"}),
    ("attendance", {"ru": STAFF + " instructor", "r": "viewer"}),
    ("attendance.audit", {"r": STAFF}),
    ("assessment", {"ru": STAFF, "r": "viewer"}),
    ("attempt", {"ru": "exam instructor", "r": STAFF + " viewer"}),
    ("certificate", {"r": LEADS + " certificate"}),
    ("fee", {"ru": "accountant"}),
    ("fee.component", {"crud": LEADS, "r": "admission"}),
    ("audit", {"r": LEADS}),
    ("transfer.wizard", {"crud": "admin"}),
    ("additional.wizard correction.wizard result.correction", {"crud": STAFF}),
    ("cancel.certificate", {"crud": "manager"}),
]


class TestIntegrity(AttendanceCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for role in ROLES:
            if role not in cls.users:
                cls.users[role] = new_test_user(
                    cls.env, login=f"vti_integrity_{role}", context={"no_reset_password": True},
                    groups=f"{MODULE}.group_{role}", company_id=cls.a.id,
                    company_ids=[Command.set(cls.a.ids)],
                )

    def test_t62_t140_t142_full_matrix(self):
        expected = {"golok.vti." + suffix: grants for names, grants in MATRIX for suffix in names.split()}
        self.assertEqual(set(expected), {name for name in self.env.registry
                                        if name.startswith("golok.vti.") and not self.env[name]._abstract})
        for role in (*ROLES, "unassigned"):
            for model, grants in expected.items():
                records = self.as_role(self.env[model], role)
                rights = next((ops for ops, users in grants.items() if role in users.split()), "")
                with self.subTest(role=role, model=model):
                    for letter, op in zip("crud", ("create", "read", "write", "unlink")):
                        self.assertEqual(records.has_access(op), letter in rights, op)
                    if not rights:
                        with self.assertRaises(AccessError):
                            records.search([])
                    elif role == "viewer":
                        with self.assertRaises(AccessError):
                            records.check_access("write")

    def test_t132_t133_t134_t135_t136_t150_actions(self):
        institute = self.as_role(self.batch.institute_id, "manager")
        institute.write({"minimum_attendance": 82})
        self.assertEqual(institute.minimum_attendance, 82)
        self.as_role(self.lab, "admin").write({"capacity": 21})
        self.assertEqual(self.lab.capacity, 21)
        admission = self.as_role(self.one, "admission")
        with self.assertRaises(AccessError):
            admission.action_issue_certificate()
        with self.assertRaises(AccessError):
            admission.action_transfer()
        with self.assertRaises(AccessError):
            self.as_role(self.batch, "instructor").action_unfinished()
        session = self.book()
        self.assertEqual(session.state, "scheduled")
        for role in ("viewer", "second", "instructor"):
            with self.assertRaises(AccessError):
                self.as_role(session, role).write({"enrollment_ids": [Command.set(self.two.ids)]})
        self.assertEqual(session.enrollment_ids, self.one)
        with self.assertRaises(AccessError):
            self.as_role(self.one, "viewer").action_complete_training()
        with self.assertRaises(AccessError):
            self.as_role(self.one, "viewer").write({"batch_id": self.batch.id})
        with self.assertRaises(AccessError):
            self.as_role(session, "second").action_attendance()

    def test_t137_t141_t145_t187_documents_companies(self):
        doc = self.as_role(self.env["golok.vti.document"], "admission").create({
            "name": "private.txt", "student_id": self.one.student_id.id,
            "file": BinaryBytes(b"Admission proof", filename="private.txt"),
        })
        self.env.flush_all()
        attachment = self.env["ir.attachment"].search([
            ("res_model", "=", doc._name), ("res_id", "=", doc.id), ("res_field", "=", "file"),
        ])
        attachment.ensure_one()
        self.assertFalse(attachment.public)
        for role in (*ROLES, "unassigned"):
            with self.subTest(role=role):
                file = self.as_role(attachment, role)
                if role in ("admission", "admin", "manager"):
                    self.assertEqual(file.raw.content, b"Admission proof")
                else:
                    with self.assertRaises(AccessError):
                        file.read(["raw"])
                foreign = self.as_role(self.ctx["golok.vti.institute"].search([
                    ("company_id", "=", self.b.id)
                ]), role)
                foreign.ensure_one()
                with self.assertRaises(AccessError):
                    foreign.read(["name"])
                if role != "unassigned":
                    self.assertFalse(foreign.search([("id", "=", foreign.id)]))
                    with self.assertRaises(AccessError):
                        foreign.env["golok.vti.dashboard"].overview(company_id=self.b.id)
        with self.assertRaises(AccessError):
            attachment.with_user(self.admin).with_context(allowed_company_ids=self.b.ids).read(["raw"])
        for role in ("lab", "certificate", "viewer"):
            with self.assertRaises(AccessError):
                self.as_role(self.course, role).read(["fee"])
        review = self.as_role(self.one, "certificate")
        self.assertIn("clearance", review.fields_get())
        self.assertFalse({"fee", "fee_plan_ids", "fee_product_tmpl_id"} & review.fields_get().keys())

    def test_repeat_completion(self):
        session = self.finish()
        with self.assertRaises(ValidationError):
            session.action_complete()
        self.assertEqual((len(session.attendance_ids), self.one.practical_done), (1, 240))
