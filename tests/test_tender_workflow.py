from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
import sqlite3
from threading import Barrier
from unittest.mock import Mock

import ollama
import pymupdf
import pytest

from database import AmendmentDecisionError, HISTORY_TRIGGERS, SCHEMA, TenderDatabase
from evidence_validator import validate_evidence
from llm_extractor import extract_document
from pdf_ingestion import ExtractedPage, ingest_pdf
from schemas import DocumentChange, DocumentClassification, DocumentExtraction
from tender_workflow import deadline_clock


@pytest.fixture
def database(tmp_path):
    store = TenderDatabase(tmp_path / "tenderlens.db")
    store.initialize()
    return store


def stage(store, previous, revised, *, code="IT-42", name="corrigendum.pdf"):
    digest = sha256(name.encode()).hexdigest()
    document = store.save_document(digest, name, store.path.parent / f"{digest}.pdf")
    quote = f"Bid submission deadline has been revised from {previous} to {revised}."
    extraction = DocumentExtraction(
        document_type="corrigendum", tender_id=code,
        changes=[DocumentChange(change_type="deadline", field_name="Bid submission deadline", source_page=1,
                                evidence_quote=quote, previous_value=previous, revised_value=revised)],
    )
    validated = validate_evidence(extraction, (ExtractedPage(1, quote, False),))
    assert len(validated.verified_changes) == 1
    store.save_analysis(document, "qwen2.5:7b", validated)
    return document, validated


def test_historical_cdac_end_to_end_and_repeat_uploads(database, tmp_path):
    previous, revised = "2026-12-09T15:30:00", "2026-12-22T15:30:00"
    code = "2026_DIT_929273_1"
    tender_id = database.register_tender(code, "IT services", "C-DAC", previous)
    before = dict(database.list_tenders()[0])
    fixture = Path(__file__).parent / "fixtures" / "cdac_2026_corrigendum.txt"
    title, identifier, quote = fixture.read_text(encoding="utf-8").splitlines()
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((50, 50), "\n".join((title, identifier, quote)), fontsize=9)
        content = pdf.tobytes()
    client = Mock(spec=ollama.Client)
    classifier = DocumentClassification(document_type="corrigendum", source_page=1, evidence_quote=quote)
    extraction = DocumentExtraction(
        document_type="corrigendum", tender_id=code,
        changes=[DocumentChange(change_type="deadline", field_name="Bid submission deadline", source_page=1,
                                evidence_quote=quote, previous_value=previous, revised_value=revised)],
    )
    client.chat.side_effect = [
        ollama.ChatResponse(message=ollama.Message(role="assistant", content=payload), done_reason="stop")
        for payload in (
            classifier.model_dump_json(),
            extraction.model_dump_json(exclude={"classification", "manual_type"}),
        ) * 2
    ]
    original = ingest_pdf(content, tmp_path / "uploads")
    document_id = database.save_document(original.sha256, "cdac.pdf", original.path)
    analysis, notices = extract_document(original.pages, client)
    database.save_analysis(document_id, "qwen2.5:7b", validate_evidence(analysis, original.pages, notices))
    [candidate] = database.list_pending_amendments()
    assert database.apply_amendment(candidate["id"])

    for filename in ("cdac.pdf", "renamed.pdf"):
        duplicate = ingest_pdf(content, tmp_path / "uploads")
        assert duplicate.duplicate
        assert database.save_document(duplicate.sha256, filename, duplicate.path) == document_id
    analysis, notices = extract_document(duplicate.pages, client)
    database.save_analysis(document_id, "qwen2.5:7b", validate_evidence(analysis, duplicate.pages, notices))
    assert not database.apply_amendment(candidate["id"])
    assert database.list_pending_amendments() == []
    assert len(database.list_analyses(document_id)) == 2
    assert len(database.list_documents()) == 1

    [row] = database.list_watchlist()
    assert (row["submission_deadline"], row["pending_count"], row["applied_count"]) == (revised, 0, 1)
    assert (row["open_task_count"], row["unread_count"]) == (3, 1)
    [history] = database.list_amendment_history(tender_id)
    [alert] = database.list_alerts(tender_id=tender_id)
    tasks = database.list_checklist(tender_id=tender_id)
    assert history["source_page"] == alert["source_page"] == 1
    assert history["evidence_quote"] == alert["evidence_quote"] == quote
    assert alert["alert_type"] == "deadline_extended" and alert["severity"] == "info"
    assert "13 days later" in alert["message"]
    assert len(tasks) == 3 and all(task["due_date"] is None and task["evidence_quote"] == quote for task in tasks)
    after = dict(database.list_tenders()[0])
    changed = {"submission_deadline", "updated_at", "linked_document_count"}
    assert {k: v for k, v in before.items() if k not in changed} == {k: v for k, v in after.items() if k not in changed}


