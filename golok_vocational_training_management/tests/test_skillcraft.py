from odoo.tests import TransactionCase

from .skillcraft_journey import MODULE, SkillCraftJourney


class TestSkillCraft(TransactionCase):
    def test_demo_toggle(self):
        company = self.env.ref(MODULE + ".skillcraft_company", raise_if_not_found=False)
        self.assertEqual(bool(company), self.env.ref("base.module_" + MODULE).demo)
        if not company:
            self.assertFalse(self.env["res.users"].with_context(active_test=False).search_count([
                ("login", "=like", "skillcraft.%@example.invalid"),
            ]))

    def setUp(self):
        super().setUp()
        if self.env.ref(MODULE + ".skillcraft_company", raise_if_not_found=False):
            self.journey = SkillCraftJourney(self.env, self)

    def test_t68_t180_rahul(self):
        if not hasattr(self, "journey"):
            self.skipTest("Requires a demo-enabled installation")
        self.journey.baseline()
        cert = self.journey.complete()
        html, _ = cert.env["ir.actions.report"]._render_qweb_html(cert.action_print()["report_name"], cert.ids)
        self.assertIn(cert.name.encode(), html)
        self.assertIn(b"Rahul Patel", html)

    def test_t159_t160_t165_transfer(self):
        if not hasattr(self, "journey"):
            self.skipTest("Requires a demo-enabled installation")
        self.journey.transfer()
