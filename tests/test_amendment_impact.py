"""Synthetic amendment cases. These fixtures are not public corrigenda."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from amendment_impact import preview, public_version, version_rows
from amendment_reassessment import process, retry, select
from assessment_store import get, start
from company_store import CompanyStore
from database import AmendmentDecisionError, TenderDatabase
from document_requirements import extract_requirements
from eligibility import Criterion, Result
from eligibility_store import save_run
from evidence_validator import validate_evidence
from pdf_ingestion import ExtractedPage
from readiness_store import generate_tasks, readiness_run, readiness_start, save_extraction
from requirement_amendments import identity
from schemas import DocumentChange, DocumentExtraction, MetadataEvidence
from tender_api.main import create_app


def original(database, *, deadline="2026-12-09T15:30:00", with_documents=True):
    doc_id = database.save_document("1" * 64, "Synthetic original tender.pdf", Path("fixture.pdf"))
    analysis = validate_evidence(DocumentExtraction(
        document_type="tender", tender_id="SYNTHETIC-IMPACT", bid_submission_deadline=deadline,
        metadata_evidence={"bid_submission_deadline": MetadataEvidence(status="verified")},
    ), ())
    aid = database.save_analysis(doc_id, "synthetic", analysis)
    tender = database.register_tender("SYNTHETIC-IMPACT", submission_deadline=deadline, analysis_id=aid)
    extraction = None
    if with_documents:
        requirements = extract_requirements((ExtractedPage(1, "1. The bidder shall submit an incorporation certificate.", False),), ask_model=False)
        extraction = save_extraction(database, database.get_document(doc_id), uuid4().hex, requirements)
    return tender, doc_id, extraction


def annual(amount="3000000", *, criterion_id="E-001", clause="1"):
    shown = "30" if amount == "3000000" else "50"
    wording = f"The bidder must have annual turnover greater than INR {shown} lakh for the financial year ending 31 March 2025."
    return Criterion(criterion_id=criterion_id, criterion_name="Annual turnover", category="financial",
                     original_requirement=wording, normalized_requirement=wording, operator="greater_than",
                     numeric_value=Decimal(amount), original_numeric_value=f"INR {shown} lakh", currency="INR", 
                     measurement_period="financial year ending 31 March 2025", clause_reference=clause,
                     mandatory_status="mandatory", verification_status="verified", source_pages=[1],
                     evidence_quotes=[{"page": 1, "quote": wording}])


def fixture(db, criteria=None, *, docs=True, status="complete", profile=True):
    tender, doc, proof = original(db, with_documents=docs)
    extraction = save_run(db, db.get_document(doc), uuid4().hex, "synthetic",
                          Result(criteria=criteria if criteria is not None else [annual()], status=status, notices=[], diagnostics={}))
    if profile:
        store = CompanyStore(db)
        store.save_fact("identity", {"legal_name": "Synthetic Example Company"})
        store.save_fact("financials", {"financial_year": "2024-25", "period_start": "2024-04-01",
                                       "period_end": "2025-03-31", "total_turnover": "45 lakh"})
    return tender, extraction, proof


def candidate(db, quote, *, deadline=False, source=None):
    if deadline:
        result = DocumentExtraction(document_type="corrigendum", tender_id="SYNTHETIC-IMPACT", changes=[
            DocumentChange(change_type="deadline", field_name="Bid submission deadline", source_page=1,
                           previous_value="2026-12-09T15:30:00", revised_value="2026-12-22T15:30:00", evidence_quote=quote),
        ])
    else:
        result = DocumentExtraction(document_type="corrigendum", tender_id="SYNTHETIC-IMPACT")
    validated = validate_evidence(result, (ExtractedPage(1, quote, False),))
    assert len(validated.verified_changes) == 1, validated
    doc_id = db.save_document(source or (uuid4().hex * 2), "SYNTHETIC corrigendum.pdf", Path("corrigendum.pdf"))
    db.save_analysis(doc_id, "synthetic", validated)
    return next(row["id"] for row in db.list_pending_amendments() if row["document_id"] == doc_id)


def view(db, amendment):
    with db.connect() as connection:
        return preview(connection, db._get_amendment(connection, amendment))


@pytest.fixture
def db(tmp_path):
    instance = TenderDatabase(tmp_path / "assessment.db")
    instance.initialize()
    return instance


def test_increase_reduction_successive_versions_and_read_only_preview(db):
    tender, extraction, _ = fixture(db)
    baseline = start(db, tender, extraction, "baseline")
    assert get(db, tender, baseline)["overall"] == "mandatory_requirements_met"
    increase = candidate(db, "Clause 1: Annual turnover: Previous: greater than INR 30 lakh; Revised: greater than INR 50 lakh.")
    with db.connect() as c:
        before = tuple(c.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in
                       ("requirement_versions", "assessment_runs", "amendment_reassessments"))
    proposed = view(db, increase)
    assert proposed["category"] == "financial_eligibility"
    assert proposed["effects"][0]["impact"] == "previously_met_now_not_met"
    assert proposed["effects"][0]["company_value"]
    with db.connect() as c:
        assert before == tuple(c.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in
                               ("requirement_versions", "assessment_runs", "amendment_reassessments"))
    assert db.apply_amendment(increase, proposed["preview_token"])
    assert get(db, tender, baseline)["outdated"]
    process(db, increase)
    run = get(db, tender)
    assert run["overall"] == "mandatory_requirements_not_met"
    assert get(db, tender, baseline)["results"][0]["outcome"] == "met"
    assert len(db.list_alerts()) == 1 and len(db.list_checklist()) == 1
    reduction = candidate(db, "Clause 1: Annual turnover: Previous: greater than INR 50 lakh; Revised: greater than INR 30 lakh.")
    proposed = view(db, reduction)
    assert proposed["effects"][0]["impact"] == "previously_not_met_now_met"
    assert db.apply_amendment(reduction, proposed["preview_token"])
    process(db, reduction)
    assert get(db, tender)["overall"] == "mandatory_requirements_met"
    assert any(row["superseded_by_amendment_id"] == reduction for row in db.list_checklist())
    with db.connect() as c:
        rows = [public_version(row) for row in version_rows(c, tender, "eligibility")]
    assert rows[1]["supersedes_id"] == rows[0]["id"]
    assert rows[0]["before"]["numeric_value"] == "3000000"
    assert rows[0]["after"]["numeric_value"] == rows[1]["before"]["numeric_value"] == "5000000"
    assert not db.apply_amendment(reduction, proposed["preview_token"])
    process(db, reduction)
    assert len(db.list_alerts()) == 2 and len(db.list_amendment_history()) == 2


def test_unmatched_conflicting_and_ambiguous_mapping_requires_review(db):
    fixture(db, [annual(criterion_id="E-001", clause="1"), annual(criterion_id="E-002", clause="2")])
    conflicting = candidate(db, "Clause 1: Annual turnover: Previous: INR 45 lakh; Revised: INR 50 lakh.")
    assert view(db, conflicting)["outcome"] == "conflict"
    with pytest.raises(AmendmentDecisionError):
        db.apply_amendment(conflicting, "a" * 64)
    ambiguous = candidate(db, "Annual turnover: Previous: INR 30 lakh; Revised: INR 50 lakh.")
    assert view(db, ambiguous)["outcome"] == "ambiguous_match"
    from amendment_impact import confirm
    confirm(db, ambiguous, "E-002")
    assert view(db, ambiguous)["outcome"] == "ready_to_apply"
    assert view(db, ambiguous)["changes"][0]["before"]["clause_reference"] == "2"
    missing = candidate(db, "Clause 12: Annual turnover: Previous: INR 30 lakh; Revised: INR 50 lakh.")
    assert view(db, missing)["outcome"] == "missing_requirement"


def test_add_certification_reassesses_qualification_and_readiness(db):
    tender, extraction, documents = fixture(db)
    start(db, tender, extraction, "baseline")
    old = readiness_start(db, tender, documents, "baseline")
    addon = candidate(db, "Clause 8: Add Certification: The bidder must hold valid ISO 27001 certification.")
    proposed = view(db, addon)
    assert proposed["operation"] == "add"
    assert {change["domain"] for change in proposed["changes"]} == {"eligibility", "documents"}
    assert db.apply_amendment(addon, proposed["preview_token"])
    process(db, addon)
    job = select(db, amendment_id=addon)[0]
    assert job["status"] == "complete", job
    updated = get(db, tender, job["assessment_id"])
    assert any(row["criterion_name"] == "Required certification" and row["outcome"] == "insufficient_information"
               and row["evidence_readiness"] == "missing" for row in updated["results"])
    ready = readiness_run(db, tender, job["readiness_id"])
    assert len(ready["results"]) == 2 and readiness_run(db, tender, old)["outdated"]
    assert any(row["requirement"]["standard"] == "ISO 27001" for row in ready["results"])
    assert "newly_required_evidence" in {row["alert_type"] for row in db.list_alerts()}


def test_document_withdrawal_supersedes_open_tasks_only(db):
    tender, _, documents = fixture(db)
    initial = readiness_start(db, tender, documents, "before")
    task = generate_tasks(db, tender, initial)["task_ids"][0]
    withdrawal = candidate(db, "Clause 1: Remove incorporation certificate: 1. The bidder shall submit an incorporation certificate.")
    proposed = view(db, withdrawal)
    assert proposed["operation"] == "remove"
    assert db.apply_amendment(withdrawal, proposed["preview_token"])
    process(db, withdrawal)
    job = select(db, amendment_id=withdrawal)[0]
    assert readiness_run(db, tender, job["readiness_id"])["applicable"] == 0
    assert readiness_run(db, tender, initial)["applicable"] == 1
    assert next(row for row in db.list_checklist() if row["id"] == task)["superseded_by_amendment_id"] == withdrawal
    with db.connect() as c:
        assert c.execute("SELECT count(*) FROM document_requirements").fetchone()[0] == 1


def test_concurrent_stale_approval_and_transaction_rollback(db):
    tender, extraction, _ = fixture(db)
    start(db, tender, extraction, "before")
    amendment = candidate(db, "Annual turnover: Existing: INR 30 lakh; Revised: INR 50 lakh.")
    preview_token = view(db, amendment)["preview_token"]
    store = CompanyStore(db)
    record = store.list_facts("financials")[0]
    store.save_fact("financials", {"total_turnover": "44 lakh"}, record["id"])
    with pytest.raises(AmendmentDecisionError, match="outdated"):
        db.apply_amendment(amendment, preview_token)
    preview_token = view(db, amendment)["preview_token"]
    with db.connect(write=True) as c:
        c.execute("""CREATE TRIGGER fail_reassessment BEFORE INSERT ON amendment_reassessments
                     BEGIN SELECT RAISE(ABORT, 'test rollback'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="test rollback"):
        db.apply_amendment(amendment, preview_token)
    assert db.get_amendment(amendment)["application_status"] == "pending"
    assert db.list_amendment_history() == []
    with db.connect(write=True) as c:
        assert not version_rows(c, tender)
        c.execute("DROP TRIGGER fail_reassessment")
    with ThreadPoolExecutor(max_workers=4) as pool:
        values = list(pool.map(lambda _: db.apply_amendment(amendment, preview_token), range(4)))
    assert sum(values) == 1
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: process(db, amendment), range(2)))
    assert len(db.list_amendment_history()) == len(db.list_alerts()) == 1


