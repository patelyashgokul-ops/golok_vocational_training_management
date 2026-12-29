from io import BytesIO

import qrcode

from odoo import _, api, fields, models
from odoo.tools import sql
from odoo.tools.binary import BinaryBytes
from odoo.exceptions import AccessError, ValidationError

from .resources import MANAGERS, MODULE


OFFICER = f"{MODULE}.group_certificate"
REVIEWERS = f"{OFFICER},{MANAGERS}"


class Institute(models.Model):
    _inherit = "golok.vti.institute"

    certificate_signatory = fields.Char(string="Certificate Signatory", tracking=True)
    certificate_title = fields.Char(string="Signatory Title", default="Authorized Signatory")
    certificate_logo = fields.Image(max_width=800, max_height=400)


class Enrollment(models.Model):
    _inherit = "golok.vti.enrollment"

    candidate_name = fields.Char(related="student_id.name", string="Candidate", groups=REVIEWERS)
    certificate_ids = fields.One2many("golok.vti.certificate", "enrollment_id", readonly=True, groups=REVIEWERS)
    clearance = fields.Selection([("optional", "Not required"), ("clear", "Cleared"), ("due", "Outstanding")],
                                 compute="_compute_eligibility", groups=REVIEWERS)
    eligible = fields.Boolean(compute="_compute_eligibility", groups=REVIEWERS)
    blocking_reasons = fields.Text(compute="_compute_eligibility", groups=REVIEWERS)

    def _fee_clearance(self):
        self.ensure_one()
        if not (self.policy or {}).get("require_fee_clearance"):
            return "optional"
        plan = self.fee_plan_ids
        if not plan:
            return "due" if self.fee else "clear"
        return "clear" if self.currency_id.is_zero(plan.due) else "due"

    def _certificate_checks(self, *, ignore_issued=False):
        """Evaluate the frozen admission policy against current validated records."""
        self.ensure_one()
        reasons = []
        if self.state != "completed":
            reasons.append(_("Training completion has not been confirmed."))
        if self.practical_remaining:
            reasons.append(_("Practical training remaining: %s minutes.", self.practical_remaining))
        if self.theory_remaining:
            reasons.append(_("Theory training remaining: %s minutes.", self.theory_remaining))
        threshold = (self.policy or {}).get("minimum_attendance", 0)
        if threshold:
            lines = self.attendance_ids.filtered(lambda line: line.state == "completed")
            duration = sum(lines.mapped("actual_minutes"))
            if not duration or 100 * sum(lines.mapped("credited_minutes")) < threshold * duration:
                reasons.append(_("Minimum attendance has not been met."))
        if self.result == "fail":
            reasons.append(_("A mandatory assessment has failed."))
        elif self.result != "pass":
            reasons.append(_("Approved passing assessments are still required."))
        clearance = self._fee_clearance()
        if clearance == "due":
            reasons.append(_("Fee clearance is outstanding."))
        if not ignore_issued and self.certificate_ids.filtered(lambda c: c.state == "issued"):
            reasons.append(_("A certificate has already been issued."))
        return clearance, reasons

    @api.depends("state", "policy", "practical_remaining", "theory_remaining", "result", "certificate_ids.state",
                 "attendance_ids.credited_minutes", "attendance_ids.session_id.state", "certificate_ids",
                 "fee_plan_ids.agreed", "fee_plan_ids.invoice_id.state", "fee_plan_ids.invoice_id.amount_total",
                 "fee_plan_ids.invoice_id.amount_residual")
    def _compute_eligibility(self):
        for record in self:
            # Return only status and non-financial reasons to eligible reviewers.
            clearance, reasons = record.sudo()._certificate_checks()
            record.clearance = clearance
            record.blocking_reasons = "\n".join(reasons)
            record.eligible = not reasons

    def action_issue_certificate(self):
        return self._issue_certificate()

    def _issue_certificate(self, previous=None):
        self.ensure_one()
        self.check_access("read")
        if not self.env.user.has_group(OFFICER):
            raise AccessError(_("Only the certificate officer can issue a certificate."))
        enrollment = self.sudo().with_context({}, allowed_company_ids=[self.company_id.id], bin_size=False)
        with self.env.cr.savepoint():
            enrollment.lock_for_update()
            # Version the row to make stale, overlapping repeatable-read requests retry.
            self.env.cr.execute("UPDATE golok_vti_enrollment SET write_date = write_date WHERE id = %s", [self.id])
            if previous:
                if (previous.state != "cancelled" or previous.enrollment_id != self
                        or previous != enrollment.certificate_ids.sorted("id")[-1:]):
                    raise ValidationError(_("Only the latest cancelled certificate can be replaced."))
            elif enrollment.certificate_ids:
                raise ValidationError(_("A certificate has already been issued. Use Reissue on the cancelled record."))
            if (enrollment.policy or {}).get("require_fee_clearance"):
                plan = enrollment.fee_plan_ids
                plan.lock_for_update()
                plan.invoice_id.lock_for_update()
                plan._receivables().lock_for_update()
            clearance, reasons = enrollment._certificate_checks()
            if reasons:
                raise ValidationError("\n".join(reasons))
            certificate = enrollment._create_certificate(clearance, previous)
            enrollment._audit_event("reissued" if previous else "issued",
                                    previous.name if previous else "", certificate.name,
                                    previous.cancel_reason if previous else "")
        return {"type": "ir.actions.act_window", "name": _("Issued Certificate"),
                "res_model": certificate._name, "res_id": certificate.id, "view_mode": "form"}

    def _create_certificate(self, clearance, previous):
        self.ensure_one()
        institute = self.batch_id.institute_id
        sessions = self.attendance_ids.filtered("credited_minutes").session_id
        number = self.env["ir.sequence"].with_company(self.company_id).next_by_code("golok.vti.certificate")
        if not number:
            raise ValidationError(_("Configure the certificate sequence."))
        return self.env["golok.vti.certificate"].create({
            "previous_id": previous.id if previous else False,
            "name": f"{self.company_id.id}-{number}", "enrollment_id": self.id,
            "company_id": self.company_id.id, "reference": self.name,
            "student_name": self.student_id.name, "student_code": self.student_id.code,
            "course_name": self.course_title, "trade_name": self.course_id.trade_id.name,
            "institute_name": institute.name, "batch_code": self.batch_id.code,
            "training_start": min(sessions.mapped("actual_start"), default=self.confirmed_at).date(),
            "training_end": max(sessions.mapped("actual_end"), default=fields.Datetime.now()).date(),
            "practical_minutes": self.practical_done, "theory_minutes": self.theory_done,
            "result": self.result, "marks": self.marks, "maximum": self.maximum,
            "percentage": self.percentage, "clearance": clearance,
            "issuer_id": self.env.uid, "issuer_name": self.env.user.name, "issued_on": fields.Date.today(),
            "signatory": institute.certificate_signatory or self.env.user.name,
            "signatory_title": institute.certificate_title or _("Authorized Signatory"),
            "logo": institute.certificate_logo or (
                self.company_id.logo if not self.company_id.uses_default_logo else False
            ),
        })


