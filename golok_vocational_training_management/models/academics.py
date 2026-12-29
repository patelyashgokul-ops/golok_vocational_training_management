from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


FEE_GROUPS = (
    "golok_vocational_training_management.group_admin,"
    "golok_vocational_training_management.group_manager,"
    "golok_vocational_training_management.group_admission"
)


class Trade(models.Model):
    _name = "golok.vti.trade"
    _inherit = "golok.vti.unit"
    _description = "Vocational Trade"

    description = fields.Text()
    course_ids = fields.One2many("golok.vti.course", "trade_id", string="Courses")


class Course(models.Model):
    _name = "golok.vti.course"
    _inherit = "golok.vti.unit"
    _description = "Training Course"

    trade_id = fields.Many2one(
        "golok.vti.trade", required=True, check_company=True, ondelete="restrict", index=True,
    )
    description = fields.Text()
    qualification = fields.Char(string="Entry Qualification")
    theory_minutes = fields.Integer(required=True, default=0)
    practical_minutes = fields.Integer(required=True, default=0)
    duration_hours = fields.Float(compute="_compute_duration", string="Total Hours")
    currency_id = fields.Many2one(related="company_id.currency_id")
    fee = fields.Monetary(string="Course Fee", default=0, groups=FEE_GROUPS)
    fee_product_tmpl_id = fields.Many2one(
        "product.template", string="Fee Service Product", groups=FEE_GROUPS,
        check_company=True, ondelete="restrict", domain=[("type", "=", "service")],
        help="Optional service product for future invoicing. The course fee is set separately.",
    )
    curriculum_ids = fields.One2many("golok.vti.curriculum", "course_id", string="Curriculum")
    requirement_ids = fields.One2many(
        "golok.vti.requirement", "course_id", string="Assessment Requirements",
    )

    @api.depends("theory_minutes", "practical_minutes")
    def _compute_duration(self):
        for course in self:
            course.duration_hours = (course.theory_minutes + course.practical_minutes) / 60

    @api.constrains("theory_minutes", "practical_minutes", "fee")
    def _check_values(self):
        for course in self:
            if min(course.theory_minutes, course.practical_minutes) < 0:
                raise ValidationError(_("Training minutes cannot be negative."))
            if not isfinite(course.fee) or course.fee < 0:
                raise ValidationError(_("The course fee must be a non-negative amount."))

    @api.constrains("fee_product_tmpl_id")
    def _check_fee_product(self):
        for course in self:
            if course.fee_product_tmpl_id and course.fee_product_tmpl_id.type != "service":
                raise ValidationError(_("Choose a service product for the fee."))

    @api.constrains("active", "trade_id", "institute_id")
    def _check_parents(self):
        for course in self:
            if course.active and not (course.trade_id.active and course.institute_id.active):
                raise ValidationError(_("Select an active institute and trade."))

    def _check_available(self):
        self.check_access("read")
        for course in self:
            if not course.active:
                raise ValidationError(_("Restore the archived course before using it."))
        self._check_parents()

    def write(self, vals):
        self.check_access("write")
        if set(vals) - {"active"} and any(not course.active for course in self):
            raise ValidationError(_("Restore the archived course before editing it."))
        return super().write(vals)

    def _training_requirements(self):
        """Return detached academic values for a new admission, without financial data."""
        self.ensure_one()
        self._check_available()
        course = self.with_context(active_test=False)
        return {
            "theory_minutes": course.theory_minutes,
            "practical_minutes": course.practical_minutes,
            "units": [
                (u.code, u.name, u.kind, u.mandatory)
                for u in course.curriculum_ids if u.active
            ],
            "assessments": [
                (r.code, r.name, r.kind, r.mandatory, r.max_marks, r.pass_marks)
                for r in course.requirement_ids if r.active
            ],
        }


class CourseItem(models.AbstractModel):
    _name = "golok.vti.course.item"
    _inherit = "golok.vti.configuration"
    _description = "Course Definition Item"
    _order = "sequence, id"

    course_id = fields.Many2one(
        "golok.vti.course", required=True, check_company=True, ondelete="restrict", index=True,
    )
    sequence = fields.Integer(default=10)
    description = fields.Text()
    mandatory = fields.Boolean(default=True)

    @api.model_create_multi
    def create(self, vals_list):
        # Inline rows can belong to a course outside the user's current company.
        self.check_access("create")
        prepared = []
        for vals in vals_list:
            if "company_id" not in vals and vals.get("course_id"):
                course = self.env["golok.vti.course"].browse(vals["course_id"])
                vals = dict(vals, company_id=course.company_id.id)
            prepared.append(vals)
        return super().create(prepared)

    @api.constrains("course_id")
    def _check_course(self):
        self.mapped("course_id")._check_available()

    def write(self, vals):
        self.check_access("write")
        self._check_course()
        if "course_id" in vals and any(item.course_id.id != vals["course_id"] for item in self):
            raise ValidationError(_("Archive this item and create it on the other course."))
        return super().write(vals)


class Curriculum(models.Model):
    _name = "golok.vti.curriculum"
    _inherit = "golok.vti.course.item"
    _description = "Curriculum Unit"

    kind = fields.Selection(
        [("theory", "Theory"), ("practical", "Practical")], required=True, string="Training Type",
    )


class AssessmentRequirement(models.Model):
    _name = "golok.vti.requirement"
    _inherit = "golok.vti.course.item"
    _description = "Assessment Requirement"

    kind = fields.Selection(
        [("theory", "Theory"), ("practical", "Practical"), ("internal", "Internal")],
        required=True, string="Assessment Type",
    )
    max_marks = fields.Float(required=True, default=100)
    pass_marks = fields.Float(required=True, default=40)

    @api.constrains("max_marks", "pass_marks")
    def _check_marks(self):
        for item in self:
            if not isfinite(item.max_marks) or item.max_marks <= 0:
                raise ValidationError(_("Maximum marks must be positive."))
            if not 0 <= item.pass_marks <= item.max_marks:
                raise ValidationError(_("Pass marks must be between zero and maximum marks."))
