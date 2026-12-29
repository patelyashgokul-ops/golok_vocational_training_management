from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .admissions import OCCUPIED
from .scheduling import MODULE, PLANNERS, ROSTER_READERS


def require_planner(record):
    record.ensure_one()
    record.check_access("read")
    if not record.env.su and not record.env.user.has_groups(PLANNERS):
        raise AccessError(_("Only training coordinators and managers can perform this action."))


class Batch(models.Model):
    _inherit = "golok.vti.batch"

    completed_at = fields.Datetime(readonly=True, copy=False)
    completed_by = fields.Many2one("res.users", readonly=True, copy=False)
    unfinished_count = fields.Integer(compute="_compute_unfinished", groups=ROSTER_READERS)

    @api.depends("enrollment_ids.state")
    def _compute_unfinished(self):
        for batch in self:
            batch.unfinished_count = len(batch.enrollment_ids.filtered(lambda e: e.state in OCCUPIED))

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([dict(v, completed_at=False, completed_by=False) for v in vals_list])

    def write(self, vals):
        if {"completed_at", "completed_by"} & vals.keys():
            raise AccessError(_("Use Complete Batch."))
        return super().write(vals)

    def action_unfinished(self):
        self.ensure_one()
        self.check_access("read")
        if not self.env.su and not self.env.user.has_groups(ROSTER_READERS):
            raise AccessError(_("You cannot review unfinished training."))
        return {"type": "ir.actions.act_window", "name": _("Unfinished Training"),
                "res_model": "golok.vti.enrollment", "view_mode": "list,form",
                "domain": [("batch_id", "=", self.id), ("state", "in", OCCUPIED)]}

    def action_complete_batch(self):
        require_planner(self)
        self._lock_resources()
        if self.completed_at or not self.active:
            raise ValidationError(_("Only an open active batch can be completed."))
        super(Batch, self.sudo()).write({"completed_at": fields.Datetime.now(), "completed_by": self.env.uid})
        return self.action_unfinished()


class Enrollment(models.Model):
    _inherit = "golok.vti.enrollment"

    assessment_ids = fields.One2many("golok.vti.assessment", "enrollment_id", readonly=True, groups=ROSTER_READERS)
    result = fields.Selection([("pending", "Pending"), ("fail", "Fail"), ("pass", "Pass")],
                              compute="_compute_result", groups=ROSTER_READERS)
    marks = fields.Float(compute="_compute_result", groups=ROSTER_READERS)
    maximum = fields.Float(compute="_compute_result", groups=ROSTER_READERS)
    percentage = fields.Float(compute="_compute_result", groups=ROSTER_READERS)

    @api.depends("assessment_ids.approved_id", "assessment_ids.approved_id.score", "requirements")
    def _compute_result(self):
        for enrollment in self:
            rows = enrollment.assessment_ids
            mandatory = rows.filtered("mandatory")
            approved = rows.filtered("approved_id")
            counted = mandatory | approved
            enrollment.marks = sum(approved.approved_id.mapped("score"))
            enrollment.maximum = sum(counted.mapped("max_marks"))
            enrollment.percentage = 100 * enrollment.marks / enrollment.maximum if enrollment.maximum else 0
            if any(a.approved_id and a.approved_id.score < a.pass_marks for a in mandatory):
                enrollment.result = "fail"
            elif (rows and len(rows) == len(enrollment.requirements["assessments"])
                  and not (mandatory - approved) and approved):
                enrollment.result = "pass"
            else:
                enrollment.result = "pending"

    def action_prepare_assessments(self):
        require_planner(self)
        self.lock_for_update()
        specs = (self.requirements or {}).get("assessments")
        if self.state not in (*OCCUPIED, "completed") or not specs or self.assessment_ids:
            raise ValidationError(_("Select a confirmed enrollment with unprepared assessment requirements."))
        self.env["golok.vti.assessment"].sudo().with_context({}).create([
            {"enrollment_id": self.id, "code": code, "name": name, "kind": kind,
             "mandatory": required, "max_marks": maximum, "pass_marks": cutoff}
            for code, name, kind, required, maximum, cutoff in specs
        ])
        return True

    def action_marksheet(self):
        self._check_marksheet()
        return self.env.ref(f"{MODULE}.report_marksheet").report_action(self)

    def _check_marksheet(self):
        self.ensure_one()
        self.check_access("read")
        if not self.env.su and not self.env.user.has_groups(ROSTER_READERS):
            raise AccessError(_("You cannot print marksheets."))
        if not self.assessment_ids or self.state in ("draft", "cancelled"):
            raise ValidationError(_("Prepare assessments on an active enrollment first."))


