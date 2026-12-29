from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from .resources import MODULE

ROLES = ("manager", "admin", "admission", "coordinator", "instructor", "lab",
         "accountant", "exam", "certificate", "viewer")


# Lab and examination users can filter their records without reading batch rosters.
class Session(models.Model):
    _inherit = "golok.vti.session"

    dashboard_year_id = fields.Many2one(related="batch_id.year_id", store=True)
    dashboard_trade_id = fields.Many2one(related="batch_id.course_id.trade_id", store=True)


class Attempt(models.Model):
    _inherit = "golok.vti.attempt"

    dashboard_year_id = fields.Many2one(related="batch_id.year_id", store=True)
    dashboard_trade_id = fields.Many2one(related="batch_id.course_id.trade_id", store=True)


class Fee(models.Model):
    _inherit = "golok.vti.fee"

    dashboard_year_id = fields.Many2one(related="enrollment_id.report_year_id", store=True)
    dashboard_trade_id = fields.Many2one(related="enrollment_id.report_trade_id", store=True)


class Dashboard(models.AbstractModel):
    _name = "golok.vti.dashboard"
    _description = "Training Overview"

    @api.model
    def overview(self, company_id=None, year_id=None, trade_id=None, key=None):
        """Return display values or rebuild one allowed action with the same filters."""
        user = self.env.user
        roles = {r for r in ROLES if user.has_group(f"{MODULE}.group_{r}")}
        denied = _("This overview or selection is unavailable.")
        if not roles:
            raise AccessError(denied)
        companies = self.env.companies
        if company_id is None:
            company_id = self.env.company.id
        if type(company_id) is not int or company_id not in companies.ids:
            raise AccessError(denied)
        env = self.with_context(allowed_company_ids=[company_id], active_test=True).env
        scope = [("company_id", "=", company_id)]
        data = {"companies": [(c.id, c.name) for c in companies], "company": company_id, "cards": []}
        dims = []
        for name, selected in (("year", year_id), ("trade", trade_id)):
            model = env[f"golok.vti.{name}"]
            if not model.has_access("read"):
                if selected:
                    raise AccessError(denied)
                continue
            choices = model.search(scope)
            data[name] = [(r.id, r.name) for r in choices]
            if selected:
                if type(selected) is not int or selected not in choices.ids:
                    raise AccessError(denied)
                dims.append((name + "_id", "=", selected))

        def dimension(prefix):
            return [(prefix + field, op, value) for field, op, value in dims]

        actions = {}

        def card(code, label, model, domain, action=None, value=None, icon="list"):
            domain = scope + domain
            records = env["golok.vti." + model]
            records.check_access("read")
            actions[code] = (action or model, domain)
            if key is None:
                data["cards"].append({"key": code, "label": label, "icon": icon,
                                      "value": records.search_count(domain) if value is None else value})

        lead = roles & {"admin", "manager"}
        staff = lead or roles & {"coordinator", "viewer"}
        academic = staff or roles & {"admission", "instructor"}
        roster = staff or "admission" in roles
        batch = ([("year_id", "=", year_id)] if year_id else []) + (
            [("course_id.trade_id", "=", trade_id)] if trade_id else [])
        enrollment = dimension("report_") + [("state", "in", ["confirmed", "in_progress", "completed"])]
        if roster:
            students = []
            if dims:
                students = [("id", "in", env["golok.vti.enrollment"].search(scope + enrollment).student_id.ids)]
            card("students", _("Students"), "student", students, icon="school")
        if academic:
            batches = env["golok.vti.batch"].search(scope + batch)
            courses = [("trade_id", "=", trade_id)] if trade_id else []
            if year_id or not roster:
                courses.append(("id", "in", batches.course_id.ids))
            card("courses", _("Active courses"), "course", courses, icon="menu_book")
            card("batches", _("Active batches"), "batch", batch, icon="groups")
        if staff or "lab" in roles or "instructor" in roles:
            sessions = dimension("dashboard_") + [("state", "!=", "cancelled")]
            if staff or "lab" in roles:
                labs = []
                if dims:
                    labs = [("id", "in", env["golok.vti.session"].search(scope + sessions).lab_id.ids)]
                card("labs", _("Labs & workshops"), "lab", labs, icon="science")
            if staff:
                teachers = [("id", "in", batches.instructor_ids.ids)] if dims else []
                card("instructors", _("Instructors"), "instructor", teachers, icon="person")
            card("sessions", _("Scheduled sessions"), "session",
                 sessions + [("state", "=", "scheduled")], icon="calendar_today")
            card("live", _("In progress"), "session",
                 sessions + [("state", "=", "in_progress")], icon="schedule")
        if roster:
            card("incomplete", _("Incomplete training"), "enrollment",
                 enrollment + ["|", ("practical_remaining", ">", 0), ("theory_remaining", ">", 0)],
                 "hours_report", icon="hourglass_empty")
        if staff or roles & {"exam", "instructor"}:
            card("review", _("Submitted assessments"), "attempt",
                 dimension("dashboard_") + [("state", "=", "submitted")], icon="assignment")
            if "exam" in roles or "instructor" in roles:
                card("drafts", _("Draft assessments"), "attempt",
                     dimension("dashboard_") + [("state", "=", "draft")], icon="edit")
        if lead or "certificate" in roles:
            card("eligible", _("Eligible to issue"), "enrollment",
                 enrollment + [("eligible", "=", True)], "eligibility", icon="check_circle")
            card("issued", _("Issued certificates"), "certificate",
                 dimension("enrollment_id.report_") + [("state", "=", "issued")], "certificates", icon="workspace_premium")
        if "accountant" in roles and user.has_group("account.group_account_invoice"):
            fees = dimension("dashboard_")
            plans = env["golok.vti.fee"].search(scope + fees)
            card("plans", _("Fee plans"), "fee", fees, "finance_report", icon="description")
            for currency, totals in plans._currency_totals():
                for metric, label in (("paid", _("Paid")), ("due", _("Outstanding"))):
                    card(f"{metric}_{currency.id}", f"{label} · {currency.name}", "fee",
                         fees + [("currency_id", "=", currency.id)], "finance_report",
                         currency.format(totals[metric]), "payments")
        if key is None:
            return data
        if not isinstance(key, str) or key not in actions:
            raise AccessError(denied)
        name, domain = actions[key]
        action = env["ir.actions.actions"]._for_xml_id(f"{MODULE}.action_{name}")
        action.update(domain=domain, context={}, mobile_view_mode="list")
        action["views"] = sorted(action["views"], key=lambda v: v[1] != "list")
        return action
