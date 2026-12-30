"""Synthetic training history loaded exclusively by the optional Odoo demo file."""
from datetime import datetime, timedelta

from odoo import Command, api, models
from odoo.exceptions import AccessError

from .resources import MODULE


class Institute(models.Model):
    _inherit = "golok.vti.institute"

    @api.model
    def _load_skillcraft(self):
        if not self.env.su or not self.env.context.get("install_demo"):
            raise AccessError("Only the Odoo demo loader may create SkillCraft.")
        company = self.env.ref(f"{MODULE}.skillcraft_company")
        if self.with_context(active_test=False).search_count([("company_id", "=", company.id)]):
            return
        db = self.env(context={"allowed_company_ids": company.ids, "no_reset_password": True,
                               "mail_notify_force_send": False, "tz": "Asia/Kolkata"})
        company = company.with_env(db)
        company.partner_id.tz = "Asia/Kolkata"
        # Only the new synthetic company gets a chart. No national localization is required.
        db["account.chart.template"]._load("generic_coa", company, install_demo=False)
        inr = db.ref("base.INR")
        inr.active = True
        company.currency_id = inr
        bank = db["account.journal"].search([("company_id", "=", company.id), ("type", "=", "bank")], limit=1)
        bank.inbound_payment_method_line_ids[0].payment_account_id = bank.default_account_id
        db["golok.vti.institute"].create({
            "name": company.name, "code": "SKILLCRAFT", "minimum_attendance": 80,
            "require_fee_clearance": True, "certificate_signatory": "Meera Shah",
            "certificate_title": "Principal",
        })
        year = db["golok.vti.year"].create({
            "name": "2026–27", "date_start": "2026-04-01", "date_end": "2027-03-31",
        })
        product = db["product.template"].create({
            "name": "SkillCraft training", "type": "service", "company_id": company.id,
            "taxes_id": [Command.clear()], "supplier_taxes_id": [Command.clear()],
        })

        def user(role, name, alias=None):
            groups = [db.ref(f"{MODULE}.group_{role}").id]
            if role == "accountant":
                groups.append(db.ref("account.group_account_invoice").id)
            return db["res.users"].create({
                "name": name, "login": f"skillcraft.{alias or role}@example.invalid",
                "company_id": company.id, "company_ids": [Command.set(company.ids)],
                "group_ids": [Command.set(groups)], "tz": "Asia/Kolkata",
            })

        team = {role: user(role, name) for role, name in (
            ("manager", "Meera Shah"), ("admin", "Ravi Joshi"), ("admission", "Kavita Rao"),
            ("coordinator", "Neha Desai"), ("lab", "Kiran Nair"), ("accountant", "Dev Shah"),
            ("exam", "Priya Mehta"), ("certificate", "Asha Iyer"), ("viewer", "Sonal Kapadia"),
        )}
        catalog = (
            ("EL", "Electrician", "Basic Electrical Training", "Amit Shah", "Electrical wiring", "Wiring boards"),
            ("FT", "Fitter", "Bench Fitting", "Nilesh Rao", "Bench fitting", "Vices and calipers"),
            ("WE", "Welder", "Arc Welding", "Arun Kumar", "Arc welding", "Welding booths"),
            ("CO", "Computer", "Computer Applications", "Rina Patel", "Office applications", "Workstations"),
            ("AU", "Automobile", "Vehicle Maintenance", "Sanjay Das", "Engine service", "Training engines"),
        )
        for code, trade_name, title, name, specialty, equipment in catalog:
            trade = db["golok.vti.trade"].create({"name": trade_name, "code": code})
            course = db["golok.vti.course"].create({
                "name": title, "trade_id": trade.id, "theory_minutes": 1200, "practical_minutes": 2400,
                "fee": 15000, "fee_product_tmpl_id": product.id,
                "fee_component_ids": [Command.create({"name": label, "amount": value})
                                      for label, value in (("Admission", 2000), ("Training", 12000), ("Exam", 1000))],
                "curriculum_ids": [Command.create({"name": specialty + " fundamentals", "kind": "theory"}),
                                   Command.create({"name": specialty + " practice", "kind": "practical"})],
                "requirement_ids": [Command.create({"name": kind.title(), "kind": kind,
                                                      "max_marks": maximum, "pass_marks": cutoff})
                                    for kind, maximum, cutoff in (("theory", 100, 40), ("practical", 100, 40),
                                                                  ("internal", 50, 20))],
            })
            trainer = user("instructor", name, code.lower())
            instructor = db["golok.vti.instructor"].create({
                "name": name, "user_id": trainer.id, "trade_ids": [Command.set(trade.ids)],
                "qualification": f"Diploma in {specialty}", "specialization": specialty,
            })
            lab = db["golok.vti.lab"].create({
                "name": trade_name + (" Lab" if code in ("CO", "EL") else " Workshop"),
                "capacity": 16, "equipment_summary": equipment,
            })
            batch = db["golok.vti.batch"].create({
                "name": trade_name + " · Morning", "code": code + "-001", "year_id": year.id,
                "course_id": course.id, "date_start": "2026-07-01", "date_end": "2027-03-15",
                "capacity": 16, "instructor_ids": [Command.set(instructor.ids)],
            })
            if code == "EL":
                backup = db["golok.vti.instructor"].create({
                    "name": "Diya Joshi", "user_id": user("instructor", "Diya Joshi", "evening").id,
                    "trade_ids": [Command.set(trade.ids)], "qualification": "Electrical engineering diploma",
                    "specialization": "Electrical testing",
                })
                batch.write({"instructor_ids": [Command.link(backup.id)]})
                batch.create({
                    "name": "Electrician · Evening", "code": "EL-002", "year_id": year.id,
                    "course_id": course.id, "date_start": batch.date_start, "date_end": batch.date_end,
                    "capacity": 16, "instructor_ids": [Command.set(backup.ids)],
                })
                self.with_env(db)._skillcraft_history(batch, instructor, lab, team, bank)

    def _skillcraft_history(self, batch, instructor, lab, team, bank):
        office = self.env(user=team["admission"])
        coordinator = self.env(user=team["coordinator"])
        enrollments = coordinator["golok.vti.enrollment"]
        for name, amount in (("Rahul Patel", 15000), ("Mira Shah", 10000)):
            partner = self.env["res.partner"].create({"name": name, "company_id": batch.company_id.id})
            student = office["golok.vti.student"].create({"partner_id": partner.id})
            enrollment = office["golok.vti.enrollment"].create({"student_id": student.id, "batch_id": batch.id})
            enrollment.action_confirm()
            enrollment.action_start()
            plan = self.env["golok.vti.fee"].with_user(team["accountant"]).search([
                ("company_id", "=", batch.company_id.id), ("reference", "=", enrollment.name),
            ])
            plan.ensure_one()
            plan.write({"billing_date": "2026-07-01"})
            plan.action_invoice()
            plan.invoice_id.action_post()
            plan.env["account.payment.register"].with_context(
                active_model="account.move", active_ids=plan.invoice_id.ids,
            ).create({
                "amount": amount, "payment_date": "2026-07-02", "journal_id": bank.id,
                "installments_mode": "full", "group_payment": True,
            })._create_payments()
            enrollments |= enrollment.with_env(coordinator)

        topics = ("Electrical safety", "Circuit diagrams", "Ohm's law", "Domestic wiring", "Protection devices",
                  "Cable preparation", "Joining conductors", "Switch circuits", "Socket wiring", "Earthing",
                  "Distribution boards", "Continuity tests", "Meter readings", "Fault finding")
        for index, topic in enumerate(topics):
            practical = index >= 5
            start = datetime(2026, 7, 6, 4) + timedelta(days=index + 2 * (index // 5))
            session = coordinator["golok.vti.session"].create({
                "name": topic, "kind": "practical" if practical else "theory", "batch_id": batch.id,
                "instructor_id": instructor.id, "lab_id": lab.id if practical else False,
                "enrollment_ids": [Command.set(enrollments.ids)],
                "planned_start": start, "planned_end": start + timedelta(hours=4),
            })
            session.action_schedule()
            taught = session.with_user(instructor.user_id)
            taught.write({"actual_start": start})
            taught.action_start()
            taught.write({"actual_end": session.planned_end})
            taught.attendance_ids.write({"status": "present", "minutes": 240})
            taught.action_complete()

        for learner in enrollments:
            learner.action_prepare_assessments()
            learner.assessment_ids.write({"instructor_id": instructor.id})
        # Mira alone has an approved prior score for the transfer demonstration.
        theory = enrollments[1].assessment_ids.filtered(lambda r: r.kind == "theory")
        attempt = coordinator["golok.vti.attempt"].browse(theory.action_attempt()["res_id"])
        entry = attempt.with_user(instructor.user_id)
        entry.write({"score": 72})
        entry.action_submit()
        attempt.with_user(team["exam"]).action_approve()
