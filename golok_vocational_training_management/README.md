# Vocational Training Institute Management

Golok Technology · Odoo 20 Community · 20.0.1.0.0 · OPL-1

Manage courses, workshops, enrollment, classroom and practical attendance, assessments, fees and certificates. Built for vocational institutes, trade schools and skills centres.

## Installation

1. Back up the database and filestore. Extract the ZIP once under an Odoo add-ons directory. The immediate child folder must be golok_vocational_training_management and contain __manifest__.py.
2. Provide the Python package qrcode in the Odoo environment. Enable a working Odoo PDF renderer and confirm the server can access its report assets. Testing used base_report_wkhtmltox with wkhtmltopdf. Dependencies are base, web, mail, account and product.
3. Restart Odoo, update the Apps list in developer mode and install **Vocational Training** by Golok Technology. For an upgrade, replace the module on a staging copy and upgrade it in Apps. Preserve the original database and filestore together.
4. Assign internal users a company and role. Open Vocational Training → Configuration → Institute Settings. Follow the user guide before creating an enrollment.

Keep demo data off in production. A demo-enabled installation creates a SkillCraft company, activates INR, adds synthetic users without assigned passwords and posts example transactions in that company. Use a disposable database for demonstrations.

## Documentation

- [User guide and troubleshooting](doc/USER_GUIDE.md)
- [Roles](doc/ROLES.md)
- [ગુજરાતી સેટઅપ](doc/SETUP_GU.md)
- [SkillCraft walkthrough](doc/DEMO.md)
- [Acceptance checks](doc/UAT.md)
- [Change history](CHANGELOG.md)

Certificates are institute-issued. QR codes identify internal records. This version has no public verification service, government integration, learner portal, biometric capture or separate mobile app. Configure local accounting and taxes independently of the generic example chart.

Support · [Request a demo](mailto:patelyash.gokul@gmail.com?subject=Vocational%20Training%20Institute%20Management%20-%20Demo%20Request) · patelyash.gokul@gmail.com
