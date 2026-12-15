from hashlib import sha256
import json
import sqlite3

import pytest

from database import RegistrationError, TenderDatabase
from schemas import DocumentChange, DocumentMetadata, ReviewChange, ValidatedExtraction


@pytest.fixture
def database(tmp_path):
    store = TenderDatabase(tmp_path / "data" / "tenderlens.db")
    store.initialize()
    return store


def upload(database, filename="sample.pdf"):
    digest = sha256(filename.encode()).hexdigest()
    return database.save_document(digest, filename, database.path.parent / f"{digest}.pdf")


def baseline(tender_id="TENDER/42", document_type="tender"):
    return ValidatedExtraction(
        metadata=DocumentMetadata(
            document_type=document_type, tender_id=tender_id, tender_title="AI title",
            issuing_organization="C-DAC", bid_submission_deadline="2025-03-25",
        ),
        verified_changes=[], unverified_changes=[], notices=[],
    )


def corrigendum(tender_id="TENDER/42"):
    analysis = baseline(tender_id, "corrigendum")
    analysis.verified_changes = [
        DocumentChange(
            change_type="deadline", field_name="Bid submission deadline",
            previous_value="2025-03-25", revised_value="2025-03-31", source_page=2,
            evidence_quote="Bid submission deadline has been extended from 25 March 2025 to 31 March 2025.",
        )
    ]
    analysis.unverified_changes = [
        ReviewChange(
            change=DocumentChange(change_type="financial", field_name="Bid security", revised_value="9000"),
            issues=["The change has no supporting quotation."],
        )
    ]
    return analysis


def amendments(database):
    with database.connect() as connection:
        return connection.execute("SELECT * FROM amendments ORDER BY id").fetchall()


def test_initialization_is_idempotent_and_enforces_foreign_keys(database):
    database.initialize()
    assert database.path.is_file()
    with database.connect() as connection:
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        assert {row["name"] for row in tables} == {
            "tenders", "documents", "analyses", "amendments", "amendment_history", "alerts", "checklist_tasks",
            "eligibility_runs", "eligibility_criteria",
            "company_facts", "company_evidence", "company_evidence_links", "company_history",
            "assessment_runs", "assessment_results", "assessment_requests",
            "requirement_runs", "document_requirements", "requirement_decisions",
            "readiness_runs", "readiness_results", "readiness_requests", "requirement_tasks",
            "requirement_versions", "amendment_requirement_matches", "amendment_reassessments", "reassessment_alerts",
        }
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_registers_reviewed_tender_and_links_original(database):
    document_id = upload(database)
    analysis_id = database.save_analysis(document_id, "qwen2.5:7b", baseline())
    tender_id = database.register_tender(
        " TENDER/43 ", "Reviewed title", "Reviewed organization", "2025-03-26", analysis_id=analysis_id,
    )

    tender = database.list_tenders()[0]
    assert tender["id"] == tender_id
    assert tender["tender_id"] == "TENDER/43"
    assert tender["title"] == "Reviewed title"
    assert tender["issuing_organization"] == "Reviewed organization"
    assert tender["submission_deadline"] == "2025-03-26"
    assert tender["registration_source"] == "ai_reviewed"
    assert tender["linked_document_count"] == 1
    assert database.get_document(document_id)["tender_id"] == tender_id


def test_manual_registration_and_duplicate_tender_prevention(database):
    database.register_tender("TENDER/42", "Original title", submission_deadline="2025-03-25")
    with pytest.raises(RegistrationError, match="already registered"):
        database.register_tender(" tender/42 ", "Overwrite", submission_deadline="2099-01-01")
    tender = database.list_tenders()[0]
    assert tender["registration_source"] == "manual"
    assert tender["linked_document_count"] == 0
    assert tender["title"] == "Original title"
    assert tender["submission_deadline"] == "2025-03-25"


@pytest.mark.parametrize("identifier", ["", "  ", "!!!", "A\nB"])
def test_invalid_tender_id_is_rejected(database, identifier):
    with pytest.raises(RegistrationError, match="valid tender ID"):
        database.register_tender(identifier)
    assert not database.list_tenders()


def test_duplicate_document_keeps_first_filename_and_path(database):
    first = upload(database)
    original = database.get_document(first)
    second = database.save_document(original["sha256"], "renamed.pdf", database.path.parent / "other.pdf")
    assert second == first
    assert len(database.list_documents()) == 1
    assert dict(database.get_document(first)) == dict(original)


def test_corrigendum_matches_existing_tender_and_leaves_deadline_untouched(database):
    tender_id = database.register_tender("TENDER/42", submission_deadline="2025-03-25")
    before = dict(database.list_tenders()[0])
    document_id = upload(database)
    analysis_id = database.save_analysis(document_id, "qwen2.5:7b", corrigendum(" tender/42 "))

    assert database.get_document(document_id)["linked_tender_id"] == "TENDER/42"
    candidates = amendments(database)
    assert len(candidates) == 2
    assert {row["tender_id"] for row in candidates} == {tender_id}
    assert {row["analysis_id"] for row in candidates} == {analysis_id}
    assert {row["verification_status"] for row in candidates} == {"verified", "manual_review"}
    assert {row["application_status"] for row in candidates} == {"pending"}
    assert candidates[0]["source_page"] == 2
    assert "31 March 2025" in candidates[0]["evidence_quote"]
    assert dict(database.list_tenders()[0]) == before | {"linked_document_count": 1}


