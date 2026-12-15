from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from assessment_engine import assess, logic
from assessment_rules import compare
from company_demo import import_demo
from company_store import CompanyStore
from database import TenderDatabase
from eligibility import Criterion, Logic, Quote, Result, extract_eligibility
from eligibility_store import save_run, source_analysis
from evidence_validator import validate_evidence
from pdf_ingestion import extract_pages
from schemas import DocumentExtraction, DocumentMetadata, ValidatedExtraction
from tender_api.main import create_app
from tender_metadata import inspect_metadata, resolve_metadata


def fact(identifier, kind, **values):
    return {"id": identifier, "kind": kind, "data": values}


def criterion(name, category, words, **values):
    data = {"criterion_id": "E-001", "criterion_name": name, "category": category, "original_requirement": words,
            "normalized_requirement": words, "source_pages": [1], "evidence_quotes": [Quote(page=1, quote=words)],
            "verification_status": "verified", "mandatory_status": "mandatory"} | values
    return Criterion(**data)


def inputs(criteria, facts=(), status="complete", evidence="verified", links=(), unresolved=()):
    return {
        "criteria": [row.model_dump(mode="json") for row in criteria], "facts": [fact(1, "identity"), *facts],
        "links": list(links), "status": status, "summary": {"diagnostics": {"unresolved_clause_ids": list(unresolved)}},
        "document_id": 1, "tender": {"submission_deadline": "2017-03-01"},
        "analysis": {"metadata": {"bid_submission_deadline": "2017-03-01"},
                     "metadata_evidence": {"bid_submission_deadline": {"status": evidence}}},
    }


def outcome(req, *facts, **options):
    return assess(inputs([req], facts=facts, **options))["results"][0]


def financial(name="Maintenance turnover", **overrides):
    return criterion(name, "financial", "Maintenance turnover must be greater than INR 30 lakh per annum.",
                     **({"numeric_value": Decimal("3000000"), "currency": "INR", "operator": "greater_than",
                         "measurement_period": "per annum during the last 3 financial years ending 31 March 2016"} | overrides))


def period(row_id, end, value, **data):
    return fact(row_id, "financials", **({"period_start": f"{end-1}-04-01", "period_end": f"{end}-03-31",
                                        "financial_year": f"{end-1}-{end}", "currency": "INR", "maintenance_turnover": value} | data))


@pytest.mark.parametrize("operator,amount,passed", [
    ("greater_than", "3000000", False), ("greater_than_or_equal", "3000000", True),
    ("greater_than", "3000000.00000000000000001", True), ("less_than", "3000000", False),
    ("less_than_or_equal", "3000000", True), ("equal", "3000000.00", True),
])
def test_compare_exact_thresholds(operator, amount, passed):
    assert compare(financial(operator=operator), Decimal(amount)) is passed


def test_ranges_require_explicit_boundary_semantics():
    req = financial(operator="between", numeric_upper_bound=Decimal("5000000"))
    assert compare(req, Decimal("3000000")) is None
    assert compare(req.model_copy(update={"original_requirement": "Between 30 and 50 lakh, inclusive."}), Decimal("3000000"))
    assert not compare(req.model_copy(update={"original_requirement": "Between 30 and 50 lakh, exclusive."}), Decimal("3000000"))


@pytest.mark.parametrize(("name", "category", "text"), [
    ("Trade experience", "experience", "The bidder must have four years of experience after registration."),
    ("Relevant experience", "experience", "The bidder must have experience in projects completed in Lilac County."),
    ("Registered office location", "technical", "The bidder must have a registered office in Lilac County."),
    ("Trade experience", "experience", "The bidder must have four years of experience, including two years in the public sector."),
])
def test_material_restrictions_cannot_be_ignored_when_extracted_fields_are_empty(name, category, text):
    req = criterion(name, category, text)
    result = assess(inputs([req]))
    assert result["results"][0]["outcome"] == "requires_review"
    assert result["overall"] != "mandatory_requirements_met"


