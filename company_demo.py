"""Explicit fictional seed for an empty company workspace."""

from company_store import CompanyConflict


def import_demo(store):
    with store.database.connect(write=True) as connection:
        if connection.execute("SELECT 1 FROM company_facts LIMIT 1").fetchone():
            raise CompanyConflict("The fictional demo can only be loaded into an empty company workspace.")
        def add(kind, **fields):
            store.write_fact(connection, kind, fields | {"source_reference": "Fictional Nexora demo data"}, demo=True)

        add("identity", legal_name="Nexora IT Services", trading_name="Nexora",
            registration_type="Private limited company", incorporation_date="2011-06-14",
            commencement_date="2011-08-01", headquarters="Chennai", country="India", industry="IT services",
            operating_locations=["Chennai", "Coimbatore"], business_categories=["Hardware maintenance", "Technical support"],
            description="Fictional company for testing bid-team workflows.", msme_status="yes")
        for year, start, end, amount, maintenance in (
            ("2014-15", "2014-04-01", "2015-03-31", "73 lakh", "22 lakh"),
            ("2015-16", "2015-04-01", "2016-03-31", "1.12 crore", "34 lakh"),
            ("2016-17", "2016-04-01", "2017-03-31", "1.28 crore", None),
            ("2024-25", "2024-04-01", "2025-03-31", "4.65 crore", "1.08 crore"),
        ):
            add("financials", financial_year=year, period_start=start, period_end=end, total_turnover=amount,
                maintenance_turnover=maintenance, audited_status="audited" if year != "2016-17" else "unknown")
        add("registrations", registration_type="Company incorporation", registration_number="FICTIONAL-NEXORA-01",
            issue_date="2011-06-14", issuing_authority="Fictional registration office")
        add("registrations", registration_type="Udyam/MSME", registration_number="FICTIONAL-MSME-01", issue_date="2022-04-01")
        add("certifications", name="ISO 9001", standard="ISO 9001", version="2015", certificate_number="DEMO-QMS-01",
            issue_date="2016-02-15", expiry_date="2019-02-14", scope="IT support operations")
        add("certifications", name="ISO 27001", standard="ISO 27001", version="2022", certificate_number="DEMO-ISMS-02",
            issue_date="2025-01-01", expiry_date="2027-12-31", scope="Internal service delivery")
        add("projects", name="Campus desktop maintenance", client="Fictional Lakeside College", client_type="Education",
            location="Chennai", start_date="2014-09-01", completion_date="2016-08-31", status="completed",
            contract_value="28 lakh", devices_maintained=84, service_categories=["Hardware maintenance", "Technical support"])
        add("projects", name="Remote support extension", client="Fictional Lakeside College", client_type="Education",
            location="Chennai", start_date="2025-05-01", status="ongoing", service_categories=["Technical support"])
        for when, count in (("2016-11-30", 18), ("2025-03-31", 62)):
            add("workforce", category="Total employees", effective_date=when, employee_count=count)
        add("capabilities", name="Hardware maintenance", description="Desktop and printer maintenance.")
        add("capabilities", name="Technical support", description="On-site and remote support.")
        add("service-centers", location="Chennai", service_type="Technical support", effective_from="2011-08-01",
            status="operational", capabilities=["Hardware maintenance", "Technical support"])
    return store.profile()
