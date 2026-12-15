import json
from pathlib import Path
from threading import Event
from time import sleep
from unittest.mock import Mock

import ollama
import pymupdf
import pytest
from fastapi.testclient import TestClient

from eligibility import Result, extract_eligibility
from eligibility_hybrid import Budget, EligibilityCancelled, batch_rows, interpret
from eligibility_store import list_runs
from llm_extractor import ExtractionMetrics
from pdf_ingestion import ExtractedPage
from schemas import DocumentMetadata, ValidatedExtraction
from tender_api import services
from tender_api.main import create_app


def answer(items=(), skipped=(), reason="stop"):
    return ollama.ChatResponse(message=ollama.Message(
        role="assistant", content=json.dumps({"items": list(items), "skipped": list(skipped)}),
    ), done_reason=reason)


def group(*identifiers):
    return [{"id": key, "page": 1, "text": "The vendor should have an independent service unit."} for key in identifiers]


def test_split_preserves_completed_batches_and_retries_only_failed_clauses():
    client = Mock(spec=ollama.Client)
    client.chat.side_effect = [answer(skipped=["a"]), answer(reason="length"), answer(skipped=["b"]), answer(skipped=["c"])]
    events = []
    result = interpret(client, [group("a"), group("b", "c")], Budget(), ExtractionMetrics(),
                       lambda stage, **data: events.append((stage, data)), lambda: None, [])
    assert result[1:] == ([], 4, 2, 3, 0, 0)
    assert [len(json.loads(call.kwargs["messages"][1]["content"])) for call in client.chat.call_args_list] == [1, 2, 1, 1]
    assert [stage for stage, _ in events] == ["extracting_llm", "extracting_llm", "retrying", "retrying"]


def test_budget_and_failed_recovery_are_bounded():
    client = Mock(spec=ollama.Client)
    client.chat.return_value = answer(reason="length")
    result = interpret(client, [group("a", "b")], Budget(max_retries=2, max_depth=1), ExtractionMetrics(),
                       lambda *a, **k: None, lambda: None, [])
    assert result[1:] == (["a", "b"], 3, 2, 0, 2, 0)
    groups, oversized = batch_rows([*group("a"), {"id": "b", "page": 1, "text": "x" * 1000}], Budget(input_bytes=300))
    assert len(groups) == 1 and oversized == ["b"]


def test_invalid_reference_and_unaccounted_source_are_unresolved():
    client = Mock(spec=ollama.Client)
    record = {"refs": ["outside"], "name": "Service coverage", "kind": "eligibility_criterion",
              "category": "technical", "status": "mandatory"}
    client.chat.side_effect = [answer([record]), answer()]
    result = interpret(client, [group("a"), group("b")], Budget(), ExtractionMetrics(),
                       lambda *a, **k: None, lambda: None, [])
    assert result[0] == [] and result[1] == ["a", "b"]


def test_cancel_during_retry_does_not_call_model_again():
    client = Mock(spec=ollama.Client)
    client.chat.return_value = answer(reason="length")
    def event(stage, **data):
        if stage == "retrying":
            raise EligibilityCancelled()
    with pytest.raises(EligibilityCancelled):
        interpret(client, [group("a", "b")], Budget(), ExtractionMetrics(), event, lambda: None, [])
    assert client.chat.call_count == 1


def test_rules_only_keeps_cutn_annotations_and_marks_unresolved_coverage():
    annex, form = (Path(__file__).parent / "fixtures" / "cutn_qualification.txt").read_text(encoding="utf-8").split("===PAGE===")
    pages = (ExtractedPage(9, annex + "\ne. The bidder must have at least 4 years of experience unless exempted.\n", False),
             ExtractedPage(15, form, False))
    client = Mock(spec=ollama.Client)
    result = extract_eligibility(pages, rules_only=True, client=client)
    assert result.status == "partial"
    assert result.diagnostics["llm_calls"] == 0
    assert result.diagnostics["verified_criteria"] == 5
    assert result.diagnostics["unresolved_clause_ids"]
    assert any(item.provenance == "fallback" and item.verification_status == "manual_review" for item in result.criteria)
    client.chat.assert_not_called()


def test_api_progress_cancel_and_duplicate_concurrent_jobs(tmp_path, monkeypatch):
    app = create_app(tmp_path / "test.db", tmp_path / "uploads", allowed_hosts=("testserver",))
    entered, release = Event(), Event()

    def delayed(*args, **kwargs):
        kwargs["on_progress"]("retrying", current_pages=[1], total_batches=2, retry_count=1)
        entered.set()
        release.wait(5)
        kwargs["check_cancel"]()
        return Result(criteria=[], status="complete", notices=[], diagnostics={})

    monkeypatch.setattr(services, "extract_eligibility", delayed)
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((50, 50), "The bidder must have a local service unit.")
        content = pdf.tobytes()
    with TestClient(app) as client:
        doc = client.post("/api/documents", files={"file": ("tender.pdf", content)}).json()["id"]
        db = app.state.services.database
        analysis = db.save_analysis(doc, "qwen2.5:7b", ValidatedExtraction(
            metadata=DocumentMetadata(document_type="tender"), verified_changes=[], unverified_changes=[], notices=[],
        ))
        tender = db.register_tender("CANCEL-01", analysis_id=analysis)
        endpoint = f"/api/eligibility/documents/{doc}/jobs"
        job = client.post(endpoint).json()
        path = f"/api/eligibility/jobs/{job['id']}"
        try:
            assert entered.wait(3)
            progress = client.get(path).json()
            assert progress["state"] == "retrying" and progress["current_pages"] == [1]
            assert progress["total_batches"] == 2 and progress["retry_count"] == 1
            assert progress["elapsed_seconds"] > 0 and progress["last_progress_at"]
            assert client.post(endpoint).status_code == 409
            assert client.post(path + "/cancel").json()["cancellation_requested"]
        finally:
            release.set()
        for _ in range(100):
            terminal = client.get(path).json()
            if terminal["status"] == "cancelled":
                break
            sleep(.02)
        assert terminal["status"] == terminal["state"] == "cancelled"
        assert terminal["elapsed_seconds"] >= progress["elapsed_seconds"]
        assert list_runs(db, tender) == []
