from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .resources import MANAGERS, MODULE


ADMISSIONS = f"{MANAGERS},{MODULE}.group_admission"
OCCUPIED = ("confirmed", "in_progress")
STATES = [
    ("draft", "Draft"), ("confirmed", "Confirmed"),
    ("in_progress", "In Progress"), ("completed", "Training Completed"), ("cancelled", "Cancelled"),
]


class Student(models.Model):
    _name = "golok.vti.student"
    _inherit = "golok.vti.resource"
    _description = "Vocational Student"
    _rec_names_search = ["name", "code"]

    name = fields.Char(related="partner_id.name", store=True, required=False, readonly=True)
    partner_id = fields.Many2one(
        "res.partner", string="Contact", required=True, check_company=True, ondelete="restrict",
    )
    document_ids = fields.One2many("golok.vti.document", "student_id", groups=ADMISSIONS)
    enrollment_ids = fields.One2many("golok.vti.enrollment", "student_id", readonly=True)
    enrollment_count = fields.Integer(compute="_compute_enrollment_count")
    _unique_partner = models.Constraint(
        "UNIQUE(company_id, partner_id)", "This contact already has a student ID in this company.",
    )

    @api.depends("enrollment_ids")
    def _compute_enrollment_count(self):
        for student in self:
            student.enrollment_count = len(student.enrollment_ids)

    def action_enrollments(self):
        return self._related_action("enrollment", "student_id")

    @api.constrains("partner_id", "institute_id", "active")
    def _check_identity(self):
        for student in self.filtered("active"):
            if not student.partner_id.active or not student.institute_id.active:
                raise ValidationError(_("Choose an active contact and institute."))

    def write(self, vals):
        if {"partner_id", "code", "name", "enrollment_ids"} & vals.keys():
            raise ValidationError(_("The student identity and enrollment history are protected."))
        return super().write(vals)


class StudentDocument(models.Model):
    _name = "golok.vti.document"
    _description = "Student Document"
    _check_company_auto = True

    student_id = fields.Many2one("golok.vti.student", required=True, ondelete="restrict", index=True)
    company_id = fields.Many2one(related="student_id.company_id", store=True, index=True)
    name = fields.Char(string="File Name", required=True)
    file = fields.Binary(attachment=True, required=True)
    active = fields.Boolean(default=True)

    @api.constrains("student_id")
    def _check_student(self):
        self.student_id.check_access("read")

    def write(self, vals):
        if "student_id" in vals or "company_id" in vals:
            raise ValidationError(_("A document cannot be reassigned."))
        return super().write(vals)


class Batch(models.Model):
    _inherit = "golok.vti.batch"

    enrollment_ids = fields.One2many("golok.vti.enrollment", "batch_id", readonly=True)
    occupied_places = fields.Integer(compute="_compute_places", compute_sudo=True)
    available_places = fields.Integer(compute="_compute_places", compute_sudo=True)

    @api.depends("capacity", "enrollment_ids.state")
    def _compute_places(self):
        counts = dict(self.env["golok.vti.enrollment"]._read_group(
            [("batch_id", "in", self.ids), ("state", "in", OCCUPIED)],
            ["batch_id"], ["__count"],
        ))
        for batch in self:
            batch.occupied_places = counts.get(batch, 0)
            batch.available_places = batch.capacity - batch.occupied_places

    def _reserve_place(self):
        self.ensure_one()
        self._lock_resources()
        if self.completed_at:
            raise ValidationError(_("This batch is closed to new admissions and transfers."))
        # Count all consumers after locking, without exposing student details.
        occupied = self.env["golok.vti.enrollment"].sudo().search_count([
            ("batch_id", "=", self.id), ("state", "in", OCCUPIED),
        ])
        # Admissions may validate instructor eligibility but cannot read profiles.
        self.sudo()._check_active()
        self.sudo()._check_assignment()
        if self._remaining_places(occupied) < 1:
            raise ValidationError(_("No seats are available in this batch."))

    def action_enrollments(self):
        action = self._related_action("enrollment", "batch_id")
        action["domain"].append(("state", "in", OCCUPIED))
        return action

    def write(self, vals):
        if {"capacity", "course_id"} & vals.keys():
            self.check_access("write")
            self._lock_resources()
            for batch in self:
                if "capacity" in vals and vals["capacity"] < batch.occupied_places:
                    raise ValidationError(_("Capacity cannot be lower than the occupied seat count."))
                if vals.get("course_id", batch.course_id.id) != batch.course_id.id and (
                    batch.sudo().enrollment_ids or self.env["golok.vti.history"].sudo().search_count([
                        "|", ("source_id", "=", batch.id), ("destination_id", "=", batch.id),
                    ], limit=1)
                ):
                    raise ValidationError(_("A batch with enrollment history cannot change course."))
        return super().write(vals)


