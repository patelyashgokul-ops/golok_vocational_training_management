"""Disposable, localization-independent native billing fixture."""
from uuid import uuid4

from odoo import Command, fields

MODULE = "golok_vocational_training_management"


def billing_fixture(env, currency="INR", *, certificate=False):
    tag = uuid4().hex[:10]
    cur = env.ref("base." + currency)
    cur.active = True
    company = env["res.company"].with_context(install_demo=True).create({"name": "Vocational Institute " + tag})
    ctx = dict(allowed_company_ids=company.ids, no_reset_password=True)
    db = env(context=ctx)
    chart = db["account.chart.template"]
    chart.try_loading("generic_coa", company, install_demo=False)
    company.currency_id = cur
    bank = db["account.journal"].search([("type", "=", "bank"), ("company_id", "=", company.id)], limit=1)
    bank.ensure_one()
    bank.inbound_payment_method_line_ids[0].payment_account_id = bank.default_account_id
    db["golok.vti.institute"].create({"name": company.name})
    service = db["product.template"].create({
        "name": "Training Service", "type": "service", "company_id": company.id,
        "taxes_id": [Command.clear()], "supplier_taxes_id": [Command.clear()],
    })
    trade = db["golok.vti.trade"].create({"name": "Electrician"})
    course = db["golok.vti.course"].create({
        "name": "Electrical Training", "trade_id": trade.id, "practical_minutes": 2400,
        "fee": 15000, "fee_product_tmpl_id": service.id,
        "fee_component_ids": [Command.create({"name": name, "amount": amount}) for name, amount in
                              [("Admission", 2000), ("Training", 12000), ("Exam", 1000)]],
    })
    if certificate:
        course.institute_id.write({"require_fee_clearance": True, "certificate_signatory": "Meera Shah",
                                   "certificate_title": "Principal", "name": "Golok Training Institute"})
        course.write({"theory_minutes": 1200, "requirement_ids": [
            Command.create({"name": kind.title(), "kind": kind, "max_marks": maximum, "pass_marks": cutoff})
            for kind, maximum, cutoff in [("theory", 100, 40), ("practical", 100, 40), ("internal", 50, 20)]
        ]})
    year_no = 2026 if certificate else 2027
    year = db["golok.vti.year"].create({"name": str(year_no), "date_start": f"{year_no}-01-01",
                                        "date_end": f"{year_no}-12-31"})
    batch = db["golok.vti.batch"].create({
        "name": "Electrician " + tag, "course_id": course.id, "year_id": year.id, "capacity": 10,
        "date_start": year.date_start, "date_end": year.date_end,
    })
    partner = db["res.partner"].create({"name": "Rahul Patel"})
    student = db["golok.vti.student"].create({"partner_id": partner.id})
    enrollment = db["golok.vti.enrollment"].create({"batch_id": batch.id, "student_id": student.id})
    enrollment.action_confirm()
    term = db["account.payment.term"].create({
        "name": "Three installments " + tag, "company_id": company.id,
        "line_ids": [Command.create({"value": kind, "value_amount": amount, "nb_days": days})
                     for kind, amount, days in [("fixed", 5000, 0), ("fixed", 5000, 30), ("percent", 100, 60)]],
    })
    user = db["res.users"].create({
        "name": "Training Accountant", "login": "billing_" + tag, "company_id": company.id,
        "company_ids": [Command.set(company.ids)],
        "group_ids": [Command.set([db.ref(MODULE + ".group_accountant").id,
                                    db.ref("account.group_account_invoice").id])],
    })
    plan = enrollment.fee_plan_ids.with_user(user)
    assert plan.currency_id.name == currency
    plan.write({"payment_term_id": term.id, "billing_date": fields.Date.today()})
    return plan, enrollment, bank


def register(plan, bank, amount):
    return plan.env["account.payment.register"].with_context(
        active_model="account.move", active_ids=plan.invoice_id.ids,
    ).create({
        "amount": amount, "journal_id": bank.id, "installments_mode": "full", "group_payment": True,
    })._create_payments()


def apply_credit(plan):
    inv = plan.invoice_id
    credit = inv._reverse_moves()
    credit.write({
        "invoice_payment_term_id": False,
        "invoice_line_ids": [Command.unlink(line.id) for line in credit.invoice_line_ids if line.name != "Admission"],
    })
    credit.action_post()
    receivable = (inv | credit).line_ids.filtered(lambda l: l.account_type == "asset_receivable" and not l.reconciled)
    receivable.reconcile()
    return credit
