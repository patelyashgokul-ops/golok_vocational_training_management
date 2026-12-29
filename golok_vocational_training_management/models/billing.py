from math import isfinite

from odoo import _, api, Command, fields, models
from odoo.exceptions import AccessError, ValidationError

from .academics import FEE_GROUPS
from .resources import MODULE


class FeeComponent(models.Model):
    _name = "golok.vti.fee.component"
    _description = "Course Fee Component"
    _order = "id"

    course_id = fields.Many2one("golok.vti.course", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="course_id.company_id", store=True)
    currency_id = fields.Many2one(related="course_id.currency_id")
    name = fields.Char(required=True)
    amount = fields.Monetary(required=True)
    _unique_name = models.Constraint("UNIQUE(course_id, name)", "Duplicate fee component.")

    @api.constrains("amount", "course_id")
    def _validate_amount(self):
        for line in self:
            line.course_id._check_available()
            if not isfinite(line.amount) or line.currency_id.compare_amounts(line.amount, 0) <= 0:
                raise ValidationError(_("Enter a positive component amount."))


class Course(models.Model):
    _inherit = "golok.vti.course"

    fee_component_ids = fields.One2many("golok.vti.fee.component", "course_id", groups=FEE_GROUPS, copy=True)

    def _fee_components(self):
        self.ensure_one()
        lines = [[line.name, self.currency_id.round(line.amount)] for line in self.fee_component_ids]
        if lines and self.currency_id.compare_amounts(sum(amount for _, amount in lines), self.fee):
            raise ValidationError(_("Course components must add up to the agreed course fee."))
        return lines or [[self.name, self.currency_id.round(self.fee)]]


class Enrollment(models.Model):
    _inherit = "golok.vti.enrollment"

    fee_plan_ids = fields.One2many("golok.vti.fee", "enrollment_id", readonly=True, groups=FEE_GROUPS)

    has_fee_plan = fields.Boolean(compute="_compute_has_plan", compute_sudo=True, groups=FEE_GROUPS)

    @api.depends("fee_plan_ids")
    def _compute_has_plan(self):
        for enrollment in self:
            enrollment.has_fee_plan = bool(enrollment.fee_plan_ids)

    def action_confirm(self):
        with self.env.cr.savepoint():
            result = super().action_confirm()
            components = self.course_id._fee_components()
            if self.fee:
                self._prepare_fee(components)
        return result

    def action_prepare_fee(self):
        """Legacy admissions use the original agreed amount and never current pricing."""
        self._guard(("confirmed", "in_progress", "completed"))
        if self.sudo().fee_plan_ids or not self.fee:
            raise ValidationError(_("This enrollment already has a plan or has no fee."))
        self._prepare_fee([[self.course_title, self.fee]])
        return True

    def _prepare_fee(self, components):
        self.env["golok.vti.fee"].sudo().with_context({}).create({
            "enrollment_id": self.id, "components": components,
            "product_id": self.fee_product_tmpl_id.product_variant_id.id,
        })


