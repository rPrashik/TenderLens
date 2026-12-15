from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import sqlite3
from threading import Barrier

import pytest

from amendment_comparison import normalize_deadline
from database import AmendmentDecisionError, SCHEMA, TenderDatabase, compare_candidate
from evidence_validator import validate_evidence
from pdf_ingestion import ExtractedPage
from schemas import DocumentChange, DocumentExtraction, DocumentMetadata, ReviewChange, ValidatedExtraction


@pytest.fixture
def store(tmp_path):
    database = TenderDatabase(tmp_path / "tenderlens.db")
    database.initialize()
    return database


def stage(
    store, *, current="2026-12-09", previous="2026-12-09", revised="2026-12-22",
    field="Bid submission deadline", change_type="deadline", linked=True, verified=True, legacy=False,
):
    if linked:
        store.register_tender("TENDER-42", "Managed services", "Procurement Office", current)
    digest = sha256(b"corrigendum").hexdigest()
    document_id = store.save_document(digest, "corrigendum.pdf", store.path.parent / f"{digest}.pdf")
    change = DocumentChange(
        change_type=change_type, field_name=field, previous_value=previous, revised_value=revised,
        source_page=1, evidence_quote=f"{field} has been revised from {previous} to {revised}.",
    )
    analysis = ValidatedExtraction(
        metadata=DocumentMetadata(document_type="corrigendum", tender_id="TENDER-42"),
        verified_changes=[change] if verified else [],
        unverified_changes=[] if verified else [ReviewChange(change=change, issues=["Review the quotation."])],
        notices=[],
    )
    if legacy:
        with store.connect(write=True) as connection:
            connection.execute("UPDATE documents SET document_type = 'corrigendum', tender_id = 1 WHERE id = ?", (document_id,))
            analysis_id = connection.execute(
                """INSERT INTO analyses (document_id, model_name, classification, extraction_json, verification_status, run_id)
                   VALUES (?, 'qwen2.5:7b', 'corrigendum', ?, 'verified', 'legacy') RETURNING id""",
                (document_id, analysis.model_dump_json()),
            ).fetchone()[0]
            connection.execute(
                """INSERT INTO amendments (tender_id, document_id, analysis_id, change_type, field_name, previous_value,
                       revised_value, source_page, evidence_quote, verification_status, candidate_key)
                   VALUES (1, ?, ?, 'deadline', ?, ?, ?, 1, ?, 'verified', 'legacy')""",
                (document_id, analysis_id, field, previous, revised, change.evidence_quote),
            )
            return connection.execute("SELECT * FROM amendments WHERE document_id = ?", (document_id,)).fetchone()
    store.save_analysis(document_id, "qwen2.5:7b", analysis)
    return store.list_pending_amendments()[0]


@pytest.mark.parametrize(
    ("current", "previous", "revised"),
    [
        ("9 December 2026", "2026-12-09", "2026-12-22"),
        ("2026-12-22", "22 December 2026", "2026-12-09"),
        ("2026-12-09T15:30:00", "9 December 2026 at 3:30 PM", "2026-12-22T15:30:00"),
        ("2026-12-09 10:00 UTC", "2026-12-09 15:30+05:30", "2026-12-22T15:30:00+05:30"),
    ],
    ids=["extension", "reduction", "local-clock-equivalence", "offset-equivalence"],
)
def test_applies_equivalent_deadlines_and_preserves_raw_audit_values(store, current, previous, revised):
    candidate = stage(store, current=current, previous=previous, revised=revised)
    assert compare_candidate(candidate).outcome == "ready_to_apply"
    assert store.apply_amendment(candidate["id"]) is True
    assert store.apply_amendment(candidate["id"]) is False
    assert store.list_tenders()[0]["submission_deadline"] == revised
    assert not store.list_pending_amendments()
    [entry] = store.list_amendment_history(candidate["tender_id"])
    assert entry["action"] == "applied"
    assert entry["previous_value"] == current
    assert entry["revised_value"] == revised
    assert entry["evidence_quote"] == candidate["evidence_quote"]
    assert entry["source_page"] == candidate["source_page"]
    assert entry["document_id"] == candidate["document_id"]


@pytest.mark.parametrize(
    ("options", "outcome"),
    [
        ({"current": None}, "missing_current_value"),
        ({"previous": None}, "insufficient_evidence"),
        ({"previous": "09/12/2026"}, "insufficient_evidence"),
        ({"revised": "2026-02-30"}, "insufficient_evidence"),
        ({"current": "2026-12-09T00:00:00"}, "insufficient_evidence"),
        ({
            "current": "2026-12-09T15:30Z", "previous": "2026-12-09T15:30",
            "revised": "2026-12-22T15:30Z",
        }, "insufficient_evidence"),
        ({"current": "2026-12-12"}, "conflict"),
        ({"current": "22 December 2026"}, "already_reflected"),
        ({"verified": False}, "insufficient_evidence"),
        ({"field": "Bid opening date"}, "unsupported_field"),
        ({"field": "Bid security", "change_type": "financial"}, "unsupported_field"),
        ({"linked": False}, "unmatched_tender"),
    ],
)
def test_blocked_candidates_do_not_change_database(store, options, outcome):
    candidate = stage(store, **options)
    before = [dict(tender) for tender in store.list_tenders()]
    assert compare_candidate(candidate).outcome == outcome
    with pytest.raises(AmendmentDecisionError):
        store.apply_amendment(candidate["id"])
    assert [dict(tender) for tender in store.list_tenders()] == before
    assert not store.list_amendment_history()
    assert store.list_pending_amendments()[0]["id"] == candidate["id"]


