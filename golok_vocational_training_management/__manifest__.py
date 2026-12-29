{
    "name": "Vocational Training Institute Management",
    "summary": "Vocational courses, practical training and certification",
    "author": "Golok Technology",
    "support": "patelyash.gokul@gmail.com",
    "version": "20.0.1.0.0",
    "category": "Education",
    "license": "Other proprietary",  # Internal baseline pending owner approval.
    "price": 149.0,
    "currency": "USD",
    "depends": ["base", "web", "mail", "account", "product"],
    "data": [
        "security/groups.xml",
        "security/ir.access.csv",
        "data/sequences.xml",
        "views/configuration.xml",
        "views/academics.xml",
        "views/resources.xml",
        "views/admissions.xml",
        "views/scheduling.xml",
    ],
    "application": True,
    "installable": True,
}