class Assessment(models.Model):
    _name = "golok.vti.assessment"
    _description = "Enrollment Assessment"
    _order = "id"

    enrollment_id = fields.Many2one("golok.vti.enrollment", required=True, ondelete="restrict", index=True)
    company_id = fields.Many2one(related="enrollment_id.company_id", store=True, index=True)
    batch_id = fields.Many2one(related="enrollment_id.batch_id")
    code = fields.Char(required=True)
    name = fields.Char(required=True)
    kind = fields.Selection([("theory", "Theory"), ("practical", "Practical"), ("internal", "Internal")], required=True)
    mandatory = fields.Boolean()
    max_marks = fields.Float(required=True)
    pass_marks = fields.Float(required=True)
    instructor_id = fields.Many2one("golok.vti.instructor", ondelete="restrict")
    attempt_ids = fields.One2many("golok.vti.attempt", "assessment_id")
    approved_id = fields.Many2one("golok.vti.attempt", ondelete="restrict", readonly=True)
    approved_score = fields.Float(related="approved_id.score")
    _unique_code = models.Constraint("UNIQUE(enrollment_id, code)", "Duplicate assessment.")

    def write(self, vals):
        if set(vals) != {"instructor_id"}:
            raise AccessError(_("Assessment requirements are frozen at admission."))
        for row in self:
            require_planner(row)
            if vals["instructor_id"] not in row.batch_id.instructor_ids.ids:
                raise ValidationError(_("Choose an instructor assigned to the current batch."))
        return super().write(vals)

    def action_attempt(self):
        return self._assign_attempt()

    def action_correction(self):
        require_planner(self)
        return {"type": "ir.actions.act_window", "name": _("Correct Approved Result"),
                "res_model": "golok.vti.result.correction", "view_mode": "form", "target": "new",
                "context": {"default_assessment_id": self.id, "default_previous_id": self.approved_id.id}}

    def _assign_attempt(self, correction=None):
        require_planner(self)
        self.check_access("write")
        self.lock_for_update()
        self.enrollment_id.lock_for_update()
        previous = self.approved_id
        if (self.enrollment_id.state not in (*OCCUPIED, "completed")
                or self.instructor_id not in self.batch_id.instructor_ids or not self.instructor_id.active
                or not self.instructor_id.user_id):
            raise ValidationError(_("Select a current batch instructor with a user on a valid enrollment."))
        if correction and (not previous or previous != correction.previous_id or not correction.reason.strip()):
            raise ValidationError(_("Provide a reason for correcting the current approved result."))
        if self.attempt_ids.filtered(lambda a: a.state != "approved") or (previous and previous.passed and not correction):
            raise ValidationError(_("Finish the open attempt. Only an approved failure can be retaken."))
        attempt = self.env["golok.vti.attempt"].sudo().with_context({}).create({
            "assessment_id": self.id, "batch_id": self.batch_id.id, "instructor_id": self.instructor_id.id,
            "correction_reason": correction.reason.strip() if correction else False,
            "requested_by": self.env.uid if correction else False,
            "previous_id": previous.id, "number": len(self.attempt_ids) + 1,
        })
        return {"type": "ir.actions.act_window", "name": _("Assessment Attempt"),
                "res_model": attempt._name, "res_id": attempt.id, "view_mode": "form"}

    def _approve(self, attempt):
        self.lock_for_update()
        if attempt.assessment_id != self or attempt.previous_id != self.approved_id:
            raise ValidationError(_("This attempt is no longer current."))
        super(Assessment, self).write({"approved_id": attempt.id})
        if attempt.previous_id:
            self.enrollment_id._audit_event(
                "result", f"{self.name} #{attempt.previous_id.number} · {attempt.previous_id.score:g}",
                f"{self.name} #{attempt.number} · {attempt.score:g}",
                attempt.correction_reason or _("Approved reassessment"),
            )


