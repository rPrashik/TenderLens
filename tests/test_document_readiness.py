from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pymupdf
import pytest

from company_demo import import_demo
from company_store import CompanyStore
from database import TenderDatabase
from document_readiness import evaluate
from document_requirements import canonical_keys, cited, extract_requirements
from eligibility import extract_tables
from evidence_validator import validate_evidence
from pdf_ingestion import ExtractedPage, ingest_pdf, read_open_pdf
import readiness_store as store
from schemas import DocumentExtraction
from tender_api.main import create_app
from tender_metadata import inspect_metadata, resolve_metadata


def page(text, number=1):
    return ExtractedPage(number, text, False)


def req(text):
    return extract_requirements((page(text),), ask_model=False)["requirements"][0] | {"id": 1}


def snapshot(rows, documents=(), facts=(), decisions=None, reviews=None, *, date_status="verified", coverage="complete"):
    return {
        "requirements": rows, "evidence": list(documents), "facts": list(facts), "decisions": decisions or {},
        "reviews": reviews or {}, "coverage": coverage, "deadline": "2017-03-03",
        "analysis": {"metadata": {"bid_submission_deadline": "2017-03-03"},
                     "metadata_evidence": {"bid_submission_deadline": {"status": date_status}}},
    }


def proof(i, category, *, state="verified", expiry=None, issue="2016-01-01", refs=(), authority=None):
    return {"id": i, "category": category, "original_filename": f"evidence-{i}.pdf", "verification_status": state,
            "expiry_date": expiry, "issue_date": issue, "fact_ids": list(refs), "issuing_authority": authority}


def financial(i, year, audited="audited"):
    return {"id": i, "kind": "financials", "data": {"financial_year": year, "audited_status": audited}}


def test_source_citations_taxonomy_dedup_and_post_award_exclusion():
    pages = (page("The bidder shall submit a Certificate of incorporation. The successful bidder shall furnish a bank guarantee after award."),
             page("Bidders must enclose company incorporation proof.", 2))
    result = extract_requirements(pages, ask_model=False)
    rows = result["requirements"]
    assert len(rows) == 1 and rows[0]["key"] == "incorporation"
    assert [cite["page"] for cite in rows[0]["citations"]] == [1, 2]
    assert all(cite["quote"] in pages[cite["page"] - 1].text for cite in rows[0]["citations"])
    assert cited(page("The company has no related instructions."), "submit incorporation proof") is None
    assert canonical_keys("Incorporation proof") == canonical_keys("Company incorporation certificate")


def test_two_years_available_is_incomplete_and_multiple_documents_cover_all():
    item = req("The bidder must enclose audited financial statements for 2013-14, 2014-15 and 2015-16.")
    facts = [financial(1, "2013-2014"), financial(2, "2014-2015"), financial(3, "2015-2016")]
    a = proof(1, "Audited financial statements", refs=[1, 2])
    b = proof(2, "Audited financial statements", refs=[3])
    _, results = evaluate(snapshot([item], [a], facts))
    assert results[0]["status"] == "incomplete" and results[0]["missing_periods"] == ["2015-2016"]
    summary, results = evaluate(snapshot([item], [a, b], facts))
    assert results[0]["status"] == "ready" and summary["percentage"] == 100
    b["verification_status"] = "unverified"
    _, results = evaluate(snapshot([item], [a, b], facts))
    assert results[0]["status"] == "available_unverified"
    assert results[0]["unverified_periods"] == ["2015-2016"]
    assert evaluate(snapshot([item]))[1][0]["status"] == "missing"


def test_checklist_table_requires_literal_source_cells_and_carries_provenance():
    source = page("Document submission checklist\n1\nAuthorization letter\nMandatory")
    tables = {1: ["1 | Authorization letter | Mandatory", "2 | GST registration | Required"]}
    rows = extract_requirements((source,), tables=tables, ask_model=False)["requirements"]
    assert len(rows) == 1 and rows[0]["key"] == "authorization"
    assert rows[0]["mandatory"] == "mandatory" and rows[0]["citations"][0]["method"] == "table"


def test_previous_financial_periods_use_dated_records_and_a_resolved_reference():
    item = req("The bidder shall submit audited financial statements for the previous two financial years.")
    fiscal = financial(1, "2015-2016")
    fiscal["data"]["period_end"] = "2016-03-31"
    _, rows = evaluate(snapshot([item], [proof(1, "Audited financial statements", refs=[1])], [fiscal]))
    assert rows[0]["status"] == "incomplete" and rows[0]["missing_periods"] == ["2014-2015"]
    assert evaluate(snapshot([item], facts=[fiscal], date_status="conflicting"))[1][0]["status"] == "requires_review"


