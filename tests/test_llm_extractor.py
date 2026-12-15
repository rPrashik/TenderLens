import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import ollama
import pytest

from evidence_validator import validate_evidence
from llm_extractor import ExtractionError, extract_document
from pdf_ingestion import ExtractedPage
from schemas import DetailedExtraction, DocumentChange, DocumentClassification, DocumentExtraction


@pytest.fixture
def cdac_page():
    fixture = Path(__file__).parent / "fixtures" / "cdac_corrigendum.txt"
    return ExtractedPage(2, fixture.read_text(encoding="utf-8"), False)


@pytest.fixture
def deadline_change():
    return {
        "change_type": "deadline",
        "field_name": "Bid submission deadline",
        "previous_value": "25 March 2025",
        "revised_value": "31 March 2025",
        "source_page": 2,
        "evidence_quote": "Bid submission deadline has been extended from 25 March 2025 to 31 March 2025.",
        "suggested_action": "Update the bid calendar.",
    }


def mock_client(payload):
    client = Mock(spec=ollama.Client)
    client.chat.return_value = ollama.ChatResponse(
        message=ollama.Message(role="assistant", content=payload), done_reason="stop"
    )
    return client


def classified_client(page, *payloads, document_type="corrigendum"):
    client = mock_client("{}")
    classification = json.dumps({
        "document_type": document_type,
        "source_page": page.number,
        "evidence_quote": page.text.splitlines()[0],
    })
    client.chat.side_effect = [
        mock_client(payload).chat.return_value for payload in (classification, *payloads)
    ]
    return client


def test_extracts_and_verifies_cdac_deadline(cdac_page, deadline_change):
    client = classified_client(cdac_page, json.dumps({
        "document_type": "corrigendum",
        "tender_id": "CDAC/IT/2025/042",
        "tender_title": "Application Maintenance and Support Services",
        "issuing_organization": "Centre for Development of Advanced Computing (C-DAC)",
        "document_date": "20 March 2025",
        "bid_submission_deadline": "31 March 2025",
        "changes": [deadline_change],
    }))

    extraction, notices = extract_document((cdac_page,), client)
    validated = validate_evidence(extraction, (cdac_page,), notices)

    request = client.chat.call_args.kwargs
    assert request["model"] == "qwen2.5:7b"
    assert request["format"] == DetailedExtraction.model_json_schema()
    assert request["options"]["temperature"] == 0
    assert "untrusted" in request["messages"][0]["content"]
    assert json.loads(request["messages"][1]["content"]) == [{"page": 2, "text": cdac_page.text}]
    assert validated.metadata.document_type == "corrigendum"
    assert validated.metadata.document_date == "2025-03-20"
    assert validated.metadata.bid_submission_deadline == "2025-03-31"
    assert validated.unverified_changes == []
    verified = validated.verified_changes[0]
    assert verified.previous_value == "2025-03-25"
    assert verified.revised_value == "2025-03-31"
    assert verified.evidence_quote in cdac_page.text
    assert "\n" in verified.evidence_quote


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ("", "empty response"),
        ("not JSON", "invalid structured output"),
        ('{"document_type":"memo"}', "invalid structured output"),
        ('{"changes":[{"source_page":"2"}]}', "invalid structured output"),
        ('{"changes":[{"change_type":"pricing"}]}', "invalid structured output"),
    ],
)
def test_handles_malformed_responses(cdac_page, payload, message):
    with pytest.raises(ExtractionError, match=message):
        extract_document((cdac_page,), classified_client(cdac_page, payload))