def test_reassignment_failure_retry_keeps_approval(db, monkeypatch):
    import assessment_store

    tender, extraction, _ = fixture(db, docs=False)
    prior = start(db, tender, extraction, "before")
    amendment = candidate(db, "Annual turnover: Previous: INR 30 lakh; Revised: INR 50 lakh.")
    assert db.apply_amendment(amendment, view(db, amendment)["preview_token"])
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise RuntimeError("synthetic failure")
        patch.setattr(assessment_store, "start", fail)
        process(db, amendment)
    assert select(db, amendment_id=amendment)[0]["status"] == "failed"
    assert get(db, tender, prior)["outdated"]
    assert db.get_amendment(amendment)["application_status"] == "applied"
    retry(db, amendment)
    process(db, amendment)
    assert select(db, amendment_id=amendment)[0]["status"] == "complete"
    assert len(db.list_amendment_history()) == 1


def test_missing_profile_does_not_block_document_reassessment(db):
    tender, _, _ = fixture(db, profile=False)
    amendment = candidate(db, "Clause 8: Add Certification: The bidder must hold valid ISO 27001 certification.")
    assert db.apply_amendment(amendment, view(db, amendment)["preview_token"])
    process(db, amendment)
    job = select(db, amendment_id=amendment)[0]
    assert job["status"] == "failed" and "company profile" in job["error"]
    assert readiness_run(db, tender, job["readiness_id"])["applicable"] == 2
    CompanyStore(db).save_fact("identity", {"legal_name": "Synthetic Example Company"})
    retry(db, amendment)
    process(db, amendment)
    repaired = select(db, amendment_id=amendment)[0]
    assert repaired["status"] == "complete" and repaired["attempts"] == 2