def test_alternatives_count_once_and_partial_metric_never_shows_full_readiness():
    item = req("The bidder must enclose audited financial statements or financial statement showing turnover duly certified by a Chartered Accountant for 2014-15 and 2015-16.")
    assert item["alternatives"] == ["audited_statements", "turnover_certificate"]
    fiscal = [financial(1, "2014-2015"), financial(2, "2015-2016")]
    first = proof(1, "Audited financial statements", refs=[1])
    second = proof(2, "Turnover certificate", refs=[2], authority="Chartered Accountant")
    # Distinct alternatives must each establish the entire requirement.
    assert evaluate(snapshot([item], [first, second], fiscal))[1][0]["status"] == "incomplete"
    first["fact_ids"] = [1, 2]
    summary, results = evaluate(snapshot([item], [first], fiscal, coverage="partial"))
    assert results[0]["status"] == "ready"
    assert summary["mandatory"] == 1 and summary["mandatory_ready"] == 1
    assert summary["percentage"] is None and summary["provisional"]
    optional = item | {"id": 2, "mandatory": "optional"}
    assert evaluate(snapshot([item, optional], [first], fiscal))[0]["mandatory"] == 1


def test_unspecified_relationship_needs_explicit_review():
    item = req("The bidder shall produce back up documents like Purchase Orders, Work Completion Certificates for previous work.")
    order = proof(1, "Work order")
    decision = {"1": {1: {"action": "linked", "payload": {"option": "work_order", "scope_confirmed": True}}}}
    assert evaluate(snapshot([item], [order], decisions=decision, reviews={"1": {"note": "Inspected"}}))[1][0]["status"] == "requires_review"
    assert evaluate(snapshot([item], [order], decisions=decision, reviews={"1": {"alternative_mode": "any"}}))[1][0]["status"] == "ready"
    assert evaluate(snapshot([item], [order], decisions=decision, reviews={"1": {"alternative_mode": "all"}}))[1][0]["status"] == "missing"


def test_certificate_validity_uses_historical_date_and_exact_scope():
    item = req("The bidder must submit a valid ISO 9001 certificate.")
    cert = {"id": 3, "kind": "certifications", "data": {
        "name": "ISO 9001", "issue_date": "2016-01-01", "expiry_date": "2017-04-01",
    }}
    document = proof(1, "ISO 9001", expiry="2017-04-01", refs=[3])
    assert evaluate(snapshot([item], [document], [cert]))[1][0]["status"] == "ready"
    assert evaluate(snapshot([item], [document], [cert], date_status="conflicting"))[1][0]["status"] == "requires_review"
    document["expiry_date"] = "2017-02-01"
    assert evaluate(snapshot([item], [document], [cert]))[1][0]["status"] == "expired"
    assert evaluate(snapshot([item], [proof(3, "Certification", expiry="2017-04-01")]))[1][0]["status"] == "requires_review"


def test_signature_attestation_manual_link_and_tender_specific_preparation():
    signed = req("The bidder must submit a duly signed non-blacklisting declaration.")
    verified_pdf = proof(1, "Non-blacklisting declaration")
    assert evaluate(snapshot([signed], [verified_pdf]))[1][0]["status"] == "preparation_required"
    decision = {"1": {1: {"action": "linked", "payload": {"option": "non_blacklisting"}}}}
    assert evaluate(snapshot([signed], [verified_pdf], decisions=decision))[1][0]["status"] == "available_unverified"
    decision["1"][1]["payload"]["signature_confirmed"] = True
    assert evaluate(snapshot([signed], [verified_pdf], decisions=decision))[1][0]["status"] == "ready"
    incorporation = req("The bidder must produce a self-attested incorporation certificate.")
    assert evaluate(snapshot([incorporation], [proof(1, "Incorporation certificate")]))[1][0]["status"] == "available_unverified"


def test_emd_exemption_requires_dated_registered_proof():
    item = req("The bidder must enclose EMD unless registered with NSIC.")
    registration = {"id": 3, "kind": "registrations", "data": {
        "registration_type": "NSIC", "verification_status": "verified", "issue_date": "2015-01-01", "expiry_date": "2018-01-01",
    }}
    unverified = proof(1, "NSIC certificate", expiry="2018-01-01", state="unverified", refs=[3])
    assert evaluate(snapshot([item], [unverified], [registration]))[1][0]["status"] == "preparation_required"
    unverified["verification_status"] = "verified"
    summary, rows = evaluate(snapshot([item], [unverified], [registration]))
    assert rows[0]["status"] == "not_applicable" and summary["mandatory"] == 0


