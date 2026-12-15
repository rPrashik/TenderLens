import json
from pathlib import Path
from unittest.mock import Mock

import ollama
import pymupdf
import pytest

from amendment_comparison import normalize_deadline
from database import AmendmentDecisionError, TenderDatabase, compare_candidate
from evidence_validator import validate_evidence
from field_normalization import canonical_field
from llm_extractor import extract_document
from pdf_ingestion import ExtractedPage, extract_pages, ingest_pdf
from schemas import DocumentChange, DocumentExtraction, ReviewChange, ValidatedExtraction


CODE = "2026_DIT_929273_1"


def _draw_table(page, lines, top):
    bounds = [40, 240, 390, 550]
    for index, line in enumerate(lines):
        y = top + index * 22
        for column, value in enumerate(line.split("|")):
            page.draw_rect(pymupdf.Rect(bounds[column], y, bounds[column + 1], y + 22))
            page.insert_text((bounds[column] + 4, y + 15), value, fontsize=9)


@pytest.fixture
def real_structure_pdf():
    fixture = Path(__file__).parent / "fixtures" / "cdac_real_structure.txt"
    cover, history, continuation = fixture.read_text(encoding="utf-8").split("=== PAGE ===")
    lines = cover.splitlines()
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 45), "\n".join(lines[:6]), fontsize=9)
        _draw_table(page, lines[6:9], 155)
        page.insert_text((40, 244), lines[9], fontsize=9)
        for body in (history, continuation):
            pdf.new_page().insert_text((40, 45), body.strip(), fontsize=9)
        return pdf.tobytes()


def _fake_ollama(*changes):
    responses = (
        {"document_type": "corrigendum", "source_page": 1, "evidence_quote": "Date change corrigendum"},
        {"document_type": "corrigendum", "issuing_organization": "Centre for Development of Advanced Computing (C-DAC)",
         "changes": list(changes)},
    )
    client = Mock(spec=ollama.Client)
    client.chat.side_effect = [
        ollama.ChatResponse(
            message=ollama.Message(role="assistant", content=json.dumps(response)), done_reason="stop",
            prompt_eval_count=20, eval_count=10, load_duration=1000000, eval_duration=2000000,
        )
        for response in responses
    ]
    return client


def test_real_structure_reconstructs_changes_and_keeps_portal_snapshots(real_structure_pdf):
    pages = extract_pages(real_structure_pdf)
    model_claim = {
        "field_name": "Bid submission end date/time", "change_type": None,
        "previous_value": "09-12-2026 / 3.30 PM", "revised_value": "22-12-2026 / 3.30 PM", "source_page": 1,
        "evidence_quote": r"Existing date \n09-12-2026 / 3.30 PM \nRevised date \n22-12-2026 / 3.30 PM",
    }
    client = _fake_ollama(model_claim)
    extracted, notices = extract_document(pages, client)
    result = validate_evidence(extracted, pages, notices)
    assert result.metadata.tender_id == CODE
    assert result.metadata.tender_title.startswith("RFE for Empanelment")
    assert result.metadata.issuing_organization.endswith("(C-DAC)")
    assert result.metadata.document_date == "2026-12-08"
    assert "Published Date on page 2" in result.notices[-1]
    assert result.diagnostics["llm_calls"] == 2
    assert result.diagnostics["input_tokens"] == 40
    assert result.diagnostics["generation_seconds"] == pytest.approx(0.004)
    assert "Critical Dates" not in client.chat.call_args.kwargs["messages"][1]["content"]
    assert "Critical Dates" in pages[1].text
    assert not result.unverified_changes
    assert [change.canonical_field for change in result.verified_changes] == ["submission_deadline", "bid_opening_datetime"]
    submission = result.verified_changes[0]
    assert (submission.previous_value, submission.revised_value, submission.source_page) == (
        "2026-12-09T15:30:00", "2026-12-22T15:30:00", 1,
    )
    assert submission.change_type == "deadline"
    assert submission.field_name == model_claim["field_name"]
    assert submission.source_references[0].headers == ("Description", "Existing date", "Revised date")
    assert submission.source_references[0].bbox
    assert len(result.historical_references) == 12
    assert sum(row.scope == "duplicate" for row in result.historical_references) == 2
    assert {row.source_page for row in result.historical_references} == {2, 3}


@pytest.mark.parametrize(("label", "expected"), [
    ("BID Submission end DATE / TIME:", "submission_deadline"),
    ("Bid submission end date", "submission_deadline"),
    ("Bid submission deadline", "submission_deadline"),
    ("Last date for submission of bids", "submission_deadline"),
    ("Closing date for bid submission", "submission_deadline"),
    ("BID Opening Date / Time", "bid_opening_datetime"),
    ("Bid opening and submission date", None),
    ("Bid security submission date", None),
])
def test_field_aliases_are_conservative(label, expected):
    assert canonical_field(label) == expected


def test_date_format_normalization_preserves_ambiguity_without_context():
    assert normalize_deadline("09-12-2026 / 3.30 PM") is None
    assert normalize_deadline("09-12-2026 / 3.30 PM", day_first=True).isoformat() == "2026-12-09T15:30:00"
    assert normalize_deadline("22-12-2026 / 3.30 PM").isoformat() == "2026-12-22T15:30:00"
    assert normalize_deadline("09-Dec-2026 03:30 PM").isoformat() == "2026-12-09T15:30:00"
    assert normalize_deadline("22-Dec-2026 03:30 PM").isoformat() == "2026-12-22T15:30:00"