def test_wrong_service_geography_cannot_pass_using_company_fact_for_the_wrong_city():
    req = criterion("Service center", "technical", "The bidder must maintain a service center in Amber Bay.",
                    operator="required", text_value="Technical support in Birch Bay")
    company_record = fact(2, "service-centers", service_type="Technical support", location="Birch Bay",
                          status="operational", effective_from="2016-01-01", effective_until=None)
    assert outcome(req, company_record)["outcome"] == "requires_review"


def test_each_year_zero_missing_and_category_specific_financials():
    req = financial()
    assert outcome(req, period(3, 2015, None, total_turnover="990000000"), period(4, 2016, "3100000"))["outcome"] == "insufficient_information"
    failed = outcome(req, period(3, 2015, "0"), period(4, 2016, "3100000"), evidence="conflicting")
    assert failed["outcome"] == "not_met"
    assert failed["reference_date"] == "2016-03-31"
    assert [entry["value"] for entry in failed["calculation"]] == [None, "0", "3100000"]
    wrong_field = financial(name="Minimum turnover")
    assert outcome(wrong_field)["outcome"] == "requires_review"


def test_average_and_cumulative_currency_and_evidence_readiness():
    req = financial(aggregation_method="average")
    facts = [period(2, 2014, "2999999"), period(3, 2015, "3000000"), period(4, 2016, "3000001.000000000001")]
    assert outcome(req, *facts)["outcome"] == "met"
    assert outcome(req, *facts)["evidence_readiness"] == "missing"
    assert outcome(financial(), *facts)["outcome"] == "not_met"
    assert outcome(financial(aggregation_method="cumulative"), *facts)["outcome"] == "met"
    assert outcome(req, *facts[:2], period(4, 2016, "9000000", currency="USD"))["outcome"] == "insufficient_information"


def test_net_worth_and_profit_sign_conditions():
    net = criterion("Net worth", "financial", "The bidder must have positive net worth.", operator="greater_than",
                    measurement_period="ending 31 March 2016")
    profit = criterion("Profit or loss", "financial", "The bidder shall not incur a net loss.", operator="prohibited",
                       measurement_period="ending 31 March 2016")
    row = period(2, 2016, None, net_worth="-2", net_profit="0")
    assert outcome(net, row)["outcome"] == "not_met"
    assert outcome(profit, row)["outcome"] == "met"


def test_explicit_non_march_financial_period():
    req = financial(measurement_period="ending 31 December 2016")
    calendar = fact(2, "financials", currency="INR", period_start="2016-01-01", period_end="2016-12-31",
                    maintenance_turnover="3100000")
    row = outcome(req, calendar)
    assert row["outcome"] == "met"
    assert row["calculation"][0]["financial_year"] == "2016"


def test_unaudited_figures_do_not_establish_an_audited_requirement():
    req = financial(measurement_period="ending 31 March 2016").model_copy(update={
        "original_requirement": "Audited financial statements must establish maintenance turnover greater than INR 30 lakh.",
    })
    assert outcome(req, period(2, 2016, "3100000", audited_status="unaudited"))["outcome"] == "insufficient_information"
    assert outcome(req, period(2, 2016, "3100000", audited_status="audited"))["outcome"] == "met"


def test_incorporation_and_workforce_use_historical_cutoff():
    req = criterion("Company age", "experience", "Company must be at least three years old.", operator="greater_than_or_equal",
                    numeric_value=3, unit="years")
    snapshot = inputs([req])
    snapshot["facts"][0]["data"] = {"incorporation_date": "2018-01-01", "commencement_date": "2010-01-01"}
    result = assess(snapshot)["results"][0]
    assert result["outcome"] == "not_met"
    assert result["reference_date"] == "2017-03-01"
    workforce = criterion("Total employees", "workforce", "At least 100 total employees.", unit="employees",
                         operator="greater_than_or_equal", numeric_value=100)
    assert outcome(workforce, fact(2, "workforce", category="Total employees", employee_count=0, effective_date="2016-03-01"),
                   fact(3, "workforce", category="Total employees", employee_count=100, effective_date="2018-03-01"))["outcome"] == "not_met"
    assert outcome(workforce, fact(3, "workforce", category="Total employees", employee_count=100, effective_date="2018-03-01"))["outcome"] == "insufficient_information"