def test_unmatched_corrigendum_persists_then_links_on_confirmation(database):
    document_id = upload(database)
    analysis_id = database.save_analysis(document_id, "qwen2.5:7b", corrigendum())
    target_id = database.register_tender("TENDER/42", submission_deadline="2025-03-25")
    other_id = database.register_tender("OTHER", submission_deadline="2025-05-25")
    assert database.get_document(document_id)["tender_id"] is None
    assert all(row["tender_id"] is None for row in amendments(database))

    database.link_corrigendum(document_id, target_id)
    database.link_corrigendum(document_id, target_id)
    with pytest.raises(RegistrationError, match="already linked"):
        database.link_corrigendum(document_id, other_id)
    assert all(row["tender_id"] == target_id and row["analysis_id"] == analysis_id for row in amendments(database))
    deadlines = {row["tender_id"]: row["submission_deadline"] for row in database.list_tenders()}
    assert deadlines == {"TENDER/42": "2025-03-25", "OTHER": "2025-05-25"}


def test_reanalysis_preserves_history_and_deduplicates_candidates(database):
    document_id = upload(database)
    first = database.save_analysis(document_id, "qwen2.5:7b", corrigendum(), run_id="first")
    duplicate = database.save_analysis(document_id, "qwen2.5:7b", corrigendum(), run_id="first")
    second = database.save_analysis(document_id, "qwen2.5:7b", corrigendum())
    with pytest.raises(RegistrationError, match="different data"):
        database.save_analysis(document_id, "qwen2.5:7b", baseline(), run_id="first")

    history = database.list_analyses(document_id)
    assert first == duplicate and second != first
    assert [row["id"] for row in history] == [second, first]
    assert history[0]["extraction_json"] == history[1]["extraction_json"]
    assert len(amendments(database)) == 2


@pytest.mark.parametrize("document_type", ["unrelated", "unknown"])
def test_non_procurement_cannot_register_link_or_create_candidates(database, document_type):
    document_id = upload(database)
    malformed = corrigendum()
    malformed.metadata.document_type = document_type
    analysis_id = database.save_analysis(document_id, "qwen2.5:7b", malformed)
    with pytest.raises(RegistrationError, match="tender analysis"):
        database.register_tender("TENDER/42", analysis_id=analysis_id)
    assert not database.list_tenders()
    assert not amendments(database)
    saved = json.loads(database.list_analyses(document_id)[0]["extraction_json"])
    assert saved["metadata"]["tender_id"] is None
    assert saved["verified_changes"] == saved["unverified_changes"] == []
    target = database.register_tender("OTHER")
    with pytest.raises(RegistrationError, match="Only a classified corrigendum"):
        database.link_corrigendum(document_id, target)


def test_foreign_keys_reject_missing_parent_and_cross_document_analysis(database):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        database.save_analysis(999, "qwen2.5:7b", baseline())
    document = upload(database)
    other = upload(database, "other.pdf")
    analysis_id = database.save_analysis(document, "qwen2.5:7b", corrigendum())
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        with database.connect(write=True) as connection:
            connection.execute(
                """INSERT INTO amendments (document_id, analysis_id, verification_status, candidate_key)
                   VALUES (?, ?, ?, ?)""",
                (other, analysis_id, "manual_review", "invalid"),
            )


def test_persistence_survives_reconnection(database):
    tender_id = database.register_tender("TENDER/42")
    document_id = upload(database)
    analysis_id = database.save_analysis(document_id, "qwen2.5:7b", corrigendum())
    reopened = TenderDatabase(database.path)
    reopened.initialize()
    assert reopened.list_tenders()[0]["id"] == tender_id
    assert reopened.get_document(document_id)["tender_id"] == tender_id
    assert reopened.list_analyses(document_id)[0]["id"] == analysis_id
    assert len(amendments(reopened)) == 2


def test_failed_candidate_insert_rolls_back_analysis_link_and_other_candidates(database):
    database.register_tender("TENDER/42")
    document_id = upload(database)
    with database.connect(write=True) as connection:
        connection.execute(
            """CREATE TRIGGER reject_financial BEFORE INSERT ON amendments
               WHEN NEW.change_type = 'financial'
               BEGIN SELECT RAISE(ABORT, 'injected write failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected write failure"):
        database.save_analysis(document_id, "qwen2.5:7b", corrigendum())

    assert not database.list_analyses(document_id)
    assert not amendments(database)
    document = database.get_document(document_id)
    assert document["tender_id"] is None
    assert document["document_type"] == "unknown"


def test_stale_tender_analysis_cannot_register_document(database):
    document_id = upload(database)
    analysis_id = database.save_analysis(document_id, "qwen2.5:7b", baseline())
    database.save_analysis(document_id, "qwen2.5:7b", baseline(document_type="unknown"))
    with pytest.raises(RegistrationError, match="latest tender analysis"):
        database.register_tender("TENDER/42", analysis_id=analysis_id)
    assert not database.list_tenders()