def setup_tender(database, uploads, wording="The bidder shall submit an incorporation certificate."):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((60, 65), wording)
        raw = pdf.tobytes()
    document = ingest_pdf(raw, uploads)
    doc_id = database.save_document(document.sha256, "original.pdf", document.path)
    analysis = validate_evidence(DocumentExtraction(document_type="tender", tender_id="READINESS-TEST"), document.pages)
    analysis_id = database.save_analysis(doc_id, "fixture", analysis)
    tender_id = database.register_tender("READINESS-TEST", analysis_id=analysis_id)
    return tender_id, doc_id, raw


def await_job(client, identifier):
    for _ in range(150):
        job = client.get(f"/api/document-readiness/jobs/{identifier}").json()
        if job["status"] not in {"queued", "running"}:
            return job
        sleep(.025)
    raise AssertionError("Readiness job did not finish.")


def test_api_extraction_links_reassessment_freshness_and_concurrent_tasks(tmp_path):
    with TestClient(create_app(tmp_path / "test.db", tmp_path / "uploads", allowed_hosts=("testserver",))) as client:
        db = client.app.state.services.database
        company = CompanyStore(db)
        company.save_fact("identity", {"legal_name": "Evidence test"})
        tender, document, content = setup_tender(db, tmp_path / "uploads")
        prefix = f"/api/document-readiness/tenders/{tender}"
        endpoint = prefix + f"/documents/{document}/jobs"
        response = client.post(endpoint, json={"use_model": False})
        assert response.status_code == 202, response.text
        saved = await_job(client, response.json()["id"])
        assert saved["status"] == "complete", saved
        extraction_id = saved["requirement_run_id"]
        item = client.get(f"{prefix}/extractions/{extraction_id}").json()["requirements"][0]
        assert item["citations"][0]["page"] == 1
        payload = {"extraction_id": extraction_id, "request_id": str(uuid4())}
        initial = client.post(prefix + "/assessments", json=payload).json()["id"]
        alias = payload | {"request_id": str(uuid4())}
        assert client.post(prefix + "/assessments", json=alias).json()["id"] == initial
        with ThreadPoolExecutor(max_workers=4) as pool:
            batches = list(pool.map(lambda _: store.generate_tasks(db, tender, initial), range(6)))
        identifiers = {row["task_ids"][0] for row in batches}
        assert len(identifiers) == 1 and sum(row["created"] for row in batches) == 1
        checklist = db.list_checklist(tender_id=tender)
        assert checklist[0]["source_page"] == 1 and checklist[0]["due_date"] is None
        uploaded = client.post("/api/company/documents", files={"file": ("company.pdf", content, "application/pdf")},
                               data={"category": "Incorporation certificate"}).json()
        evidence_id = uploaded["id"]
        target = f"{prefix}/requirements/{item['id']}"
        assert client.post(target + "/links", json={"evidence_id": evidence_id, "option": "certification"}).status_code == 422
        assert client.post(target + "/links", json={"evidence_id": evidence_id, "option": "incorporation", "source_page": 2}).status_code == 422
        bind = {"evidence_id": evidence_id, "option": "incorporation", "source_page": 1}
        first_link = client.post(target + "/links", json=bind)
        assert first_link.status_code == 201, first_link.text
        assert client.post(target + "/links", json=bind).json() == first_link.json()
        assert client.get(f"{prefix}/assessments/{initial}").json()["outdated"]
        assert client.post(f"{prefix}/assessments/{initial}/tasks", json={}).status_code == 409
        assert client.post(prefix + "/assessments", json=alias).json()["id"] == initial
        current = client.post(prefix + "/assessments", json=payload | {"request_id": str(uuid4())}).json()["id"]
        assert client.get(f"{prefix}/assessments/{current}").json()["results"][0]["status"] == "available_unverified"
        assert client.patch(f"/api/company/documents/{evidence_id}", json={"verification_status": "verified"}).status_code == 200
        current = client.post(prefix + "/assessments", json=payload | {"request_id": str(uuid4())}).json()["id"]
        assert client.get(f"{prefix}/assessments/{current}").json()["percentage"] == 100
        assert client.get(target).json()["tasks"][0]["can_complete"]
        assert client.post(target + "/unlink", json={"evidence_id": evidence_id}).status_code == 200
        detail = client.get(target).json()
        assert detail["suggestions"] == []
        assert [decision["action"] for decision in detail["decisions"]] == ["removed", "linked"]
        assert client.get(f"{prefix}/assessments/{initial}").json()["results"][0]["status"] == "missing"
        assert client.get("/api/tenders").json()[0]["document_readiness"]["outdated"]
        assert client.get(f"/api/document-readiness/tenders/999/requirements/{item['id']}").status_code == 404