@pytest.mark.parametrize("value", ["2026-12-09T15:30 IST", "2026-12-09T15:30-00:00", "09/12/2026"])
def test_normalizer_does_not_guess_ambiguous_values(value):
    assert normalize_deadline(value) is None


def test_document_must_still_be_a_corrigendum_with_verified_evidence(store):
    candidate = stage(store)
    store.save_analysis(
        candidate["document_id"], "qwen2.5:7b",
        ValidatedExtraction(metadata=DocumentMetadata(document_type="unknown"),
                            verified_changes=[], unverified_changes=[], notices=[]),
    )
    assert compare_candidate(store.list_pending_amendments()[0]).outcome == "insufficient_evidence"
    with pytest.raises(AmendmentDecisionError, match="corrigendum"):
        store.apply_amendment(candidate["id"])


def test_rejection_is_audited_and_cannot_modify_tender(store):
    candidate = stage(store)
    before = dict(store.list_tenders()[0])
    assert store.reject_amendment(candidate["id"], "  Confirm with issuer.  ") is True
    assert store.reject_amendment(candidate["id"], "Replacement reason") is False
    with pytest.raises(AmendmentDecisionError, match="pending"):
        store.apply_amendment(candidate["id"])
    assert not store.list_pending_amendments()
    assert dict(store.list_tenders()[0]) == before
    [entry] = store.list_amendment_history()
    assert entry["action"] == "rejected"
    assert entry["rejection_reason"] == "Confirm with issuer."
    assert entry["previous_value"] == candidate["previous_value"]
    assert entry["revised_value"] == candidate["revised_value"]


def test_new_verified_evidence_upgrades_existing_pending_candidate(store):
    candidate = stage(store, verified=False)
    quote = "Bid submission deadline has been extended from 9 December 2026 to 22 December 2026."
    change = DocumentChange(
        change_type="deadline", field_name=candidate["field_name"], previous_value="9 December 2026",
        revised_value="22 December 2026", source_page=1, evidence_quote=quote,
    )
    extraction = DocumentExtraction(document_type="corrigendum", tender_id="TENDER-42", changes=[change])
    analysis = validate_evidence(extraction, (ExtractedPage(1, quote, False),))
    analysis_id = store.save_analysis(candidate["document_id"], "qwen2.5:7b", analysis)

    [updated] = store.list_pending_amendments()
    assert updated["id"] == candidate["id"]
    assert updated["analysis_id"] == analysis_id
    assert updated["evidence_quote"] == quote
    assert compare_candidate(updated).outcome == "ready_to_apply"
    assert len(store.list_analyses(candidate["document_id"])) == 2


def test_unmatched_pending_candidate_can_be_rejected_without_reason(store):
    candidate = stage(store, linked=False)
    assert store.reject_amendment(candidate["id"])
    [entry] = store.list_amendment_history()
    assert entry["tender_id"] is None
    assert entry["rejection_reason"] is None


def test_concurrent_application_of_same_candidate_is_idempotent(store):
    candidate = stage(store)
    barrier = Barrier(2, timeout=10)

    def apply():
        barrier.wait()
        return TenderDatabase(store.path).apply_amendment(candidate["id"])

    with ThreadPoolExecutor(max_workers=2) as executor:
        attempts = [executor.submit(apply) for _ in range(2)]
        assert sorted(attempt.result(timeout=15) for attempt in attempts) == [False, True]
    assert len(store.list_amendment_history()) == 1


def test_apply_rechecks_current_value_after_another_amendment(store):
    first = stage(store)
    another_document = store.save_document("b" * 64, "other.pdf", store.path.parent / "other.pdf")
    store.save_analysis(
        another_document, "qwen2.5:7b",
        ValidatedExtraction(
            metadata=DocumentMetadata(document_type="corrigendum", tender_id="TENDER-42"),
            verified_changes=[DocumentChange(
                change_type="deadline", field_name=first["field_name"], previous_value=first["previous_value"],
                revised_value="2027-01-05", evidence_quote="Bid submission deadline revised from 9 December 2026 to 5 January 2027.",
                source_page=1,
            )],
            unverified_changes=[], notices=[],
        ),
    )
    second, _ = store.list_pending_amendments()
    assert compare_candidate(second).outcome == "ready_to_apply"
    assert store.apply_amendment(first["id"])
    with pytest.raises(AmendmentDecisionError, match="differs"):
        store.apply_amendment(second["id"])
    assert store.list_tenders()[0]["submission_deadline"] == first["revised_value"]
    assert len(store.list_amendment_history()) == 1