def test_reduction_and_supersession_preserve_completed_tasks(database):
    database.register_tender("IT-42", submission_deadline="2026-12-09")
    stage(database, "2026-12-09", "2026-12-22", name="extension.pdf")
    assert database.apply_amendment(database.list_pending_amendments()[0]["id"])
    first, second, third = database.list_checklist()
    database.update_checklist_task(first["id"], status="completed", due_date=date(2026, 12, 20))
    database.update_checklist_task(second["id"], status="in_progress", due_date=None)
    stage(database, "2026-12-22", "2026-12-18", name="reduction.pdf")
    candidate = database.list_pending_amendments()[0]
    assert database.apply_amendment(candidate["id"])

    reduction, extension = database.list_alerts()
    assert (reduction["alert_type"], reduction["severity"]) == ("deadline_shortened", "high")
    assert "4 days earlier" in reduction["message"]
    assert extension["severity"] == "info"
    tasks = {task["id"]: task for task in database.list_checklist()}
    assert len(tasks) == 6
    assert tasks[first["id"]]["status"] == "completed" and tasks[first["id"]]["superseded_at"] is None
    assert tasks[first["id"]]["due_date"] == "2026-12-20"
    for previous in (second, third):
        assert tasks[previous["id"]]["superseded_at"]
        assert tasks[previous["id"]]["superseded_by_amendment_id"] == candidate["id"]
        with pytest.raises(ValueError, match="superseded"):
            database.update_checklist_task(previous["id"], status="completed", due_date=None)
    with pytest.raises(ValueError, match="older deadline"):
        database.update_checklist_task(first["id"], status="pending", due_date=None)
    [summary] = database.list_watchlist()
    assert (summary["applied_count"], summary["open_task_count"], summary["unread_count"]) == (2, 3, 2)


@pytest.mark.parametrize("case", ["rejected", "conflict", "already_reflected", "unmatched"])
def test_no_followups_for_unapplied_candidates(database, case):
    if case != "unmatched":
        value = {"conflict": "2026-12-10", "already_reflected": "2026-12-22"}.get(case, "2026-12-09")
        database.register_tender("IT-42", submission_deadline=value)
    stage(database, "2026-12-09", "2026-12-22")
    [candidate] = database.list_pending_amendments()
    if case == "rejected":
        assert database.reject_amendment(candidate["id"])
    else:
        with pytest.raises(AmendmentDecisionError):
            database.apply_amendment(candidate["id"])
    assert database.list_alerts() == database.list_checklist() == []


