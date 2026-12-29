from odoo import _, Command, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .admissions import OCCUPIED
from .scheduling import MODULE, PLANNERS, ROSTER_READERS


STATUS = [("present", "Present"), ("late", "Late"), ("absent", "Absent"), ("excused", "Excused")]
TEACHERS = f"{PLANNERS},{MODULE}.group_instructor"


def check_minutes(env, status, minutes, duration):
    if not status:
        raise ValidationError(env._("Record attendance for every participant."))
    if status in ("absent", "excused"):
        if minutes:
            raise ValidationError(env._("Absent and excused students must have zero minutes."))
    elif not 0 < minutes <= duration:
        raise ValidationError(env._("Attended minutes must be positive and within the actual session duration."))


class TrainingSession(models.Model):
    _inherit = "golok.vti.session"

    attendance_ids = fields.One2many("golok.vti.attendance", "session_id", readonly=True,
                                     groups=f"{TEACHERS},{MODULE}.group_viewer")
    actual_minutes = fields.Integer(compute="_compute_actual_minutes", store=True)

    @api.depends("actual_start", "actual_end")
    def _compute_actual_minutes(self):
        for session in self:
            session.actual_minutes = (
                int((session.actual_end - session.actual_start).total_seconds() // 60)
                if session.actual_start and session.actual_end else 0
            )

    def _teaching_record(self):
        self.ensure_one()
        self.check_access("write")
        if self.env.su or self.env.user.has_groups(PLANNERS):
            return self
        if (not self.env.user.has_group(f"{MODULE}.group_instructor")
                or self.instructor_id.user_id != self.env.user):
            raise AccessError(_("Only the assigned instructor can manage this session."))
        # The planner's reservation checks require restricted student and lab
        # records. Elevate only after checking assignment, company and operation.
        return self.sudo()

    def write(self, vals):
        if self.env.su or self.env.user.has_groups(PLANNERS):
            target = self
        else:
            if set(vals) - {"actual_start", "actual_end"}:
                raise AccessError(_("Instructors may only record actual session times."))
            target = self._teaching_record()
        with self.env.cr.savepoint():
            result = super(TrainingSession, target).write(vals)
            if {"actual_start", "actual_end"} & vals.keys():
                for session in target:
                    for line in session.attendance_ids.filtered("status"):
                        check_minutes(self.env, line.status, line.minutes, session.actual_minutes)
            return result

    def action_start(self):
        session = self._teaching_record()
        with self.env.cr.savepoint():
            super(TrainingSession, session).action_start()
            session._prepare_attendance()
        return True

    def _prepare_attendance(self):
        self.ensure_one()
        self.lock_for_update()
        if self.state != "in_progress":
            raise ValidationError(_("Start the session before taking attendance."))
        missing = self.sudo().enrollment_ids - self.sudo().attendance_ids.enrollment_id
        if missing:
            self.env["golok.vti.attendance"].sudo().with_context({}).create([
                {"session_id": self.id, "enrollment_id": enrollment.id,
                 "student_id": enrollment.student_id.id} for enrollment in missing
            ])

    def action_attendance(self):
        self.ensure_one()
        self.check_access("read")
        self.env["golok.vti.attendance"].check_access("read")
        if self.state == "in_progress" and self.has_access("write"):
            self._teaching_record()._prepare_attendance()
        action = self.env["ir.actions.actions"]._for_xml_id(f"{MODULE}.action_attendance")
        action["domain"] = [("session_id", "=", self.id)]
        return action

    def action_complete(self):
        session = self._teaching_record()
        session.lock_for_update()
        if session.state != "in_progress" or session.actual_minutes <= 0:
            raise ValidationError(_("Completion requires an in-progress session with valid actual times."))
        lines = session.attendance_ids
        if not lines or set(lines.enrollment_id.ids) != set(session.enrollment_ids.ids):
            raise ValidationError(_("Attendance must match the full scheduled roster."))
        lines._validate_lines()
        return super(TrainingSession, session).action_complete()


class Attendance(models.Model):
    _name = "golok.vti.attendance"
    _description = "Training Attendance"
    _order = "session_id desc, id"
    _rec_name = "student_name"
    _check_company_auto = True

    session_id = fields.Many2one("golok.vti.session", required=True, readonly=True,
                                  index=True, ondelete="restrict")
    company_id = fields.Many2one(related="session_id.company_id", store=True, index=True)
    enrollment_id = fields.Many2one("golok.vti.enrollment", required=True, readonly=True,
                                     index=True, ondelete="restrict", check_company=True, groups=ROSTER_READERS)
    student_id = fields.Many2one("golok.vti.student", required=True, readonly=True,
                                  ondelete="restrict", check_company=True, groups=ROSTER_READERS)
    student_name = fields.Char(related="student_id.name", store=True, groups=f"{TEACHERS},{MODULE}.group_viewer")
    student_code = fields.Char(related="student_id.code", store=True, groups=f"{TEACHERS},{MODULE}.group_viewer")
    state = fields.Selection(related="session_id.state")
    kind = fields.Selection(related="session_id.kind")
    actual_minutes = fields.Integer(related="session_id.actual_minutes")
    status = fields.Selection(STATUS)
    minutes = fields.Integer(string="Attended Minutes")
    credited_minutes = fields.Integer(compute="_compute_credit", store=True)

    _unique_student = models.Constraint(
        "UNIQUE(session_id, student_id)", "Each student may appear only once per session.",
    )
    _unique_enrollment = models.Constraint(
        "UNIQUE(session_id, enrollment_id)", "This enrollment already has attendance for the session.",
    )

    @api.depends("session_id.state", "minutes", "status")
    def _compute_credit(self):
        for line in self:
            line.credited_minutes = (
                line.minutes if line.session_id.state == "completed" and line.status in ("present", "late") else 0
            )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError(_("Attendance is generated from the scheduled roster."))
        for vals in vals_list:
            session = self.env["golok.vti.session"].browse(vals["session_id"])
            enrollment = self.env["golok.vti.enrollment"].browse(vals["enrollment_id"])
            if (session.state != "in_progress" or enrollment not in session.enrollment_ids
                    or vals.get("student_id") != enrollment.student_id.id):
                raise ValidationError(_("This enrollment is not assigned to the session."))
        return super().create(vals_list)

    def _validate_lines(self):
        for line in self.sudo():
            if (line.enrollment_id not in line.session_id.enrollment_ids
                    or line.student_id != line.enrollment_id.student_id):
                raise ValidationError(_("Attendance does not match the scheduled enrollment."))
            check_minutes(self.env, line.status, line.minutes, line.actual_minutes)

    def _lock_entries(self):
        self.check_access("write")
        sessions = self.session_id
        sessions.lock_for_update(allow_referencing=True)
        # Version the session row so completion and concurrent edits cannot
        # validate different attendance snapshots under repeatable read.
        if sessions:
            self.env.cr.execute(
                "UPDATE golok_vti_session SET write_date = write_date WHERE id IN %s", [tuple(sessions.ids)],
            )
        self.lock_for_update()

    def write(self, vals):
        if set(vals) - {"status", "minutes"}:
            raise AccessError(_("Attendance identity and credited minutes are protected."))
        if isinstance(vals.get("minutes"), float) and not vals["minutes"].is_integer():
            raise ValidationError(_("Record attendance in whole minutes."))
        self._lock_entries()
        for line in self:
            line.session_id._teaching_record()
            if line.state != "in_progress":
                raise AccessError(_("Use a reasoned correction for completed attendance."))
        with self.env.cr.savepoint():
            result = super().write(vals)
            self._validate_lines()
        return result

    def _check_correction(self):
        self.ensure_one()
        self.check_access("write")
        if not self.env.su and not self.env.user.has_groups(PLANNERS):
            raise AccessError(_("Only training coordinators and administrators may correct attendance."))
        if self.state != "completed":
            raise ValidationError(_("Only completed attendance can be corrected."))

    def action_correct(self):
        self._check_correction()
        return {
            "type": "ir.actions.act_window", "name": _("Correct Attendance"),
            "res_model": "golok.vti.correction.wizard", "view_mode": "form", "target": "new",
            "context": {"default_line_id": self.id, "default_status": self.status,
                        "default_minutes": self.minutes},
        }

    def _correct(self, status, minutes, reason):
        self._check_correction()
        self._lock_entries()
        if not (reason or "").strip() or (status, minutes) == (self.status, self.minutes):
            raise ValidationError(_("Change the attendance and provide a correction reason."))
        check_minutes(self.env, status, minutes, self.actual_minutes)
        with self.env.cr.savepoint():
            before = f"{self.session_id.name} · {self.status} · {self.minutes} min"
            self.env["golok.vti.attendance.audit"].sudo().with_context({}).create({
                "line_id": self.id, "actor_id": self.env.uid, "reason": reason.strip(),
                "old_status": self.status, "old_minutes": self.minutes,
                "new_status": status, "new_minutes": minutes,
            })
            super().write({"status": status, "minutes": minutes})
            self._validate_lines()
            self.enrollment_id._audit_event("attendance", before, f"{status} · {minutes} min", reason.strip())


class AttendanceAudit(models.Model):
    _name = "golok.vti.attendance.audit"
    _description = "Attendance Correction History"
    _order = "id desc"

    line_id = fields.Many2one("golok.vti.attendance", required=True, ondelete="restrict")
    company_id = fields.Many2one(related="line_id.company_id", store=True)
    session_id = fields.Many2one(related="line_id.session_id")
    actor_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    old_status = fields.Selection(STATUS, required=True)
    new_status = fields.Selection(STATUS, required=True)
    old_minutes = fields.Integer(required=True)
    new_minutes = fields.Integer(required=True)
    reason = fields.Text(required=True)


class CorrectionWizard(models.TransientModel):
    _name = "golok.vti.correction.wizard"
    _description = "Correct Attendance"

    line_id = fields.Many2one("golok.vti.attendance", required=True, readonly=True)
    company_id = fields.Many2one(related="line_id.company_id", store=True)
    status = fields.Selection(STATUS, required=True)
    minutes = fields.Integer(required=True)
    reason = fields.Text(required=True)

    def action_apply(self):
        self.ensure_one()
        self.check_access("write")
        self.line_id._correct(self.status, self.minutes, self.reason)
        return {"type": "ir.actions.act_window_close"}


class Enrollment(models.Model):
    _inherit = "golok.vti.enrollment"

    attendance_ids = fields.One2many("golok.vti.attendance", "enrollment_id", readonly=True,
                                     groups=ROSTER_READERS)
    theory_done = fields.Integer(string="Theory Completed (min)", compute="_compute_progress", store=True)
    practical_done = fields.Integer(string="Practical Completed (min)", compute="_compute_progress", store=True)
    theory_remaining = fields.Integer(string="Theory Remaining (min)", compute="_compute_progress", store=True)
    practical_remaining = fields.Integer(string="Practical Remaining (min)", compute="_compute_progress", store=True)
    practical_hours = fields.Float(string="Practical Hours", compute="_compute_progress", store=True)
    theory_hours = fields.Float(string="Theory Hours", compute="_compute_progress", store=True)

    @api.depends("attendance_ids.credited_minutes", "attendance_ids.session_id.kind",
                 "theory_minutes", "practical_minutes")
    def _compute_progress(self):
        for enrollment in self:
            theory = practical = 0
            for line in enrollment.attendance_ids:
                if line.session_id.kind == "theory":
                    theory += line.credited_minutes
                else:
                    practical += line.credited_minutes
            enrollment.theory_done = theory
            enrollment.practical_done = practical
            enrollment.theory_remaining = max(0, enrollment.theory_minutes - theory)
            enrollment.practical_remaining = max(0, enrollment.practical_minutes - practical)
            enrollment.theory_hours = theory / 60
            enrollment.practical_hours = practical / 60

    def _check_required_minutes(self):
        for enrollment in self:
            if enrollment.theory_remaining or enrollment.practical_remaining:
                raise ValidationError(_("Required theory and practical training must both be completed."))

    def action_additional(self):
        self.check_access("read")
        self.env["golok.vti.additional.wizard"].check_access("create")
        if not self or len(self.batch_id) != 1 or any(e.state not in OCCUPIED for e in self):
            raise ValidationError(_("Select active enrollments from a single batch."))
        return {
            "type": "ir.actions.act_window", "name": _("Schedule Additional Training"),
            "res_model": "golok.vti.additional.wizard", "view_mode": "form", "target": "new",
            "context": {"default_batch_id": self.batch_id.id, "default_enrollment_ids": [Command.set(self.ids)]},
        }


class Instructor(models.Model):
    _inherit = "golok.vti.instructor"

    session_ids = fields.One2many("golok.vti.session", "instructor_id", readonly=True)
    teaching_minutes = fields.Integer(compute="_compute_teaching", store=True)
    teaching_hours = fields.Float(compute="_compute_teaching", store=True)

    @api.depends("session_ids.state", "session_ids.actual_minutes")
    def _compute_teaching(self):
        for instructor in self:
            instructor.teaching_minutes = sum(
                s.actual_minutes for s in instructor.session_ids if s.state == "completed"
            )
            instructor.teaching_hours = instructor.teaching_minutes / 60


class AdditionalWizard(models.TransientModel):
    _name = "golok.vti.additional.wizard"
    _description = "Additional Practical Training"
    _check_company_auto = True

    batch_id = fields.Many2one("golok.vti.batch", required=True, readonly=True)
    company_id = fields.Many2one(related="batch_id.company_id", store=True)
    enrollment_ids = fields.Many2many("golok.vti.enrollment", required=True, check_company=True)
    instructor_id = fields.Many2one("golok.vti.instructor", required=True, check_company=True)
    lab_id = fields.Many2one("golok.vti.lab", required=True, check_company=True)
    topic = fields.Char(required=True, default="Additional practical training")
    planned_start = fields.Datetime(required=True)
    planned_end = fields.Datetime(required=True)

    def action_schedule(self):
        self.ensure_one()
        self.check_access("write")
        if not self.enrollment_ids or any(
            e.batch_id != self.batch_id or e.state not in OCCUPIED or not e.practical_remaining
            for e in self.enrollment_ids
        ):
            raise ValidationError(_("Select active students with a practical deficit in this batch."))
        with self.env.cr.savepoint():
            session = self.env["golok.vti.session"].create({
                "name": self.topic, "company_id": self.company_id.id, "batch_id": self.batch_id.id,
                "instructor_id": self.instructor_id.id, "lab_id": self.lab_id.id, "kind": "additional",
                "planned_start": self.planned_start, "planned_end": self.planned_end,
                "enrollment_ids": [Command.set(self.enrollment_ids.ids)],
            })
            session.action_schedule()
        return {"type": "ir.actions.act_window", "res_model": session._name,
                "res_id": session.id, "view_mode": "form", "target": "current"}
