from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class Configuration(models.AbstractModel):
    _name = "golok.vti.configuration"
    _description = "Vocational Training Configuration"
    _check_company_auto = True
    _order = "name, id"

    name = fields.Char(required=True)
    code = fields.Char(required=True, copy=False, default="/", help="Leave / for automatic numbering.")
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True,
        ondelete="restrict",
    )
    active = fields.Boolean(default=True)

    _unique_code = models.Constraint(
        "UNIQUE(company_id, code)", "This code is already used in the company."
    )

    @api.model
    def _normalize_code(self, code):
        value = (code or "").strip().upper()
        if not value or value == "/":
            raise ValidationError(_("Enter a valid code."))
        return value

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access("create")
        defaults = self.default_get(["company_id", "code"])
        prepared = []
        for values in vals_list:
            vals = {**defaults, **values}
            if not vals.get("company_id"):
                raise ValidationError(_("Select a company."))
            company = self.env["res.company"].browse(vals["company_id"])
            if vals.get("code") == "/":
                number = self.env["ir.sequence"].with_company(company).next_by_code(self._name)
                if not number:
                    raise ValidationError(_("Missing configuration sequence."))
                vals["code"] = f"{company.id}-{number}"
            vals["code"] = self._normalize_code(vals.get("code"))
            prepared.append(vals)
        return super().create(prepared)

    def write(self, vals):
        self.check_access("write")
        if "company_id" in vals and any(r.company_id.id != vals["company_id"] for r in self):
            raise ValidationError(_("The company cannot be changed after creation."))
        if "code" in vals:
            vals = dict(vals, code=self._normalize_code(vals["code"]))
        return super().write(vals)


class Institute(models.Model):
    _name = "golok.vti.institute"
    _inherit = ["golok.vti.configuration", "mail.thread", "mail.activity.mixin"]
    _description = "Training Institute"

    _one_per_company = models.Constraint(
        "UNIQUE(company_id)", "An institute already exists for this company. Check archived records."
    )

    minimum_attendance = fields.Float(string="Minimum Attendance (%)", tracking=True, required=True, default=0)
    require_fee_clearance = fields.Boolean(string="Require Fee Clearance", tracking=True)

    @api.constrains("minimum_attendance")
    def _check_attendance(self):
        for institute in self:
            if not 0 <= institute.minimum_attendance <= 100:
                raise ValidationError(_("Minimum attendance must be between 0 and 100 percent."))

    def _policy_defaults(self):
        self.ensure_one()
        return {
            "minimum_attendance": self.minimum_attendance,
            "require_fee_clearance": self.require_fee_clearance,
            "require_practical_minutes": True,
            "require_approved_passes": True,
        }


class InstituteUnit(models.AbstractModel):
    _name = "golok.vti.unit"
    _inherit = "golok.vti.configuration"
    _description = "Institute Configuration Item"

    @api.model
    def _default_institute(self):
        return self.env["golok.vti.institute"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )

    institute_id = fields.Many2one(
        "golok.vti.institute", required=True, check_company=True, ondelete="restrict",
        default=_default_institute,
    )

    @api.onchange("company_id")
    def _onchange_company(self):
        if self.company_id and self.company_id != self.institute_id.company_id:
            self.institute_id = self.with_company(self.company_id)._default_institute()

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access("create")
        prepared = []
        for values in vals_list:
            company_id = values.get("company_id", self.env.context.get("default_company_id"))
            if company_id and "institute_id" not in values and "default_institute_id" not in self.env.context:
                institute = self.with_company(company_id)._default_institute()
                values = dict(values, institute_id=institute.id)
            prepared.append(values)
        return super().create(prepared)


class AcademicYear(models.Model):
    _name = "golok.vti.year"
    _inherit = "golok.vti.unit"
    _description = "Academic Year"
    _order = "date_start desc, id desc"

    date_start = fields.Date(required=True)
    date_end = fields.Date(required=True)
    period_ids = fields.One2many("golok.vti.period", "year_id")

    @api.constrains("date_start", "date_end")
    def _check_dates(self):
        for year in self:
            if year.date_start > year.date_end:
                raise ValidationError(_("The academic year ends before it starts."))
            year.with_context(active_test=False).period_ids._check_dates()


class AcademicPeriod(models.Model):
    _name = "golok.vti.period"
    _inherit = "golok.vti.unit"
    _description = "Academic Period"
    _order = "date_start, id"

    year_id = fields.Many2one("golok.vti.year", required=True, check_company=True, ondelete="restrict")
    date_start = fields.Date(required=True)
    date_end = fields.Date(required=True)

    @api.constrains("year_id", "date_start", "date_end")
    def _check_dates(self):
        for period in self:
            year = period.year_id
            if not year.date_start <= period.date_start <= period.date_end <= year.date_end:
                raise ValidationError(_("Period dates must be ordered and fall inside the academic year."))


class Department(models.Model):
    _name = "golok.vti.department"
    _inherit = "golok.vti.unit"
    _description = "Training Department"


class Category(models.Model):
    _name = "golok.vti.category"
    _inherit = "golok.vti.unit"
    _description = "Training Category"

    department_id = fields.Many2one(
        "golok.vti.department", required=True, check_company=True, ondelete="restrict",
    )