def test_missing_fields_remain_null_and_require_review(cdac_page):
    cdac_page = ExtractedPage(
        cdac_page.number,
        "\n".join(line for line in cdac_page.text.splitlines() if not line.startswith(("Tender ID:", "Tender title:"))),
        cdac_page.needs_ocr,
    )
    client = classified_client(cdac_page, '{"document_type":"corrigendum","changes":[{"source_page":2}]}')
    extraction, notices = extract_document((cdac_page,), client)
    validated = validate_evidence(extraction, (cdac_page,), notices)

    assert validated.metadata.tender_id is None
    assert validated.metadata.bid_submission_deadline is None
    assert validated.verified_changes == []
    assert validated.unverified_changes[0].change.previous_value is None
    assert "no supporting quotation" in validated.unverified_changes[0].issues[0]


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({"source_page": 1}, "does not exist"),
        ({"evidence_quote": "Invented quotation"}, "not found"),
        ({"previous_value": "31 March 2025", "revised_value": "25 March 2025"}, "does not match its role"),
        ({"revised_value": "1 April 2025"}, "does not match its role"),
        ({"field_name": "Bid opening date"}, "does not match the bid submission deadline"),
        ({"evidence_quote": "All other terms and conditions remain unchanged."}, "does not independently establish"),
    ],
)
def test_unsupported_changes_are_separated(cdac_page, deadline_change, updates, message):
    change = DocumentChange(**(deadline_change | updates))
    validated = validate_evidence(DocumentExtraction(document_type="corrigendum", changes=[change]), (cdac_page,))

    assert validated.verified_changes == []
    assert message in validated.unverified_changes[0].issues[0]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ConnectionError(), "Could not reach local Ollama"),
        (httpx.ReadTimeout("read timed out"), "timed out"),
        (ollama.ResponseError("model not found", 404), "ollama pull qwen2.5:7b"),
    ],
)
def test_handles_ollama_service_errors(cdac_page, error, message):
    client = mock_client("{}")
    client.chat.side_effect = error
    with pytest.raises(ExtractionError, match=message):
        extract_document((cdac_page,), client)


def test_output_limit_is_reported(cdac_page):
    client = mock_client('{"changes":[]}')
    client.chat.return_value.done_reason = "length"
    with pytest.raises(ExtractionError, match="output limit"):
        extract_document((cdac_page,), client)


def test_no_text_does_not_call_ollama():
    client = mock_client("{}")
    with pytest.raises(ExtractionError, match="no extractable text"):
        extract_document((ExtractedPage(1, "", True),), client)
    client.chat.assert_not_called()


def test_long_page_is_fully_batched_and_conflicting_metadata_is_omitted():
    text = "".join(f"line {index:04d}\n" for index in range(1_600))
    page = ExtractedPage(9, text, False)
    client = classified_client(page, '{"tender_id":"first"}', '{"tender_id":"second"}', *(["{}"] * 10))

    extraction, notices = extract_document((page,), client)

    fragments = []
    for call in client.chat.call_args_list[1:]:
        batch = call.kwargs["messages"][1]["content"]
        assert len(batch.encode("utf-8")) <= 9_000
        for fragment in json.loads(batch):
            assert fragment["page"] == 9
            fragments.append(fragment["text"])
    assert client.chat.call_count > 2
    assert fragments[0] + "".join(fragment[250:] for fragment in fragments[1:]) == text
    assert extraction.tender_id is None
    assert any("tender id" in notice for notice in notices)


@pytest.mark.parametrize("text", [
    "AI Interview Preparation Guide\nPractice explaining neural networks in a job interview.",
    "Introduction to Calculus\nChapter 1: Limits and continuity. Solve the exercises below.",
    "Sam Doe — Resume\nWork experience: built and maintained internal Python services.",
    "Procurement textbook\nExercise: draft a tender corrigendum extending a bid submission deadline.",
], ids=["interview-guide", "textbook", "resume", "tender-keywords"])
def test_unrelated_content_stops_after_classification(text):
    page = ExtractedPage(1, text, False)
    client = classified_client(page, document_type="unrelated")
    extraction, notices = extract_document((page,), client)
    validated = validate_evidence(extraction, (page,), notices)

    client.chat.assert_called_once()
    request = client.chat.call_args.kwargs
    assert request["format"] == DocumentClassification.model_json_schema()
    assert json.loads(request["messages"][1]["content"]) == [{"page": 1, "text": text}]
    assert extraction.document_type == "unrelated"
    assert extraction.changes == []
    assert validated.classification.evidence_quote in text
    assert validated.metadata.tender_id is None
    assert validated.verified_changes == validated.unverified_changes == []