def test_deadline_reassesses_only_explicitly_tied_certification(db):
    def cert(number, date_text):
        wording = "The bidder must hold ISO 27001 " + date_text + "."
        return Criterion(criterion_id=number, criterion_name="Required certification", category="certification",
                         original_requirement=wording, normalized_requirement=wording, operator="required", text_value="ISO 27001",
                         measurement_period=date_text, mandatory_status="mandatory", verification_status="verified", source_pages=[1],
                         evidence_quotes=[{"page": 1, "quote": wording}])
    tender, extraction, _ = fixture(db, [cert("E-001", "as of the submission deadline"), cert("E-002", "as of 1 December 2026")], docs=False)
    CompanyStore(db).save_fact("certifications", {"name": "ISO 27001", "issue_date": "2025-01-01", "expiry_date": "2026-12-15"})
    prior = start(db,tender,extraction,"before")
    change = candidate(db, "Bid submission deadline has been extended from 9 December 2026 at 15:30 to 22 December 2026 at 15:30.", deadline=True)
    projection = view(db,change)
    assert projection["outcome"] == "ready_to_apply", projection
    assert db.apply_amendment(change, projection["preview_token"])
    process(db, change)
    first, second = get(db,tender)["results"]
    assert first["reference_date"] == "2026-12-22" and first["evidence_readiness"] == "expired"
    assert "evidence_expired" in {row["alert_type"] for row in db.list_alerts()}
    assert second["reference_date"] == "2026-12-01" and second["outcome"] == "met"
    assert get(db,tender,prior)["results"][0]["reference_date"] == "2026-12-09"