@pytest.mark.parametrize("table", ["alerts", "checklist_tasks"])
def test_followup_failure_rolls_back_entire_application(database, table):
    database.register_tender("IT-42", submission_deadline="2026-12-09")
    stage(database, "2026-12-09", "2026-12-22")
    [candidate] = database.list_pending_amendments()
    with database.connect(write=True) as connection:
        connection.execute(
            f"""CREATE TRIGGER injected_failure BEFORE INSERT ON {table}
                BEGIN SELECT RAISE(ABORT, 'injected follow-up failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected follow-up failure"):
        database.apply_amendment(candidate["id"])
    assert database.list_watchlist()[0]["submission_deadline"] == "2026-12-09"
    assert database.list_pending_amendments()[0]["id"] == candidate["id"]
    assert database.list_amendment_history() == database.list_alerts() == database.list_checklist() == []


def test_concurrent_requests_create_one_alert_and_three_tasks(database):
    database.register_tender("IT-42", submission_deadline="2026-12-09")
    stage(database, "2026-12-09", "2026-12-22")
    [candidate] = database.list_pending_amendments()
    barrier = Barrier(2, timeout=10)

    def apply():
        barrier.wait()
        return TenderDatabase(database.path).apply_amendment(candidate["id"])

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(apply) for _ in range(2)]
        assert sorted(future.result(timeout=15) for future in futures) == [False, True]
    assert len(database.list_amendment_history()) == len(database.list_alerts()) == 1
    assert len(database.list_checklist()) == 3


def test_read_state_and_task_completion_and_reopening_persist(database):
    database.register_tender("IT-42", submission_deadline="2026-12-09")
    stage(database, "2026-12-09", "2026-12-22")
    database.apply_amendment(database.list_pending_amendments()[0]["id"])
    alert = database.list_alerts()[0]
    task = database.list_checklist()[0]
    assert database.mark_alerts_read(alert_id=alert["id"]) == 1
    database.update_checklist_task(task["id"], status="completed", due_date=date(2026, 12, 20))
    reopened = TenderDatabase(database.path)
    reopened.initialize()
    assert reopened.mark_alerts_read() == 0
    assert reopened.list_alerts(unread_only=True) == []
    assert reopened.list_alerts()[0]["read_at"]
    assert reopened.list_checklist()[0]["completed_at"]
    reopened.update_checklist_task(task["id"], status="pending", due_date=None)
    persisted = database.list_checklist()[0]
    assert persisted["status"] == "pending"
    assert persisted["due_date"] is None and persisted["completed_at"] is None


def test_migration_from_version_one_preserves_records_without_backfill(tmp_path):
    database = TenderDatabase(tmp_path / "legacy.db")
    with database.connect(write=True) as connection:
        for statement in SCHEMA.split(";"):
            if statement.strip():
                connection.execute(statement)
        for trigger in HISTORY_TRIGGERS:
            connection.execute(trigger)
        connection.execute("PRAGMA user_version = 1")
    tender_id = database.register_tender("IT-42", submission_deadline="2026-12-09")
    document_id = database.save_document("a" * 64, "legacy.pdf", tmp_path / "legacy.pdf")
    with database.connect(write=True) as connection:
        connection.execute("UPDATE documents SET document_type = 'corrigendum', tender_id = ? WHERE id = ?", (tender_id, document_id))
        run = connection.execute(
            """INSERT INTO analyses (document_id, model_name, classification, extraction_json, verification_status, run_id)
               VALUES (?, 'qwen2.5:7b', 'corrigendum', '{}', 'verified', 'legacy') RETURNING id""", (document_id,),
        ).fetchone()[0]
        candidate = connection.execute(
            """INSERT INTO amendments (tender_id, document_id, analysis_id, change_type, field_name, previous_value,
                   revised_value, source_page, evidence_quote, verification_status, candidate_key)
               VALUES (?, ?, ?, 'deadline', 'Bid submission deadline', '2026-12-09', '2026-12-22',
                       1, 'Legacy evidence', 'verified', 'legacy') RETURNING *""",
            (tender_id, document_id, run),
        ).fetchone()
        connection.execute("UPDATE tenders SET submission_deadline = ? WHERE id = ?", ("2026-12-22", candidate["tender_id"]))
        database._record_decision(connection, candidate, "applied", candidate["previous_value"])
    before = [dict(row) for row in database.list_amendment_history()]
    database.initialize()
    database.initialize()
    assert [dict(row) for row in database.list_amendment_history()] == before
    assert database.list_alerts() == database.list_checklist() == []
    with database.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 8
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_watchlist_empty_missing_deadlines_and_independent_counts(database):
    assert database.list_watchlist() == []
    assert database.navigation_counts() == (0, 0)
    database.register_tender("IT-42", submission_deadline="2026-12-09")
    database.register_tender("UNSCHEDULED")
    stage(database, "2026-12-09", "2026-12-22", name="applied.pdf")
    database.apply_amendment(database.list_pending_amendments()[0]["id"])
    stage(database, "2026-12-22", "2026-12-23", name="pending.pdf")
    stage(database, "2026-12-22", "2026-12-24", name="pending-2.pdf")
    first, second = database.list_watchlist()
    assert (first["pending_count"], first["applied_count"], first["open_task_count"], first["unread_count"]) == (2, 1, 3, 1)
    assert (second["submission_deadline"], second["pending_count"], second["applied_count"],
            second["open_task_count"], second["unread_count"]) == (None, 0, 0, 0, 0)
    now = datetime(2026, 12, 14, tzinfo=timezone.utc)
    assert deadline_clock(None, now) == ("Missing deadline", False)
    assert deadline_clock("2026-12-13T23:00:00Z", now) == ("Expired", False)
    assert deadline_clock("2026-12-22T15:30:00", now) == ("Time zone unspecified", False)
    assert deadline_clock("2026-12-15T00:00Z", now) == ("1 day remaining", True)