def document(fact_id, status="unverified"):
    return {"fact_id": fact_id, "document_archived_at": None, "issue_date": "2015-01-01",
            "expiry_date": None, "verification_status": status}


def test_certifications_match_exact_standard_and_validity():
    req = criterion("Required certification", "certification", "The bidder must hold ISO 27001:2013.",
                    text_value="ISO 27001:2013", operator="required")
    def iso(expiry):
        return fact(2, "certifications", name="ISO 27001", standard="ISO 27001", version="2013",
                    issue_date="2015-01-01", expiry_date=expiry)
    good = outcome(req, iso("2018-01-01"), links=[document(2)])
    assert (good["outcome"], good["evidence_readiness"]) == ("met", "unverified")
    assert outcome(req, iso(None))["outcome"] == "insufficient_information"
    expired = outcome(req, iso("2016-12-31"))
    assert (expired["outcome"], expired["evidence_readiness"]) == ("insufficient_information", "expired")


def project(i, **data):
    return fact(i, "projects", **({"name": f"Maintenance {i}", "client": "Example PSU", "work_order": "ORDER1",
        "client_type": "PSU", "government_or_psu": "yes", "status": "completed", "service_categories": ["Hardware maintenance"],
        "location": "Delhi", "start_date": "2015-01-01", "completion_date": "2016-01-01", "currency": "INR"} | data))


def test_project_count_deduplicates_contracts_and_excludes_geo_government_and_ongoing():
    req = criterion("Completed projects", "experience", "At least two completed projects for a PSU in Delhi.",
                    text_value="Hardware maintenance", operator="greater_than_or_equal", numeric_value=2, unit="projects")
    records = [project(2), project(3), project(4, location="Chennai", work_order="OTHER"),
               project(5, government_or_psu="no", work_order="PRIVATE"), project(6, status="ongoing", completion_date=None, work_order="NEW")]
    result = outcome(req, *records)
    assert result["outcome"] == "insufficient_information"
    assert sum(row["included"] for row in result["calculation"]) == 1
    assert outcome(req, *records, project(7, work_order="ORDER2"))["outcome"] == "met"
    complete = fact(8, "declarations", declaration_type="Project portfolio complete", effective_date="2017-03-01",
                    status="declared_clear", verification_status="verified")
    assert outcome(req, *records, complete)["outcome"] == "not_met"
    department_only = req.model_copy(update={"original_requirement": "At least two completed projects for a Government Department in Delhi."})
    assert outcome(department_only, project(2), project(7, work_order="ORDER2"), complete)["outcome"] == "not_met"


def test_equipment_boundary_and_measurement_scope():
    req = criterion("Equipment maintenance volume", "experience", "At least 100 computers per year in each Department in Delhi.",
                    operator="greater_than_or_equal", numeric_value=100, unit="computers", frequency="annual")
    complete = fact(8, "declarations", declaration_type="Project portfolio complete", effective_date="2017-03-01",
                    status="declared_clear", verification_status="verified")
    assert outcome(req, project(2, devices_maintained=100, device_type="computers", device_measurement="annual"), complete)["outcome"] == "met"
    assert outcome(req, project(2, devices_maintained=99, device_type="computers", device_measurement="annual"), complete)["outcome"] == "not_met"
    assert outcome(req, project(2, devices_maintained=100, device_type="computers", device_measurement="project_total"), complete)["outcome"] == "insufficient_information"


def test_ongoing_at_cutoff_only_counts_when_expressly_allowed():
    req = criterion("Completed projects", "experience", "At least one completed project.", operator="greater_than_or_equal",
                    numeric_value=1, unit="projects")
    record = project(2, completion_date="2018-01-01")
    assert outcome(req, record)["outcome"] == "insufficient_information"
    allowed = req.model_copy(update={"original_requirement": "At least one project. Ongoing projects are eligible."})
    assert outcome(allowed, record)["outcome"] == "met"


