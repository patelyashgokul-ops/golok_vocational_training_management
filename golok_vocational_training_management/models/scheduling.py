from datetime import timedelta

from odoo import _, Command, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .admissions import OCCUPIED
from .resources import MANAGERS, MODULE


PLANNERS = f"{MANAGERS},{MODULE}.group_coordinator"
ROSTER_READERS = f"{PLANNERS},{MODULE}.group_viewer"
RESERVED = ("scheduled", "in_progress", "completed")
PLAN_FIELDS = {
    "name", "kind", "batch_id", "instructor_id", "lab_id", "enrollment_ids",
    "planned_start", "planned_end", "company_id",
}


class TrainingSession(models.Model):
    _name = "golok.vti.session"
    _description = "Training Session"
    _order = "planned_start desc, id desc"
    _check_company_auto = True

    name = fields.Char(string="Topic", required=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True, ondelete="restrict",
    )
    kind = fields.Selection([
        ("theory", "Theory"), ("practical", "Practical"), ("additional", "Additional Practical"),
    ], required=True, default="theory", string="Session Type")
    state = fields.Selection([
        ("draft", "Draft"), ("scheduled", "Scheduled"), ("in_progress", "In Progress"),
        ("completed", "Completed"), ("cancelled", "Cancelled"),
    ], required=True, default="draft", readonly=True, index=True, copy=False)
    batch_id = fields.Many2one("golok.vti.batch", required=True, check_company=True, ondelete="restrict", index=True)
    instructor_id = fields.Many2one(
        "golok.vti.instructor", required=True, check_company=True, ondelete="restrict", index=True,
    )
    lab_id = fields.Many2one(
        "golok.vti.lab", string="Laboratory / Workshop", check_company=True, ondelete="restrict", index=True,
    )
    enrollment_ids = fields.Many2many(
        "golok.vti.enrollment", string="Participants", check_company=True, groups=ROSTER_READERS,
    )
    student_ids = fields.Many2many(
        "golok.vti.student", readonly=True, check_company=True, groups=ROSTER_READERS, copy=False,
    )
    participant_count = fields.Integer(compute="_compute_count", compute_sudo=True)
    planned_start = fields.Datetime(required=True)
    planned_end = fields.Datetime(required=True)
    actual_start = fields.Datetime(copy=False)
    actual_end = fields.Datetime(copy=False)
    reserved_start = fields.Datetime(readonly=True, copy=False, index=True)
    reserved_end = fields.Datetime(readonly=True, copy=False, index=True)

    @api.depends("enrollment_ids")
    def _compute_count(self):
        for session in self:
            session.participant_count = len(session.enrollment_ids)

    @api.model
    def _check_conflict(self, field, ids, start, end, session_id=None):
        # Do not leak details of other sessions to a user creating a resource block.
        if self.sudo().search_count([
            ("id", "!=", session_id or 0), ("state", "in", RESERVED),
            (field, "in", ids), ("reserved_start", "<", end), ("reserved_end", ">", start),
        ], limit=1):
            raise ValidationError({
                "instructor_id": _("The instructor already has a session during this time."),
                "lab_id": _("The facility is already booked during this time."),
                "student_ids": _("A participant already has a session during this time."),
            }[field])

    @api.constrains("planned_start", "planned_end", "actual_start", "actual_end", "name")
    def _check_times(self):
        for session in self:
            if not (session.name or "").strip() or session.planned_end <= session.planned_start:
                raise ValidationError(_("Provide a topic and a positive planned duration."))
            if session.actual_end and (not session.actual_start or session.actual_end <= session.actual_start):
                raise ValidationError(_("Actual end must be after actual start."))

    def _check_planner(self, operation):
        self.check_access(operation)
        if not self.env.su and not self.env.user.has_groups(PLANNERS):
            raise AccessError(_("Only training coordinators and institute administrators can schedule sessions."))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_planner("create")
        if any(set(values) - PLAN_FIELDS for values in vals_list):
            raise AccessError(_("Create a draft using planning fields only."))
        clean = self.with_context({
            key: value for key, value in self.env.context.items()
            if not key.startswith("default_") or key[8:] in PLAN_FIELDS
        })
        return super(TrainingSession, clean).create(vals_list).with_env(self.env)

    def _lock_calendar(self):
        # Same acquisition order for every reservation. Each resource row is
        # versioned, preventing a stale repeatable-read snapshot from succeeding.
        self.instructor_id._lock_resources()
        self.lab_id._lock_resources()
        self.enrollment_ids.student_id._lock_resources()
        self.enrollment_ids.lock_for_update(allow_referencing=True)

    def _reserve(self):
        self.ensure_one()
        self._lock_calendar()
        batch = self.batch_id
        batch._check_active()
        batch._check_assignment()
        if self.instructor_id not in batch.instructor_ids:
            raise ValidationError(_("Select an instructor assigned to this batch."))
        roster = self.enrollment_ids
        if not roster:
            raise ValidationError(_("Select at least one participant."))
        students = roster.student_id
        if len(students) != len(roster):
            raise ValidationError(_("A student may participate only once."))
        for enrollment in roster:
            if enrollment.batch_id != batch or enrollment.state not in OCCUPIED:
                raise ValidationError(_("All participants must have active enrollments in this batch."))
            enrollment._validate_target(batch)
        if self.kind != "theory" and not self.lab_id:
            raise ValidationError(_("Practical training requires a laboratory or workshop."))
        if self.lab_id:
            self.lab_id._check_roster_size(len(roster))

        start, end = self.planned_start, self.planned_end
        if self.actual_start:
            if self.actual_end:
                start, end = self.actual_start, self.actual_end
            else:
                if self.actual_start >= end:
                    raise ValidationError(_("Reschedule the session before starting after its planned end."))
                start = min(start, self.actual_start)
        # The institute's timezone, not the current operator's, defines batch dates.
        local = self.with_context(tz=self.company_id.partner_id.tz or "UTC")
        first = fields.Datetime.context_timestamp(local, start).date()
        last = fields.Datetime.context_timestamp(local, end - timedelta(microseconds=1)).date()
        if first < batch.date_start or last > batch.date_end:
            raise ValidationError(_("The session must fall within the batch dates."))
        self.instructor_id._check_slot(start, end, session_id=self.id)
        if self.lab_id:
            self.lab_id._check_slot(start, end, session_id=self.id)
        self._check_conflict("student_ids", students.ids, start, end, self.id)
        super().write({
            "reserved_start": start, "reserved_end": end,
            "student_ids": [Command.set(students.ids)],
        })

    def write(self, vals):
        self._check_planner("write")
        with self.env.cr.savepoint():
            self.lock_for_update()
            for session in self:
                allowed = {
                    "draft": PLAN_FIELDS - {"company_id"},
                    "scheduled": {"name", "planned_start", "planned_end", "instructor_id", "lab_id", "actual_start"},
                    "in_progress": {"actual_start", "actual_end"},
                }.get(session.state, set())
                if set(vals) - allowed:
                    raise AccessError(_("These session fields cannot be changed at this stage."))
                if session.state == "in_progress" and "actual_start" in vals and not vals["actual_start"]:
                    raise ValidationError(_("An in-progress session needs an actual start."))
                if session.state in RESERVED:
                    session._lock_calendar()
            result = super().write(vals)
            for session in self.filtered(lambda s: s.state in RESERVED):
                session._reserve()
            return result

    def _transition(self, states, target):
        self.ensure_one()
        self._check_planner("write")
        with self.env.cr.savepoint():
            self.lock_for_update()
            if self.state not in states:
                raise ValidationError(_("This session transition is not allowed."))
            changes = {"state": target}
            if target == "cancelled":
                if self.state in RESERVED:
                    self._lock_calendar()
                changes.update(reserved_start=False, reserved_end=False)
            else:
                if target == "in_progress" and not self.actual_start:
                    raise ValidationError(_("Enter the actual start before starting the session."))
                if target == "completed" and not (self.actual_start and self.actual_end):
                    raise ValidationError(_("Enter the actual start and end before completion."))
                self._reserve()
            super().write(changes)
        return True

    def action_schedule(self):
        return self._transition(("draft",), "scheduled")

    def action_start(self):
        return self._transition(("scheduled",), "in_progress")

    def action_complete(self):
        return self._transition(("in_progress",), "completed")

    def action_cancel(self):
        return self._transition(("draft", "scheduled", "in_progress"), "cancelled")