class Fee(models.Model):
    _name = "golok.vti.fee"
    _description = "Enrollment Fee Plan"
    _rec_name = "reference"
    _order = "id desc"
    _check_company_auto = True

    enrollment_id = fields.Many2one("golok.vti.enrollment", ondelete="restrict", required=True, groups=FEE_GROUPS)
    company_id = fields.Many2one(related="enrollment_id.company_id", store=True, index=True)
    currency_id = fields.Many2one(related="enrollment_id.currency_id", store=True)
    reference = fields.Char(string="Enrollment Reference", related="enrollment_id.name", store=True)
    course_title = fields.Char(related="enrollment_id.course_title", store=True)
    partner_id = fields.Many2one(related="enrollment_id.student_id.partner_id", store=True)
    base_fee = fields.Monetary(string="Original Fee", related="enrollment_id.fee", store=True,
                               groups=f"{FEE_GROUPS},{MODULE}.group_accountant")
    components = fields.Json(required=True, readonly=True)
    product_id = fields.Many2one("product.product", ondelete="restrict", check_company=True)
    discount = fields.Monetary()
    charge = fields.Monetary()
    payment_term_id = fields.Many2one("account.payment.term", ondelete="restrict", check_company=True)
    billing_date = fields.Date(default=fields.Date.context_today, required=True)
    agreed = fields.Monetary(compute="_compute_agreed")
    schedule = fields.Text(compute="_compute_schedule")
    breakdown = fields.Text(compute="_compute_schedule")
    invoice_id = fields.Many2one("account.move", check_company=True, ondelete="restrict", readonly=True, index=True)
    invoice_line_ids = fields.Many2many("account.move.line", "golok_fee_move_line_rel", readonly=True)
    invoice_state = fields.Selection(related="invoice_id.state")
    unbilled = fields.Monetary(compute="_compute_balance")
    residual = fields.Monetary(string="Posted Residual", compute="_compute_balance")
    paid = fields.Monetary(string="Payments Applied", compute="_compute_balance")
    credited = fields.Monetary(string="Credits Applied", compute="_compute_balance")
    reconciled = fields.Monetary(string="Total Reconciled", compute="_compute_balance")
    due = fields.Monetary(string="Total Due", compute="_compute_balance")
    refund_ids = fields.Many2many("account.move", compute="_compute_balance")
    payment_ids = fields.Many2many("account.payment", compute="_compute_balance")

    _unique_plan = models.Constraint("UNIQUE(enrollment_id)", "One plan per enrollment.")
    _unique_invoice = models.Constraint("UNIQUE(invoice_id)", "An invoice cannot cover multiple plans.")

    def _billing_access(self):
        self.ensure_one()
        self.check_access("write")
        if not self.env.su and not (self.env.user.has_group(f"{MODULE}.group_accountant")
                                    and self.env.user.has_group("account.group_account_invoice")):
            raise AccessError(_("Both vocational accountant and native billing permissions are required."))

    def write(self, vals):
        if set(vals) - {"discount", "charge", "product_id", "billing_date", "payment_term_id"}:
            raise AccessError(_("The agreement and native links are protected."))
        for plan in self:
            plan._billing_access()
            plan.lock_for_update()
            if plan.invoice_id or plan.sudo().enrollment_id.state == "cancelled":
                raise ValidationError(_("Adjustments are allowed only before invoicing an active agreement."))
        with self.env.cr.savepoint():
            result = super().write(vals)
            for plan in self:
                plan._installments()
        return result

    @api.depends("base_fee", "discount", "charge", "currency_id")
    def _compute_agreed(self):
        for plan in self:
            amount = plan.base_fee + plan.charge - plan.discount
            plan.agreed = plan.currency_id.round(amount) if plan.currency_id else amount

    def _items(self):
        items = list(self.components)
        if self.discount:
            items.append([_("Discount"), -self.discount])
        if self.charge:
            items.append([_("Additional charge"), self.charge])
        return items

    def _installments(self):
        self.ensure_one()
        if (not all(isfinite(x) and x >= 0 for x in (self.discount, self.charge))
                or self.agreed < 0 or self.discount > self.base_fee + self.charge):
            raise ValidationError(_("Adjustments must be non-negative and cannot create a negative fee."))
        if not self.payment_term_id or not self.agreed:
            return [(self.billing_date, self.agreed)]
        terms = self.payment_term_id._compute_terms(
            date_ref=self.billing_date, currency=self.currency_id, company=self.company_id,
            tax_amount=0, tax_amount_currency=0, sign=1, untaxed_amount=self.agreed,
            untaxed_amount_currency=self.agreed,
        )
        rows = [(line["date"], line["foreign_amount"]) for line in terms["line_ids"]]
        if any(amount <= 0 for _, amount in rows) or self.currency_id.compare_amounts(
                sum(amount for _, amount in rows), self.agreed):
            raise ValidationError(_("Choose payment terms that balance the agreed fee."))
        return rows

    @api.depends("components", "agreed", "payment_term_id", "billing_date", "discount", "charge",
                 "invoice_id.line_ids.date_maturity", "invoice_id.line_ids.amount_currency")
    def _compute_schedule(self):
        for plan in self:
            rows = ([(l.date_maturity, l.amount_currency) for l in plan._receivables()]
                    if plan.invoice_id else plan._installments())
            plan.schedule = "\n".join(f"{date}   {plan.currency_id.format(amount)}" for date, amount in sorted(rows))
            plan.breakdown = "\n".join(f"{name}   {plan.currency_id.format(amount)}" for name, amount in plan._items())

    def _receivables(self):
        return self.invoice_id.line_ids.filtered(lambda line: line.account_type == "asset_receivable")

    @api.depends("agreed", "invoice_id.state", "invoice_id.amount_total", "invoice_id.amount_residual", "invoice_id.reversal_move_ids",
                 "invoice_id.line_ids.matched_credit_ids", "invoice_id.line_ids.matched_debit_ids")
    def _compute_balance(self):
        for plan in self:
            inv = plan.invoice_id
            posted = inv.state == "posted"
            currency = plan.currency_id
            paid = credit = 0.0
            refunds = inv.reversal_move_ids.filtered(lambda m: m.move_type == "out_refund")
            payments = self.env["account.payment"]
            if posted:
                for partial in plan._receivables().matched_credit_ids:
                    move = partial.credit_move_id.move_id
                    if move.move_type == "out_refund":
                        refunds |= move
                        credit += partial.debit_amount_currency
                    elif move.origin_payment_id or move.statement_line_id:
                        paid += partial.debit_amount_currency
                payments = inv._get_reconciled_payments().filtered(
                    lambda p: p.state in ("paid", "reconciled") and p.payment_type == "inbound"
                    and p.company_id == plan.company_id and p.move_id.state == "posted")
            plan.payment_ids = payments
            plan.refund_ids = refunds
            plan.paid = currency.round(paid)
            plan.credited = currency.round(credit)
            plan.unbilled = currency.round(max(0, plan.agreed - inv.amount_total)) if posted else plan.agreed
            plan.residual = currency.round(inv.amount_residual) if posted else 0
            plan.reconciled = currency.round(inv.amount_total - inv.amount_residual) if posted else 0
            plan.due = currency.round(plan.unbilled + plan.residual)

    def _verify_invoice(self):
        self.ensure_one()
        inv = self.invoice_id
        cur = self.currency_id
        lines = inv.invoice_line_ids.filtered(lambda l: l.display_type == "product")
        if (inv.move_type != "out_invoice" or inv.company_id != self.company_id or inv.currency_id != cur
                or inv.partner_id != self.partner_id or inv.invoice_date != self.billing_date
                or inv.invoice_payment_term_id != self.payment_term_id
                or lines != self.invoice_line_ids or len(lines) != len(self._items())
                or cur.compare_amounts(inv.amount_total, self.agreed)):
            raise ValidationError(_("Check the fee invoice, currency, customer, dates and gross amount."))
        for line, (name, amount) in zip(lines.sorted("id"), self._items()):
            if (line.product_id != self.product_id or line.quantity != 1 or line.name != name
                    or cur.compare_amounts(line.price_total, amount)):
                raise ValidationError(_("Invoice lines must match the agreed fee components, including taxes."))
        expected = sorted(self._installments())
        actual = sorted((l.date_maturity, l.amount_currency) for l in self._receivables())
        if len(actual) != len(expected) or any(d != e or cur.compare_amounts(a, b)
                                               for (d, a), (e, b) in zip(actual, expected)):
            raise ValidationError(_("Check the native installments against the agreement."))

    def action_invoice(self):
        self._billing_access()
        self.lock_for_update()
        inv = self.invoice_id
        if not inv:
            enrollment = self.sudo().enrollment_id
            enrollment.lock_for_update()
            if enrollment.state == "cancelled" or self.agreed <= 0:
                raise ValidationError(_("Choose a positive fee on a valid enrollment."))
            product = self.product_id
            if (not product.active or product.type != "service" or not product.sale_ok
                    or product.company_id and product.company_id != self.company_id):
                raise ValidationError(_("Select a saleable service in this company."))
            self._installments()
            with self.env.cr.savepoint():
                moves = self.env["account.move"].with_context({}).with_company(self.company_id)
                inv = moves.create({
                    "move_type": "out_invoice", "company_id": self.company_id.id,
                    "currency_id": self.currency_id.id, "partner_id": self.partner_id.id,
                    "invoice_origin": self.reference, "invoice_date": self.billing_date,
                    "invoice_payment_term_id": self.payment_term_id.id or False,
                    "invoice_line_ids": [Command.create({
                        "product_id": product.id, "name": name, "quantity": 1, "price_unit": amount,
                    }) for name, amount in self._items()],
                }).with_env(self.env)
                super().write({"invoice_id": inv.id, "invoice_line_ids": [Command.set(inv.invoice_line_ids.ids)]})
                self._verify_invoice()
        inv.check_access("read")
        return {"type": "ir.actions.act_window", "name": _("Fee Invoice"), "res_model": "account.move",
                "res_id": inv.id, "view_mode": "form"}

    def action_receipts(self):
        self._billing_access()
        payments = self.payment_ids
        if not payments:
            raise ValidationError(_("No reconciled incoming payment is available."))
        payments.check_access("read")
        return payments.action_print_receipt()

    def action_statement(self):
        self._billing_access()
        return self.env.ref(f"{MODULE}.report_fee_statement").report_action(self)


class AccountMove(models.Model):
    _inherit = "account.move"

    def _post(self, soft=True):
        # Validate only invoices originating from this add-on. All accounting
        # operations, including posting and reversals, keep their native ACLs.
        if self:
            for plan in self.env["golok.vti.fee"].sudo().search([("invoice_id", "in", self.ids)]):
                plan._verify_invoice()
        return super()._post(soft=soft)