def test_logic_and_partial_coverage_propagate_review():
    assert logic("AND", ["not_met", "requires_review"]) == "not_met"
    assert logic("OR", ["not_met", "insufficient_information"]) == "insufficient_information"
    assert logic("OR", ["met", "requires_review"]) == "met"
    assert logic("OR", ["not_met", "not_met", "not_applicable"]) == "not_met"
    req = financial(measurement_period="ending 31 March 2016")
    snapshot = inputs([req], [period(2, 2016, "4000000")], status="partial", unresolved=["p3c4"], evidence="conflicting")
    run = assess(snapshot)
    assert run["overall"] == "manual_review_required"
    assert run["results"][0]["outcome"] == "met"
    assert run["results"][1]["outcome"] == "requires_review" and run["results"][1]["source_pages"] == [3]
    unverified = req.model_copy(update={"verification_status": "manual_review"})
    assert assess(inputs([unverified]))["overall"] == "insufficient_verified_criteria"
    unknown = criterion("Unique benchmark", "other", "A custom benchmark is required.", operator="required")
    assert outcome(unknown)["outcome"] == "requires_review"


def test_verified_conditional_exemption_only():
    words = "Maintenance turnover must exceed INR 30 lakh. MSMEs are exempt."
    req = criterion("Maintenance turnover", "financial", words, exemptions=["MSMEs are exempt"], currency="INR",
                    numeric_value=3000000, operator="greater_than")
    registration = fact(2, "registrations", registration_type="Udyam/MSME", verification_status="verified",
                        issue_date="2016-01-01", expiry_date="2018-01-01")
    snapshot = inputs([req], [registration])
    snapshot["facts"][0]["data"]["msme_status"] = "yes"
    assert assess(snapshot)["results"][0]["outcome"] == "requires_review"
    snapshot["links"] = [document(2, "verified")]
    assert assess(snapshot)["results"][0]["outcome"] == "not_applicable"


def setup_run(database, results, *, status="complete"):
    doc = database.save_document("1" * 64, "fixture.pdf", Path("unused.pdf"))
    metadata = DocumentMetadata(document_type="tender", tender_id="PHASE-2C")
    analysis = database.save_analysis(doc, "fixture", ValidatedExtraction(metadata=metadata, verified_changes=[],
                                                                            unverified_changes=[], notices=[]))
    tender = database.register_tender("PHASE-2C", analysis_id=analysis)
    identifier = save_run(database, source_analysis(database, doc), uuid4().hex, "fixture",
                          Result(criteria=results, status=status, notices=[], diagnostics={}))
    return tender, identifier


def test_api_history_freshness_request_aliases_and_deliberate_reassessment(tmp_path):
    with TestClient(create_app(tmp_path / "isolated.db", tmp_path / "uploads", allowed_hosts=("testserver",))) as client:
        db = client.app.state.services.database
        tender, extraction = setup_run(db, [financial(measurement_period="ending 31 March 2016")])
        prefix = f"/api/assessments/tenders/{tender}"
        payload = {"eligibility_run_id": extraction, "request_id": str(uuid4())}
        assert client.post(prefix + "/runs", json=payload).status_code == 409
        store = CompanyStore(db)
        store.save_fact("identity", {"legal_name": "Example"})
        saved = store.save_fact("financials", {
            "financial_year": "2015-16", "period_start": "2015-04-01", "period_end": "2016-03-31", "maintenance_turnover": "30 lakh",
        })
        assert client.post(prefix + "/runs", json=payload | {"eligibility_run_id": extraction + 100}).status_code == 404
        first = client.post(prefix + "/runs", json=payload).json()["id"]
        alias = payload | {"request_id": str(uuid4())}
        assert client.post(prefix + "/runs", json=alias).json()["id"] == first
        assert client.get(prefix + "/latest").json()["overall"] == "mandatory_requirements_not_met"
        store.save_fact("financials", {"maintenance_turnover": "30.01 lakh"}, saved["id"])
        assert client.post(prefix + "/runs", json=alias).json()["id"] == first
        assert client.get(f"{prefix}/runs/{first}/freshness").json()["outdated"]
        second = client.post(prefix + "/runs", json=payload | {"request_id": str(uuid4())}).json()["id"]
        assert client.get(prefix + "/latest").json()["overall"] == "mandatory_requirements_met"
        third = client.post(prefix + "/runs", json=payload | {"request_id": str(uuid4()), "force_reassessment": True}).json()["id"]
        assert first < second < third
        assert len(client.get(prefix + "/runs").json()) == 3
        historical = client.get(f"{prefix}/runs/{first}/criteria/E-001").json()
        assert historical["facts"][0]["data"]["maintenance_turnover"] == "3000000"
        assert client.get(f"{prefix}/runs/{first}/criteria/E-001/evidence").json()["tender"]["pages"] == [1]
        assert client.get(f"/api/assessments/tenders/999/runs/{first}").status_code == 404