def test_history_insert_failure_rolls_back_status_and_deadline(store):
    candidate = stage(store)
    before = dict(store.list_tenders()[0])
    with store.connect(write=True) as connection:
        connection.execute(
            """CREATE TRIGGER fail_history BEFORE INSERT ON amendment_history
               BEGIN SELECT RAISE(ABORT, 'injected history failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected history failure"):
        store.apply_amendment(candidate["id"])
    assert dict(store.list_tenders()[0]) == before
    assert not store.list_amendment_history()
    assert store.list_pending_amendments()[0]["application_status"] == "pending"


def test_audit_is_immutable_and_cannot_be_replaced(store):
    candidate = stage(store)
    store.apply_amendment(candidate["id"])
    [entry] = store.list_amendment_history()
    for statement in (
        "UPDATE amendment_history SET evidence_quote = 'modified' WHERE id = ?",
        "DELETE FROM amendment_history WHERE id = ?",
        """INSERT OR REPLACE INTO amendment_history (id, amendment_id, document_id, action)
           VALUES (?, 999, 999, 'rejected')""",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            with store.connect(write=True) as connection:
                connection.execute(statement, (entry["id"],))
    assert dict(store.list_amendment_history()[0]) == dict(entry)


def test_migration_preserves_phase_1c_data_and_widens_status_constraint(tmp_path):
    database = TenderDatabase(tmp_path / "legacy.db")
    with database.connect(write=True) as connection:
        for statement in SCHEMA.split(";"):
            if not statement.strip() or "amendment_history" in statement:
                continue
            legacy_statement = statement.replace(
                "application_status IN ('pending', 'applied', 'rejected')", "application_status = 'pending'"
            ).replace("    UNIQUE (id, document_id),\n    FOREIGN KEY (analysis_id", "    FOREIGN KEY (analysis_id")
            connection.execute(legacy_statement)
    candidate = stage(database, legacy=True)
    tables = ("tenders", "documents", "analyses", "amendments")
    with database.connect() as connection:
        before = {table: [dict(row) for row in connection.execute(f"SELECT * FROM {table}")] for table in tables}

    database.initialize()
    database.initialize()
    with database.connect() as connection:
        after = {table: [dict(row) for row in connection.execute(f"SELECT * FROM {table}")] for table in tables}
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 8
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert {table: [{key: item[key] for key in expected} for item, expected in zip(after[table], before[table], strict=True)]
            for table in tables} == before
    assert database.apply_amendment(candidate["id"])


def test_historical_cdac_amendment_applies_once_and_preserves_unrelated_fields(store):
    tender_id = store.register_tender(
        "2026_DIT_929273_1", "IT services", "C-DAC", "2026-12-09T15:30:00",
    )
    document_id = store.save_document("c" * 64, "cdac-corrigendum.pdf", store.path.parent / "cdac.pdf")
    quote = "Bid submission deadline has been extended from 9 December 2026 at 15:30 to 22 December 2026 at 15:30."
    change = DocumentChange(
        change_type="deadline", field_name="Bid submission deadline", previous_value="2026-12-09T15:30:00",
        revised_value="2026-12-22T15:30:00", source_page=1, evidence_quote=quote,
    )
    extraction = DocumentExtraction(
        document_type="corrigendum", tender_id="2026_DIT_929273_1", changes=[change],
    )
    analysis = validate_evidence(extraction, (ExtractedPage(1, quote, False),))
    [verified] = analysis.verified_changes
    assert verified.model_dump(include=set(change.model_fields_set)) == change.model_dump(exclude_unset=True)
    assert verified.canonical_field == "submission_deadline"
    store.save_analysis(document_id, "qwen2.5:7b", analysis)
    before = dict(store.list_tenders()[0])
    [candidate] = store.list_pending_amendments()
    assert store.apply_amendment(candidate["id"])
    assert not store.apply_amendment(candidate["id"])

    # Deliberate reanalysis of the same upload, with equivalent formatting, stages no duplicate.
    change.previous_value = "9 December 2026 at 3:30 PM"
    change.revised_value = "22 December 2026 at 3:30 PM"
    equivalent = validate_evidence(extraction, (ExtractedPage(1, quote, False),))
    store.save_analysis(document_id, "qwen2.5:7b", equivalent)
    assert not store.list_pending_amendments()
    [entry] = store.list_amendment_history(tender_id)
    assert (entry["source_page"], entry["evidence_quote"]) == (1, quote)
    after = dict(store.list_tenders()[0])
    assert after["submission_deadline"] == "2026-12-22T15:30:00"
    assert after["updated_at"] != before["updated_at"]
    assert {key: value for key, value in after.items() if key not in {"submission_deadline", "updated_at"}} == {
        key: value for key, value in before.items() if key not in {"submission_deadline", "updated_at"}
    }