def test_queued_extraction_can_be_cancelled_and_has_no_persisted_results(tmp_path):
    gate = Event()
    with TestClient(create_app(tmp_path / "test.db", tmp_path / "uploads", allowed_hosts=("testserver",))) as client:
        db = client.app.state.services.database
        tender, document, _ = setup_tender(db, tmp_path / "uploads")
        client.app.state.services.jobs.pool.submit(gate.wait, 3)
        try:
            job = client.post(f"/api/document-readiness/tenders/{tender}/documents/{document}/jobs", json={"use_model": False}).json()
            cancelled = client.post(f"/api/document-readiness/jobs/{job['id']}/cancel").json()
            assert cancelled["status"] == "cancelled"
            assert store.extraction_list(db, tender) == []
        finally:
            gate.set()


def test_version_six_migration_preserves_completed_tasks(tmp_path):
    db = TenderDatabase(tmp_path / "migration.db")
    db.initialize()
    CompanyStore(db).save_fact("identity", {"legal_name": "Existing company"})
    tender = db.register_tender("PRESERVE")
    with db.connect(write=True) as connection:
        for table in ("requirement_tasks", "readiness_requests", "readiness_results", "readiness_runs",
                      "requirement_decisions", "document_requirements", "requirement_runs"):
            connection.execute(f"DROP TABLE {table}")
        connection.execute("PRAGMA user_version=6")
        connection.execute(
            """INSERT INTO checklist_tasks(tender_id,task_type,title,description,deduplication_key)
               VALUES (?,'review_deadline','Existing task','Existing description','existing-task')""", (tender,),
        )
    db.initialize()
    db.initialize()
    assert CompanyStore(db).profile()["data"]["legal_name"] == "Existing company"
    assert db.list_checklist()[0]["title"] == "Existing task"
    with db.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 8
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()


def test_actual_cutn_requirements_against_unmodified_nexora(tmp_path):
    original = next((Path(__file__).resolve().parents[1] / "uploads").glob("f8fdbf17*.pdf"), None)
    if not original:
        pytest.skip("The uploaded CUTN original is unavailable.")
    database = TenderDatabase(tmp_path / "cutn.db")
    database.initialize()
    import_demo(CompanyStore(database))
    with pymupdf.open(original) as pdf:
        pages = read_open_pdf(pdf, transitions=False)
        output = extract_requirements(pages, tables=extract_tables(pdf, pages), ask_model=False)
    fields, evidence = resolve_metadata(inspect_metadata(pages), pages)
    analysis = validate_evidence(DocumentExtraction(document_type="tender", metadata_evidence=evidence, **fields), pages)
    doc = database.save_document(original.stem, "T36_1617_IT_AMC.pdf", original)
    rid = database.save_analysis(doc, "local-rules", analysis)
    tender = database.register_tender(fields["tender_id"], analysis_id=rid)
    extracted = store.save_extraction(database, database.get_document(doc), str(uuid4()), output)
    result = store.readiness_run(database, tender, store.readiness_start(database, tender, extracted, str(uuid4())))
    by_key = {row["requirement"]["key"]: row for row in result["results"]}
    assert result["provisional"] and result["counts"]["ready"] == 0
    assert by_key["incorporation"]["status"] == "missing"
    finance = by_key["audited_statements"]
    assert set(finance["requirement"]["alternatives"]) == {"audited_statements", "turnover_certificate"}
    assert finance["missing_periods"] == ["2013-2014", "2014-2015", "2015-2016"]
    assert {ref["page"] for ref in finance["requirement"]["citations"]} == {15}
    assert by_key["downtime"]["status"] == "requires_review"
    assert any(row["requirement"]["key"] == "non_blacklisting" for row in result["results"])
    assert store.generate_tasks(database, tender, result["id"])["created"] > 0