class Enrollment(models.Model):
    _name = "golok.vti.enrollment"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _description = "Student Enrollment"
    _check_company_auto = True
    _order = "id desc"

    name = fields.Char(required=True, readonly=True, copy=False)
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company,
                                 required=True, ondelete="restrict", index=True)
    student_id = fields.Many2one("golok.vti.student", required=True, check_company=True,
                                 ondelete="restrict", index=True)
    batch_id = fields.Many2one("golok.vti.batch", string="Current Batch", required=True,
                               check_company=True, ondelete="restrict", index=True)
    course_id = fields.Many2one("golok.vti.course", readonly=True, required=True,
                                check_company=True, ondelete="restrict")
    state = fields.Selection(STATES, default="draft", required=True, readonly=True, copy=False)
    confirmed_at = fields.Datetime(readonly=True, copy=False)
    confirmed_by = fields.Many2one("res.users", readonly=True, copy=False)
    course_title = fields.Char(readonly=True, copy=False)
    theory_minutes = fields.Integer(readonly=True, copy=False)
    practical_minutes = fields.Integer(readonly=True, copy=False)
    requirements = fields.Json(readonly=True, copy=False)
    policy = fields.Json(readonly=True, copy=False)
    fee = fields.Monetary(string="Agreed Fee", readonly=True, groups=ADMISSIONS, copy=False)
    currency_id = fields.Many2one("res.currency", readonly=True, copy=False, ondelete="restrict")
    fee_product_tmpl_id = fields.Many2one("product.template", readonly=True, copy=False,
                                          ondelete="restrict", groups=ADMISSIONS)
    history_ids = fields.One2many("golok.vti.history", "enrollment_id", readonly=True)
    terms_summary = fields.Text(compute="_compute_terms_summary")

    @api.depends("policy", "requirements")
    def _compute_terms_summary(self):
        for enrollment in self:
            policy = enrollment.policy or {}
            requirements = enrollment.requirements or {}
            lines = [
                _("Minimum attendance: %s%%", policy.get("minimum_attendance", 0)),
                _("Fee clearance required") if policy.get("require_fee_clearance") else _("Fee clearance optional"),
            ]
            for key, title in (("units", _("Curriculum")), ("assessments", _("Assessments"))):
                lines.append(title)
                for code, name, kind, mandatory, *marks in requirements.get(key, []):
                    rule = _("Required") if mandatory else _("Optional")
                    cutoff = _(" · Pass %s/%s", marks[1], marks[0]) if marks else ""
                    lines.append(f"{code} · {name} · {kind} · {rule}{cutoff}")
            enrollment.terms_summary = "\n".join(lines)
    _unique_reference = models.Constraint("UNIQUE(company_id, name)", "Duplicate enrollment ID.")
    _one_live_course = models.UniqueIndex(
        "(student_id, course_id) WHERE state IN ('confirmed', 'in_progress')",
        "This student is already enrolled in the course.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access("create")
        inputs = {"company_id", "student_id", "batch_id"}
        defaults = self.default_get(list(inputs))
        prepared = []
        for values in vals_list:
            if set(values) - inputs:
                raise AccessError(_("Create a draft with only company, student and batch."))
            vals = {**defaults, **values}
            batch = self.env["golok.vti.batch"].browse(vals.get("batch_id"))
            if not batch or not vals.get("student_id"):
                raise ValidationError(_("Select a student and batch."))
            batch.check_access("read")
            number = self.env["ir.sequence"].with_company(batch.company_id).next_by_code(self._name)
            if not number:
                raise ValidationError(_("Missing enrollment sequence."))
            vals.update(name=f"{batch.company_id.id}-{number}", course_id=batch.course_id.id, state="draft")
            prepared.append(vals)
        # Only allow the three input defaults, including when called through RPC.
        clean = self.with_context({k: v for k, v in self.env.context.items() if not k.startswith("default_")})
        records = super(Enrollment, clean).create(prepared).with_env(self.env)
        for enrollment in records:
            enrollment._validate_target(enrollment.batch_id)
            enrollment._record_event("created", destination=enrollment.batch_id)
        return records

    def write(self, vals):
        self.check_access("write")
        if set(vals) - {"student_id", "batch_id"} or any(e.state != "draft" for e in self):
            raise AccessError(_("Use enrollment actions to change confirmed terms, status or batch."))
        self.lock_for_update()
        if "batch_id" in vals:
            batch = self.env["golok.vti.batch"].browse(vals["batch_id"])
            vals = dict(vals, course_id=batch.course_id.id)
        result = super().write(vals)
        for enrollment in self:
            enrollment._validate_target(enrollment.batch_id)
        return result

    def _validate_target(self, target):
        self.ensure_one()
        target.ensure_one()
        target.check_access("read")
        self.student_id.check_access("read")
        self.student_id._check_active()
        target._check_active()
        self.course_id._check_available()
        if not self.student_id.partner_id.active or not target.year_id.active:
            raise ValidationError(_("The student contact and academic year must be active."))
        if target.company_id != self.company_id or target.course_id != self.course_id:
            raise ValidationError(_("Select a batch in the same company and course."))

    def _guard(self, allowed, groups=ADMISSIONS):
        self.ensure_one()
        self.check_access("write")
        if not self.env.su and not self.env.user.has_groups(groups):
            raise AccessError(_("You do not have permission for this action."))
        self.lock_for_update()
        if self.state not in allowed:
            raise ValidationError(_("This action is unavailable in the current enrollment state."))

    def _record_event(self, event, source=None, destination=None, reason=None):
        self.ensure_one()
        # No role can create or edit audit rows directly. Never accept actor or date from a client.
        self.env["golok.vti.history"].sudo().with_context({}).create({
            "enrollment_id": self.id, "event": event, "actor_id": self.env.uid,
            "event_at": fields.Datetime.now(), "source_id": source.id if source else False,
            "destination_id": destination.id if destination else False, "reason": reason,
        })

    def action_confirm(self):
        self._guard(("draft",))
        self._validate_target(self.batch_id)
        if self.search_count([
            ("student_id", "=", self.student_id.id), ("course_id", "=", self.course_id.id),
            ("state", "in", OCCUPIED),
        ], limit=1):
            raise ValidationError(_("This student already has an active enrollment in this course."))
        self.batch_id._reserve_place()
        course = self.course_id
        requirements = course._training_requirements()
        super().write({
            "state": "confirmed", "confirmed_at": fields.Datetime.now(), "confirmed_by": self.env.uid,
            "course_title": course.name, "requirements": requirements,
            "theory_minutes": course.theory_minutes, "practical_minutes": course.practical_minutes,
            "policy": self.batch_id.institute_id._policy_defaults(),
            "fee": course.fee, "currency_id": course.currency_id.id,
            "fee_product_tmpl_id": course.fee_product_tmpl_id.id,
        })
        self._record_event("confirmed", destination=self.batch_id)
        return True

    def action_start(self):
        self._guard(("confirmed",))
        self._validate_target(self.batch_id)
        super().write({"state": "in_progress"})
        self._record_event("started", destination=self.batch_id)
        return True

    def action_complete_training(self):
        self.ensure_one()
        self.check_access("read")
        if not self.env.su and not self.env.user.has_groups(f"{MANAGERS},{MODULE}.group_coordinator"):
            raise AccessError(_("Only training coordinators and managers may confirm completion."))
        enrollment = self.sudo()
        enrollment.lock_for_update()
        if enrollment.state != "in_progress":
            raise ValidationError(_("Start training before confirming completion."))
        enrollment._check_required_minutes()
        enrollment.batch_id._lock_resources()
        super(Enrollment, enrollment).write({"state": "completed"})
        self._record_event("completed", destination=self.batch_id)
        return True

    def action_cancel(self):
        self._guard(("draft", *OCCUPIED))
        self.batch_id._lock_resources()
        super().write({"state": "cancelled"})
        self._record_event("cancelled", source=self.batch_id)
        return True

    def action_transfer(self):
        self._guard(OCCUPIED, f"{MODULE}.group_admin")
        return {
            "type": "ir.actions.act_window", "name": _("Transfer Batch"),
            "res_model": "golok.vti.transfer.wizard", "view_mode": "form", "target": "new",
            "context": {"default_enrollment_id": self.id, "default_source_id": self.batch_id.id},
        }

    def _transfer(self, source, destination, reason):
        self._guard(OCCUPIED, f"{MODULE}.group_admin")
        if source != self.batch_id or destination == source or not (reason or "").strip():
            raise ValidationError(_("Check the current batch, select a different batch and provide a reason."))
        self._validate_target(destination)
        source._lock_resources()
        destination._reserve_place()
        super().write({"batch_id": destination.id})
        self._record_event("transferred", source, destination, reason.strip())
        self._audit_event("transfer", source.code, destination.code, reason.strip())


class EnrollmentHistory(models.Model):
    _name = "golok.vti.history"
    _description = "Enrollment History"
    _order = "id desc"
    _rec_name = "event"

    enrollment_id = fields.Many2one("golok.vti.enrollment", required=True, ondelete="restrict", index=True)
    company_id = fields.Many2one(related="enrollment_id.company_id", store=True, index=True)
    event = fields.Selection([
        ("created", "Created"), ("confirmed", "Confirmed"), ("started", "Started"),
        ("transferred", "Transferred"), ("completed", "Training Completed"), ("cancelled", "Cancelled"),
    ], required=True)
    source_id = fields.Many2one("golok.vti.batch", ondelete="restrict")
    destination_id = fields.Many2one("golok.vti.batch", ondelete="restrict")
    actor_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    event_at = fields.Datetime(required=True)
    reason = fields.Text()


class TransferWizard(models.TransientModel):
    _name = "golok.vti.transfer.wizard"
    _description = "Transfer Enrollment"

    enrollment_id = fields.Many2one("golok.vti.enrollment", required=True, readonly=True)
    company_id = fields.Many2one(related="enrollment_id.company_id", store=True)
    course_id = fields.Many2one(related="enrollment_id.course_id")
    source_id = fields.Many2one("golok.vti.batch", required=True, readonly=True, check_company=True)
    destination_id = fields.Many2one("golok.vti.batch", required=True, check_company=True)
    reason = fields.Text(required=True)

    @api.constrains("enrollment_id", "source_id", "destination_id")
    def _check_transfer_company(self):
        for wizard in self:
            batches = wizard.source_id | wizard.destination_id
            batches.check_access("read")
            if any(batch.company_id != wizard.enrollment_id.company_id for batch in batches):
                raise ValidationError(_("Both batches must belong to the enrollment company."))

    def action_apply(self):
        self.ensure_one()
        self.check_access("write")
        self.enrollment_id._transfer(self.source_id, self.destination_id, self.reason)
        return {"type": "ir.actions.act_window_close"}