def test_api_preview_approval_repeat_and_versions(tmp_path):
    with TestClient(create_app(tmp_path / "api.db", tmp_path / "uploads", allowed_hosts=("testserver",))) as client:
        db = client.app.state.services.database
        tender, extraction, _ = fixture(db, status="partial")
        start(db, tender, extraction, "prior")
        aid = candidate(db, "Annual turnover: Previous: INR 30 lakh; Revised: INR 50 lakh.")
        base = f"/api/amendments/{aid}"
        value = client.get(base + "/impact").json()
        assert client.post(base + "/decision", json={"action":"apply"}).status_code == 409
        assert client.post(base + "/decision", json={"action":"apply","preview_token":value["preview_token"]}).json()["changed"]
        assert not client.post(base + "/decision", json={"action":"apply","preview_token":value["preview_token"]}).json()["changed"]
        assert client.get(base+"/reassessment").json()["status"] == "complete"
        assert len(client.get(f"/api/tenders/{tender}/requirement-versions").json()) == 1
        assert get(db,tender)["partial_coverage"]


def test_pending_reassessment_cannot_apply_effective_requirements(db):
    tender, _, _ = fixture(db, docs=False)
    amendment = candidate(db, "Clause 1: Annual turnover: Previous: INR 30 lakh; Revised: INR 50 lakh.")
    impact = view(db, amendment)
    process(db, amendment)
    assert db.get_amendment(amendment)["application_status"] == "pending"
    assert db.list_amendment_history() == []
    assert select(db, amendment_id=amendment) == []
    with db.connect() as connection:
        assert not version_rows(connection, tender)
    assert db.apply_amendment(amendment, impact["preview_token"])
    assert len(select(db, amendment_id=amendment)) == 1


def test_schema_seven_upgrade_and_explicit_categories(db):
    with db.connect(write=True) as c:
        for table in ("reassessment_alerts", "amendment_reassessments", "amendment_requirement_matches", "requirement_versions"):
            c.execute(f"DROP TABLE {table}")
        c.execute("PRAGMA user_version=7")
    identifier = db.register_tender("KEEP-EXISTING")
    db.initialize()
    assert db.list_tenders()[0]["id"] == identifier
    with db.connect() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 8
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    assert identity("Total employees")[1] == "workforce_requirements"
    assert identity("EMD exemption")[1] in {"required_documents", "other"}