def test_real_cutn_and_fictional_nexora_in_isolated_database(tmp_path):
    path = next((Path(__file__).resolve().parents[1] / "uploads").glob("f8fdbf17*.pdf"), None)
    if path is None:
        pytest.skip("The locally uploaded CUTN PDF is unavailable.")
    db = TenderDatabase(tmp_path / "cutn.db")
    db.initialize()
    company = CompanyStore(db)
    import_demo(company)
    pages = extract_pages(path.read_bytes(), transitions=False)
    fields, evidence = resolve_metadata(inspect_metadata(pages), pages)
    extraction = validate_evidence(DocumentExtraction(document_type="tender", metadata_evidence=evidence, **fields), pages)
    document_id = db.save_document(path.stem, "CUTN tender.pdf", path)
    analysis_id = db.save_analysis(document_id, "deterministic", extraction)
    tender_id = db.register_tender(fields["tender_id"], analysis_id=analysis_id)
    raw = extract_eligibility(pages, rules_only=True)
    eligibility_id = save_run(db, source_analysis(db, document_id), uuid4().hex, "deterministic", raw)
    from assessment_store import get, start
    run = get(db, tender_id, start(db, tender_id, eligibility_id, str(uuid4())))
    by_name = {row["criterion_name"]: row for row in run["results"]}
    assert run["overall"] == "mandatory_requirements_not_met"
    assert run["partial_coverage"] and "Competing" in run["reference_basis"]
    assert by_name["Maintenance turnover"]["outcome"] == "not_met"
    assert [row["value"] for row in by_name["Maintenance turnover"]["calculation"]] == [None, "2200000", "3400000"]
    assert by_name["Trade experience"]["outcome"] == "insufficient_information"
    assert by_name["Minimum bidder experience"]["outcome"] == "requires_review"
    assert by_name["Firm or company registration"]["outcome"] == "requires_review"
    assert by_name["Previous maintenance experience"]["outcome"] == "requires_review"
    assert by_name["On-site maintenance expertise"]["outcome"] == "requires_review"
    assert any(row["criterion_id"].startswith("unresolved-") and row["source_pages"] == [3] for row in run["results"])


def test_nested_groups_and_optional_failures():
    req = financial(measurement_period="ending 31 March 2016")
    outer = req.model_copy(update={"logical_group": Logic(group_id="outer", operator="AND")})
    first = req.model_copy(update={"criterion_id": "E-002", "logical_group": Logic(group_id="alternatives", parent_group_id="outer", operator="OR"),
                                   "numeric_value": Decimal("9000000")})
    second = req.model_copy(update={"criterion_id": "E-003", "logical_group": first.logical_group})
    optional = req.model_copy(update={"criterion_id": "E-004", "mandatory_status": "optional", "numeric_value": Decimal("9000000")})
    run = assess(inputs([outer, first, second, optional], [period(2, 2016, "4000000")]))
    assert run["overall"] == "mandatory_requirements_met"
    assert run["groups"] == [{"reference": "outer", "outcome": "met"}]


def test_migration_from_five_preserves_company_records(tmp_path):
    db = TenderDatabase(tmp_path / "v5.db")
    db.initialize()
    store = CompanyStore(db)
    before = store.save_fact("identity", {"legal_name": "Migration fixture"})
    with db.connect(write=True) as connection:
        for table in ("assessment_requests", "assessment_results", "assessment_runs"):
            connection.execute(f"DROP TABLE {table}")
        connection.execute("PRAGMA user_version = 5")
    db.initialize()
    db.initialize()
    assert store.profile() == before
    with db.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 8
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()
