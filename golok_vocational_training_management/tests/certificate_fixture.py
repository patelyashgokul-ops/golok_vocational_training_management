from datetime import datetime, timedelta
from uuid import uuid4

from odoo import Command

from .billing_fixture import MODULE, billing_fixture, register


class CertificateJourney:
    def __init__(self, env):
        self.plan, self.e, self.bank = billing_fixture(env, certificate=True)
        self.db = self.e.env
        self.batch = self.e.batch_id
        self.users = {}
        for role in ("instructor", "coordinator", "certificate", "exam"):
            self.users[role] = self.db["res.users"].create({
                "name": "Test " + role, "login": role + uuid4().hex, "company_id": self.e.company_id.id,
                "company_ids": [Command.set(self.e.company_id.ids)],
                "group_ids": [Command.set([self.db.ref(MODULE + ".group_" + role).id])],
            })
        self.teacher = self.db["golok.vti.instructor"].create({
            "name": "Test instructor", "user_id": self.users["instructor"].id, "qualification": "Diploma",
            "trade_ids": [Command.set(self.batch.trade_id.ids)],
        })
        self.batch.write({"instructor_ids": [Command.set(self.teacher.ids)]})
        self.lab = self.db["golok.vti.lab"].create({"name": "Electrical workshop", "capacity": 10})
        self.e.action_start()

    def start_another(self):
        another = self.db["golok.vti.enrollment"].create({
            "batch_id": self.batch.id, "student_id": self.e.student_id.id,
        })
        another.action_confirm()
        another.action_start()
        return another

    def train(self, record, days, offset=0):
        for day in days:
            start = datetime(2026, 3, 1, 8) + timedelta(days=day + offset)
            kind = "theory" if day < 5 else "practical" if day < 14 else "additional"
            session = self.db["golok.vti.session"].with_user(self.users["coordinator"]).create({
                "name": "Electrical training", "kind": kind, "batch_id": self.batch.id,
                "instructor_id": self.teacher.id, "lab_id": self.lab.id if kind != "theory" else False,
                "enrollment_ids": [Command.set(record.ids)], "planned_start": start,
                "planned_end": start + timedelta(hours=4),
            })
            session.action_schedule()
            session = session.with_user(self.users["instructor"])
            session.write({"actual_start": start})
            session.action_start()
            session.write({"actual_end": session.planned_end})
            session.attendance_ids.write({"status": "present", "minutes": 240})
            session.action_complete()

    def complete(self, record):
        record.with_user(self.users["coordinator"]).action_complete_training()

    def assess(self, record, scores=(72, 85, 42)):
        coordinator = record.with_user(self.users["coordinator"])
        coordinator.action_prepare_assessments()
        for row, score in zip(coordinator.assessment_ids.sorted("id"), scores, strict=True):
            row.write({"instructor_id": self.teacher.id})
            action = row.action_attempt()
            attempt = self.db[action["res_model"]].browse(action["res_id"])
            teacher = attempt.with_user(self.users["instructor"])
            teacher.write({"score": score})
            teacher.action_submit()
            attempt.with_user(self.users["exam"]).action_approve()

    def pay(self, amount=15000):
        self.plan.action_invoice()
        self.plan.invoice_id.action_post()
        return register(self.plan, self.bank, amount)

    def review(self, record):
        return record.with_user(self.users["certificate"])