def test_two_dates_anywhere_on_page_do_not_verify():
    text = "Bid submission end date\n09-Dec-2026 03:30 PM\nBid opening date\n22-Dec-2026 03:30 PM"
    result = validate_evidence(DocumentExtraction(
        document_type="corrigendum", changes=[DocumentChange(
            field_name="Bid submission end date", source_page=1, evidence_quote=text,
            previous_value="09-Dec-2026 03:30 PM", revised_value="22-Dec-2026 03:30 PM",
        )],
    ), (ExtractedPage(1, text, False),))
    assert not result.verified_changes
    assert "does not independently establish" in result.unverified_changes[0].issues[0]


def test_distinct_operative_changes_can_be_on_later_pages_and_merge_equivalent_evidence():
    quote = "Bid submission deadline has been revised from 2026-12-22 to 2026-12-15."
    duplicate = "Closing date for bid submission has been revised from 22 December 2026 to 15 December 2026."
    next_quote = "Bid submission deadline has been revised from 2026-12-15 to 2026-12-19."
    pages = (ExtractedPage(1, "Cover sheet", False), ExtractedPage(2, quote, False),
             ExtractedPage(3, duplicate, False), ExtractedPage(4, next_quote, False))
    changes = [
        DocumentChange(field_name=label, previous_value=previous, revised_value=revised, source_page=number, evidence_quote=text)
        for label, previous, revised, number, text in (
            ("Bid submission deadline", "2026-12-22", "2026-12-15", 2, quote),
            ("Closing date for bid submission", "2026-12-22", "2026-12-15", 3, duplicate),
            ("Bid submission deadline", "2026-12-15", "2026-12-19", 4, next_quote),
        )
    ]
    result = validate_evidence(DocumentExtraction(document_type="corrigendum", changes=changes), pages)
    assert [change.revised_value for change in result.verified_changes] == ["2026-12-15", "2026-12-19"]
    assert [ref.page for ref in result.verified_changes[0].source_references] == [2, 3]


def test_accept_corrected_analysis_supersedes_pending_only_and_keeps_decisions(real_structure_pdf, tmp_path):
    store = TenderDatabase(tmp_path / "test.db")
    store.initialize()
    store.register_tender(CODE, submission_deadline="2026-12-09T15:30:00")
    upload = ingest_pdf(real_structure_pdf, tmp_path / "uploads")
    document = store.save_document(upload.sha256, "corr.pdf", upload.path)
    approved = DocumentChange(field_name="Bid submission end date", source_page=3, previous_value="2026-10-29",
                              revised_value="2026-12-22", evidence_quote="Legacy snapshot mistaken for an amendment.")
    obsolete = approved.model_copy(update={"previous_value": "2026-11-13"})
    corrected = validate_evidence(DocumentExtraction(document_type="corrigendum", tender_id=CODE), upload.pages)
    old = ValidatedExtraction(
        metadata=corrected.metadata, verified_changes=[], notices=[],
        unverified_changes=[ReviewChange(change=change, issues=["Manual review required"]) for change in (approved, obsolete)],
    )
    old_run = store.save_analysis(document, "qwen2.5:7b", old)
    pending = store.list_pending_amendments()
    rejected_id, obsolete_id = pending[0]["id"], pending[1]["id"]
    store.reject_amendment(rejected_id, "Historic reference")
    before = [dict(row) for row in store.list_amendment_history()]
    run = store.save_analysis(document, "qwen2.5:7b", corrected, review_required=True)
    assert store.get_document(document)["latest_analysis_id"] == old_run
    assert len(store.list_pending_amendments()) == 1
    assert store.accept_reprocessing(document, run)
    assert not store.accept_reprocessing(document, run)
    assert store.get_document(document)["latest_analysis_id"] == run
    assert [dict(row) for row in store.list_amendment_history()] == before
    pending = store.list_pending_amendments()
    assert {row["canonical_field"]: compare_candidate(row).outcome for row in pending} == {
        "submission_deadline": "ready_to_apply", "bid_opening_datetime": "unsupported_field",
    }
    with pytest.raises(AmendmentDecisionError):
        store.apply_amendment(obsolete_id)
    next_run = store.save_analysis(document, "qwen2.5:7b", corrected, review_required=True)
    assert store.accept_reprocessing(document, next_run)
    assert len(store.list_pending_amendments()) == 2
    assert len(store.list_analyses(document)) == 3
    assert store.list_alerts() == store.list_checklist() == []
    submission = next(row for row in store.list_pending_amendments() if row["canonical_field"] == "submission_deadline")
    assert store.apply_amendment(submission["id"])
    after_application = [dict(row) for row in store.list_amendment_history()]
    last_run = store.save_analysis(document, "qwen2.5:7b", corrected, review_required=True)
    assert store.accept_reprocessing(document, last_run)
    assert [dict(row) for row in store.list_amendment_history()] == after_application
    assert len(store.list_alerts()) == 1 and len(store.list_checklist()) == 3
    assert [row["canonical_field"] for row in store.list_pending_amendments()] == ["bid_opening_datetime"]