class Certificate(models.Model):
    _name = "golok.vti.certificate"
    _description = "Training Certificate"
    _order = "id desc"
    _check_company_auto = True

    name = fields.Char(string="Certificate Number", required=True)
    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="restrict")
    enrollment_id = fields.Many2one("golok.vti.enrollment", check_company=True, required=True, ondelete="restrict")
    reference = fields.Char(required=True)
    student_name = fields.Char(required=True)
    student_code = fields.Char(required=True)
    course_name = fields.Char(required=True)
    trade_name = fields.Char(required=True)
    institute_name = fields.Char(required=True)
    batch_code = fields.Char(required=True)
    training_start = fields.Date(required=True)
    training_end = fields.Date(required=True)
    practical_minutes = fields.Integer(required=True)
    theory_minutes = fields.Integer(required=True)
    result = fields.Selection([("pass", "Pass")], required=True)
    marks = fields.Float(required=True)
    maximum = fields.Float(required=True)
    percentage = fields.Float(required=True)
    clearance = fields.Selection([("optional", "Not required"), ("clear", "Cleared")], required=True)
    issuer_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    issuer_name = fields.Char(required=True)
    issued_on = fields.Date(required=True)
    signatory = fields.Char(required=True)
    signatory_title = fields.Char(required=True)
    logo = fields.Binary(attachment=False)

    state = fields.Selection([("issued", "Issued"), ("cancelled", "Cancelled")], default="issued", required=True)
    previous_id = fields.Many2one("golok.vti.certificate", ondelete="restrict", check_company=True, copy=False)
    replacement_ids = fields.One2many("golok.vti.certificate", "previous_id")
    cancelled_by = fields.Many2one("res.users", ondelete="restrict", copy=False)
    cancelled_at = fields.Datetime(copy=False)
    cancel_reason = fields.Text(copy=False)
    qr_reference = fields.Char(compute="_compute_qr_reference", store=True, index=True)
    qr_image = fields.Binary(compute="_compute_qr_image")
    _single_active = models.UniqueIndex("(enrollment_id) WHERE state = 'issued'",
                                        "This enrollment already has a certificate.")
    _one_successor = models.Constraint("UNIQUE(previous_id)", "A replacement already exists.")
    _qr_unique = models.Constraint("UNIQUE(qr_reference)", "Duplicate QR reference.")
    _number = models.Constraint("UNIQUE(company_id, name)", "This certificate number is already in use.")

    def init(self):
        # Replace the Prompt 10 lifetime constraint with the active-only index.
        super().init()
        if sql.constraint_definition(self.env.cr, self._table, "golok_vti_certificate_one_issued"):
            sql.drop_constraint(self.env.cr, self._table, "golok_vti_certificate_one_issued")

    @api.depends("name", "company_id")
    def _compute_qr_reference(self):
        for cert in self:
            cert.qr_reference = f"VTI/{cert.company_id.id}/{cert.name}"

    @api.depends("qr_reference")
    def _compute_qr_image(self):
        for cert in self:
            data = BytesIO()
            qrcode.make(cert.qr_reference).save(data, format="PNG")
            cert.qr_image = BinaryBytes(data.getvalue(), filename="reference.png")

    def action_cancel_dialog(self):
        self.ensure_one()
        self.check_access("read")
        if not self.env.user.has_group(f"{MODULE}.group_manager"):
            raise AccessError(_("Only an institute manager can cancel certificates."))
        return {"type": "ir.actions.act_window", "name": _("Cancel Certificate"),
                "res_model": "golok.vti.cancel.certificate", "view_mode": "form", "target": "new",
                "context": {"default_certificate_id": self.id}}

    def _cancel_certificate(self, reason):
        self.action_cancel_dialog()
        if not (reason or "").strip():
            raise ValidationError(_("Provide a cancellation reason."))
        cert = self.sudo()
        with self.env.cr.savepoint():
            cert.enrollment_id.lock_for_update()
            cert.lock_for_update()
            if cert.state != "issued":
                raise ValidationError(_("Only issued certificates may be cancelled."))
            super(Certificate, cert).write({"state": "cancelled", "cancelled_by": self.env.uid,
                                            "cancelled_at": fields.Datetime.now(), "cancel_reason": reason.strip()})
            cert.enrollment_id._audit_event("cancelled", cert.name, "Cancelled", reason.strip())

    def action_reissue(self):
        self.ensure_one()
        self.check_access("read")
        return self.enrollment_id._issue_certificate(self)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError(_("Use the eligibility review to issue certificates."))
        return super().create(vals_list)

    def write(self, vals):
        raise AccessError(_("Issued certificate records are immutable."))

    @api.ondelete(at_uninstall=False)
    def _protect_issued(self):
        raise AccessError(_("Issued certificates cannot be deleted."))

    def _has_logo(self):
        # Older snapshots can contain Odoo's stock company placeholder.
        return self.logo and self.logo.content != self.env["res.company"]._get_logo().content

    def action_print(self):
        self.ensure_one()
        self.check_access("read")
        return self.env.ref(f"{MODULE}.report_certificate").report_action(self)


class CancelCertificate(models.TransientModel):
    _name = "golok.vti.cancel.certificate"
    _description = "Cancel Certificate"

    certificate_id = fields.Many2one("golok.vti.certificate", required=True, readonly=True)
    company_id = fields.Many2one(related="certificate_id.company_id", store=True)
    reason = fields.Text(required=True)

    def action_apply(self):
        self.ensure_one()
        self.check_access("write")
        self.certificate_id._cancel_certificate(self.reason)
        return {"type": "ir.actions.act_window_close"}
