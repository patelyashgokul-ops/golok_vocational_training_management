from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .scheduling import MODULE, ROSTER_READERS


class Enrollment(models.Model):
    _inherit = "golok.vti.enrollment"

    report_trade_id = fields.Many2one(related="course_id.trade_id", string="Trade", store=True, index=True)
    report_year_id = fields.Many2one(related="batch_id.year_id", string="Academic Year", store=True)
    result = fields.Selection(search="_search_result")
    eligible = fields.Boolean(search="_search_eligible")

    def _search_decision(self, field, operator, value):
        if operator not in ("in", "not in"):
            return NotImplemented
        records = self.search([])
        return [("id", operator, records.filtered(lambda r: r[field] in value).ids)]

    def _search_result(self, operator, value):
        return self._search_decision("result", operator, value)

    def _search_eligible(self, operator, value):
        return self._search_decision("eligible", operator, value)

    def _check_progress_report(self):
        self.check_access("read")
        if not self.env.su and not self.env.user.has_groups(ROSTER_READERS):
            raise AccessError(_("You cannot print training progress."))
        if any(r.state not in ("confirmed", "in_progress", "completed") for r in self):
            raise ValidationError(_("Choose confirmed, current or completed enrollments."))

    def action_print_progress(self):
        self._check_progress_report()
        return self.env.ref(f"{MODULE}.report_progress").report_action(self)


class Session(models.Model):
    _inherit = "golok.vti.session"

    planned_minutes = fields.Integer(string="Planned (min)", compute="_compute_report_minutes", store=True)
    delivered_minutes = fields.Integer(string="Delivered (min)", compute="_compute_report_minutes", store=True)

    @api.depends("planned_start", "planned_end", "state", "actual_minutes")
    def _compute_report_minutes(self):
        for session in self:
            session.planned_minutes = 0
            if session.planned_start and session.planned_end and session.state in ("scheduled", "in_progress", "completed"):
                session.planned_minutes = int((session.planned_end - session.planned_start).total_seconds() // 60)
            session.delivered_minutes = session.actual_minutes if session.state == "completed" else 0


class Schedulable(models.AbstractModel):
    _inherit = "golok.vti.schedulable"

    delivered_count = fields.Integer(compute="_compute_delivered_count")

    def _delivered_domain(self):
        return [(self._block_field, "in", self.ids), ("state", "=", "completed")]

    @api.depends("session_ids.state")
    @api.depends_context("uid", "company")
    def _compute_delivered_count(self):
        counts = dict(self.env["golok.vti.session"]._read_group(
            self._delivered_domain(), [self._block_field], ["__count"],
        ))
        for resource in self:
            resource.delivered_count = counts.get(resource, 0)

    def action_delivered(self):
        self.ensure_one()
        self.check_access("read")
        self.env["golok.vti.session"].check_access("read")
        action = self.env["ir.actions.actions"]._for_xml_id(f"{MODULE}.action_utilization")
        action["domain"] = self._delivered_domain()
        return action


class Lab(models.Model):
    _inherit = "golok.vti.lab"

    session_ids = fields.One2many("golok.vti.session", "lab_id", readonly=True)


class Fee(models.Model):
    _inherit = "golok.vti.fee"

    def _currency_totals(self):
        self.check_access("read")
        totals = defaultdict(lambda: dict.fromkeys(("agreed", "unbilled", "paid", "credited", "residual", "due"), 0))
        for plan in self:
            plan._billing_access()
            row = totals[plan.currency_id]
            for field in row:
                row[field] += plan[field]
        return [(currency, {key: currency.round(amount) for key, amount in row.items()})
                for currency, row in sorted(totals.items(), key=lambda pair: pair[0].name)]

    def action_fee_summary(self):
        self.check_access("read")
        for plan in self:
            plan._billing_access()
        return self.env.ref(f"{MODULE}.report_fee_summary").report_action(self)


class ProgressReport(models.AbstractModel):
    _name = "report.golok_vocational_training_management.training_progress"
    _description = "Training Progress Report"

    def _get_report_values(self, docids, data=None):
        records = self.env["golok.vti.enrollment"].browse(docids)
        records._check_progress_report()
        return {"doc_model": records._name, "doc_ids": records.ids, "docs": records}


class FeeSummary(models.AbstractModel):
    _name = "report.golok_vocational_training_management.fee_summary"
    _description = "Fee Totals by Currency"

    def _get_report_values(self, docids, data=None):
        plans = self.env["golok.vti.fee"].browse(list(dict.fromkeys(docids)))
        return {"doc_model": plans._name, "doc_ids": plans.ids, "docs": plans, "totals": plans._currency_totals()}


class FeeStatement(models.AbstractModel):
    _name = "report.golok_vocational_training_management.fee_statement"
    _description = "Enrollment Fee Statement"

    def _get_report_values(self, docids, data=None):
        plans = self.env["golok.vti.fee"].browse(docids)
        plans.check_access("read")
        for plan in plans:
            plan._billing_access()
        return {"doc_model": plans._name, "doc_ids": plans.ids, "docs": plans}


class CertificateDocument(models.AbstractModel):
    _name = "report.golok_vocational_training_management.certificate_document"
    _table = "golok_vti_certificate_report"
    _description = "Certificate Document"

    def _get_report_values(self, docids, data=None):
        certificates = self.env["golok.vti.certificate"].browse(docids)
        certificates.check_access("read")
        return {"doc_model": certificates._name, "doc_ids": certificates.ids, "docs": certificates}
