from odoo.tests import TransactionCase


class TestVocationalBaseline(TransactionCase):
    def test_community_dependencies(self):
        for model, field in (
            ("res.partner", "name"),
            ("mail.activity", "date_deadline"),
            ("account.move", "payment_state"),
            ("account.move", "amount_residual"),
        ):
            with self.subTest(model=model, field=field):
                self.assertIn(field, self.env[model]._fields)