class Attempt(models.Model):
    _name = "golok.vti.attempt"
    _description = "Assessment Attempt"
    _rec_name = "subject"
    _order = "id desc"

    assessment_id = fields.Many2one("golok.vti.assessment", required=True, ondelete="restrict", index=True,
                                    groups=ROSTER_READERS)
    company_id = fields.Many2one(related="assessment_id.company_id", store=True, index=True)
    subject = fields.Char(string="Subject", related="assessment_id.name", store=True)
    learner = fields.Char(string="Learner", related="assessment_id.enrollment_id.student_id.name", store=True)
    reference = fields.Char(string="Reference", related="assessment_id.enrollment_id.name", store=True)
    batch_id = fields.Many2one("golok.vti.batch", required=True, ondelete="restrict", groups=ROSTER_READERS)
    batch_code = fields.Char(string="Batch code", related="batch_id.code", store=True)
    instructor_id = fields.Many2one("golok.vti.instructor", required=True, ondelete="restrict", groups=ROSTER_READERS)
    teacher = fields.Char(string="Teacher", related="instructor_id.name", store=True)
    max_marks = fields.Float(related="assessment_id.max_marks", store=True)
    pass_marks = fields.Float(related="assessment_id.pass_marks", store=True)
    number = fields.Integer(required=True)
    previous_id = fields.Many2one("golok.vti.attempt", ondelete="restrict", groups=ROSTER_READERS)
    score = fields.Float()
    correction_reason = fields.Text(readonly=True)
    requested_by = fields.Many2one("res.users", readonly=True, ondelete="restrict")
    state = fields.Selection([("draft", "Draft"), ("submitted", "Submitted"), ("returned", "Returned"),
                              ("approved", "Approved")], required=True, default="draft")
    submitted_by = fields.Many2one("res.users", ondelete="restrict")
    returned_by = fields.Many2one("res.users", ondelete="restrict")
    approved_by = fields.Many2one("res.users", ondelete="restrict")
    approved_at = fields.Datetime()
    passed = fields.Boolean(compute="_compute_passed")
    can_mark = fields.Boolean(compute="_compute_can_mark")

    _unique_attempt = models.Constraint("UNIQUE(assessment_id, number)", "Duplicate attempt.")
    _one_pending = models.UniqueIndex("(assessment_id) WHERE state <> 'approved'", "An attempt is already open.")

    @api.depends_context("uid")
    def _compute_can_mark(self):
        for attempt in self:
            attempt.can_mark = (self.env.user.has_group(f"{MODULE}.group_instructor")
                                and attempt.sudo().instructor_id.user_id.id == self.env.uid)

    @api.depends("state", "score", "pass_marks")
    def _compute_passed(self):
        for attempt in self:
            attempt.passed = attempt.state == "approved" and attempt.score >= attempt.pass_marks

    def _guard_attempt(self, review=False):
        self.ensure_one()
        self.check_access("write")
        self.lock_for_update()
        if review:
            if not self.env.user.has_group(f"{MODULE}.group_exam") or self.submitted_by.id == self.env.uid:
                raise AccessError(_("A separate examination officer must review this submission."))
            if self.state != "submitted":
                raise ValidationError(_("Only submitted marks may be reviewed."))
        elif not self.can_mark or self.state not in ("draft", "returned"):
            raise AccessError(_("Only the assigned instructor may enter draft or returned marks."))
        enrollment = self.sudo().assessment_id.enrollment_id
        enrollment.lock_for_update()
        if enrollment.state == "cancelled":
            raise ValidationError(_("This enrollment has been cancelled."))

    def write(self, vals):
        if set(vals) != {"score"}:
            raise AccessError(_("Use the assessment workflow to change an attempt."))
        self._guard_attempt()
        score = vals["score"]
        if type(score) not in (float, int) or not isfinite(score) or not 0 <= score <= self.max_marks:
            raise ValidationError(_("Marks must be between zero and the maximum."))
        return super().write(vals)

    def action_submit(self):
        self._guard_attempt()
        return super().write({"state": "submitted", "submitted_by": self.env.uid})

    def action_return(self):
        self._guard_attempt(review=True)
        return super().write({"state": "returned", "returned_by": self.env.uid})

    def action_approve(self):
        self._guard_attempt(review=True)
        with self.env.cr.savepoint():
            super().write({"state": "approved", "approved_at": fields.Datetime.now(), "approved_by": self.env.uid})
            self.sudo().assessment_id._approve(self.sudo())
        return True


class Marksheet(models.AbstractModel):
    _name = "report.golok_vocational_training_management.marksheet"
    _description = "Student Marksheet"

    def _get_report_values(self, docids, data=None):
        records = self.env["golok.vti.enrollment"].browse(docids)
        for enrollment in records:
            enrollment._check_marksheet()
        return {"doc_ids": records.ids, "doc_model": records._name, "docs": records}