def test_tender_keeps_baseline_and_discards_hallucinated_changes(deadline_change):
    page = ExtractedPage(1, "Invitation to bid for managed IT support. Tender ID: IT-22.", False)
    client = classified_client(page, json.dumps({
        "document_type": "tender", "tender_id": "IT-22", "changes": [deadline_change],
    }), document_type="tender")
    extraction, notices = extract_document((page,), client)
    validated = validate_evidence(extraction, (page,), notices)

    assert client.chat.call_count == 2
    assert validated.metadata.tender_id == "IT-22"
    assert extraction.changes == []
    assert validated.verified_changes == validated.unverified_changes == []


def test_ambiguous_procurement_requires_manual_type_before_retry():
    page = ExtractedPage(1, "Procurement schedule notes. Bid date under discussion; draft only.", False)
    client = classified_client(page, document_type="unknown")
    extraction, _ = extract_document((page,), client)
    client.chat.assert_called_once()
    assert extraction.document_type == "unknown"
    assert extraction.changes == []

    retry_client = mock_client('{"document_type":"tender","tender_id":"IT-22"}')
    retry, _ = extract_document(
        (page,), retry_client, manual_type="tender", previous_classification=extraction.classification,
    )
    retry_client.chat.assert_called_once()
    assert retry.document_type == retry.manual_type == "tender"
    assert retry.classification.document_type == "unknown"


@pytest.mark.parametrize("contradiction", ["tender", "unrelated", "unknown"])
def test_disagreement_between_stages_discards_detailed_output(cdac_page, deadline_change, contradiction):
    client = classified_client(cdac_page, json.dumps({
        "document_type": contradiction, "tender_id": "invented", "changes": [deadline_change],
    }))
    extraction, notices = extract_document((cdac_page,), client)
    exported = validate_evidence(extraction, (cdac_page,), notices).model_dump()

    assert exported["metadata"]["document_type"] == "unknown"
    assert exported["metadata"]["tender_id"] is None
    assert exported["verified_changes"] == exported["unverified_changes"] == []
    assert any("disagreed" in notice for notice in notices)


@pytest.mark.parametrize("document_type", ["tender", "unrelated", "unknown"])
def test_export_filters_changes_even_if_an_upstream_caller_passes_them(cdac_page, deadline_change, document_type):
    extraction = DocumentExtraction(
        document_type=document_type, changes=[DocumentChange(**deadline_change)],
    )
    exported = validate_evidence(extraction, (cdac_page,)).model_dump()
    assert exported["verified_changes"] == exported["unverified_changes"] == []


def test_invalid_classification_evidence_downgrades_to_unknown(cdac_page):
    client = mock_client(json.dumps({
        "document_type": "corrigendum", "source_page": 1, "evidence_quote": cdac_page.text,
    }))
    extraction, notices = extract_document((cdac_page,), client)
    client.chat.assert_called_once()
    assert extraction.document_type == "unknown"
    assert extraction.changes == []
    assert "cited page" in notices[0]


def test_classification_samples_across_document():
    pages = tuple(ExtractedPage(i, f"Page {i} of the reference material.", False) for i in range(1, 26))
    client = classified_client(pages[-1], document_type="unrelated")
    extraction, _ = extract_document(pages, client)
    excerpts = json.loads(client.chat.call_args.kwargs["messages"][1]["content"])
    page_numbers = [excerpt["page"] for excerpt in excerpts]
    assert page_numbers[:2] == [1, 2]
    assert len(page_numbers) == 8 and page_numbers[-1] == 25
    assert any(8 <= number <= 18 for number in page_numbers)
    assert extraction.classification.source_page == 25
