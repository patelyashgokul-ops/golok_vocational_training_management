from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from .resources import MODULE


EVENTS = [
    ("issued", "Issued"), ("cancelled", "Cancelled"), ("reissued", "Reissued"),
    ("transfer", "Batch Transfer"), ("attendance", "Attendance Correction"),
    ("result", "Approved Result Change"), ("policy", "Policy Change"),
]


class Audit(models.Model):
    _name = "golok.vti.audit"
    _description = "Training Audit"
    _order = "id desc"
    _rec_name = "event"

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="restrict")
    institute_id = fields.Many2one("golok.vti.institute", required=True, ondelete="restrict")
    enrollment_id = fields.Many2one("golok.vti.enrollment", index=True, ondelete="restrict")
    event = fields.Selection(EVENTS, required=True)
    actor_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    before = fields.Text()
    after = fields.Text()
    reason = fields.Text()

    @api.model
    def _record(self, source, event, before, after, reason=""):
        source.ensure_one()
        enrollment = source._name == "golok.vti.enrollment"
        institute = source.batch_id.institute_id if enrollment else source
        self.sudo().with_context({}).create({
            "company_id": source.company_id.id, "institute_id": institute.id,
            "enrollment_id": source.id if enrollment else False, "event": event,
            "actor_id": self.env.uid, "before": before, "after": after, "reason": reason,
        })
        body = f"{dict(EVENTS)[event]} · {before or '—'} → {after}"
        if reason:
            body += f" · {reason}"
        source.sudo().with_context({}, mail_create_nosubscribe=True, mail_notify_force_send=False).message_post(
            body=body, message_type="comment", subtype_xmlid="mail.mt_note",
            author_id=self.env.user.partner_id.id,
        )

    def write(self, vals):
        raise AccessError(_("Audit entries cannot be changed."))

    @api.ondelete(at_uninstall=False)
    def _no_delete(self):
        raise AccessError(_("Audit entries cannot be removed."))


class Institute(models.Model):
    _inherit = "golok.vti.institute"

    def write(self, vals):
        tracked = sorted({"minimum_attendance", "require_fee_clearance", "certificate_signatory",
                          "certificate_title"} & vals.keys())
        before = {record: {key: record[key] for key in tracked} for record in self} if tracked else {}
        result = super().write(vals)
        for record, old in before.items():
            for key, value in old.items():
                if value != record[key]:
                    self.env["golok.vti.audit"]._record(record, "policy", f"{key} = {value}", f"{key} = {record[key]}")
        return result


class ResultCorrection(models.TransientModel):
    _name = "golok.vti.result.correction"
    _description = "Request Result Correction"
    _check_company_auto = True

    assessment_id = fields.Many2one("golok.vti.assessment", required=True, readonly=True)
    company_id = fields.Many2one(related="assessment_id.company_id", store=True)
    previous_id = fields.Many2one("golok.vti.attempt", required=True, readonly=True, check_company=True)
    reason = fields.Text(required=True)

    def action_apply(self):
        self.ensure_one()
        self.check_access("write")
        return self.assessment_id._assign_attempt(self)


class Enrollment(models.Model):
    _inherit = "golok.vti.enrollment"

    def _audit_event(self, event, before, after, reason=""):
        self.env["golok.vti.audit"]._record(self, event, before, after, reason)

    def _sync_reminders(self):
        records = self.sudo()
        owners = {}
        reminders = {}
        for key in ("hours", "results", "review"):
            for activity in records.activity_search([f"{MODULE}.activity_{key}"]):
                reminders[(key, activity.res_id)] = activity
        for record in records:
            live = record.state in ("confirmed", "in_progress", "completed")
            issued = record.certificate_ids.filtered(lambda c: c.state == "issued")
            review = issued and record._certificate_checks(ignore_issued=True)[1]
            pending = {
                "hours": (live and (record.practical_remaining or record.theory_remaining),
                          _("Complete outstanding training hours")),
                "results": (live and record.result == "pending", _("Review pending assessment results")),
                "review": (review, _("Review issued certificate after eligibility change")),
            }
            for key, (needed, summary) in pending.items():
                existing = reminders.get((key, record.id))
                if not needed:
                    if existing:
                        existing.unlink()
                    continue
                role = "certificate" if key == "review" else "coordinator"
                assignment = (role, record.company_id.id)
                if assignment not in owners:
                    for group in (role, "manager", "admin"):
                        users = self.env.ref(f"{MODULE}.group_{group}").sudo().all_user_ids
                        owner = users.filtered(lambda u: u.active and record.company_id in u.company_ids).sorted("id")[:1]
                        if owner:
                            break
                    owners[assignment] = owner
                owner = owners[assignment]
                if owner and not existing:
                    record.activity_schedule(f"{MODULE}.activity_{key}", summary=summary, user_id=owner.id)
                elif owner and existing and existing.user_id != owner:
                    existing.write({"user_id": owner.id})

    @api.model
    def _cron_training_reminders(self):
        # A single native scheduled action is serialized by ir.cron. Include
        # cancelled records so obsolete automated reminders are cleared too.
        last = 0
        while records := self.sudo().search([("id", ">", last), ("state", "!=", "draft")], order="id", limit=200):
            records._sync_reminders()
            last = records[-1].id
