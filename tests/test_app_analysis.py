from pathlib import Path
from datetime import date
import json
from unittest.mock import Mock

import pymupdf
from streamlit.testing.v1 import AppTest

import llm_extractor
from database import TenderDatabase
from pdf_ingestion import ingest_pdf
from schemas import DocumentChange, DocumentClassification, DocumentExtraction, DocumentMetadata, ValidatedExtraction


def _pdf_bytes(text):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), text)
        return pdf.tobytes()


def _app_with_storage(tmp_path, *, start_on_analysis=True):
    app_path = Path(__file__).resolve().parents[1] / "app.py"
    source = app_path.read_text(encoding="utf-8").replace(
        'Path(__file__).resolve().parent / "uploads"', f"Path({str(tmp_path)!r})"
    ).replace(
        'Path(__file__).resolve().parent / "data" / "tenderlens.db"',
        f"Path({str(tmp_path / 'tenderlens.db')!r})",
    )
    app = AppTest.from_string(source, default_timeout=30).run()
    if start_on_analysis:
        app.radio[0].set_value("Analyze Document").run()
    return app


def test_ai_runs_only_on_click_and_results_follow_the_upload(tmp_path, monkeypatch):
    extract = Mock(return_value=(DocumentExtraction(document_type="tender", tender_id="TEST-1"), []))
    monkeypatch.setattr(llm_extractor, "extract_document", extract)
    app = _app_with_storage(tmp_path)

    app.get("file_uploader")[0].upload("tender.pdf", _pdf_bytes("Tender"), "application/pdf").run()
    assert app.expander[0].label == "Page 1"
    extract.assert_not_called()

    app.button[0].click().run()
    assert not app.exception
    assert len(app.get("download_button")) == 1
    assert "TEST-1" in app.json[0].value
    app.run()
    assert "TEST-1" in app.json[0].value
    extract.assert_called_once()

    uploader = app.get("file_uploader")[0]
    uploader.clear().upload("tender.pdf", _pdf_bytes("Different content"), "application/pdf").run()
    assert not app.exception
    assert not app.json
    assert not app.get("download_button")
    extract.assert_called_once()


def test_unknown_shows_evidence_and_retries_only_on_explicit_confirmation(tmp_path, monkeypatch):
    classification = DocumentClassification(
        document_type="unknown", source_page=1, evidence_quote="Draft procurement schedule",
    )
    extract = Mock(side_effect=[
        (DocumentExtraction(classification=classification, changes=[DocumentChange(field_name="irrelevant")]), []),
        (DocumentExtraction(
            document_type="tender", classification=classification, manual_type="tender", tender_id="TEST-2",
        ), []),
    ])
    monkeypatch.setattr(llm_extractor, "extract_document", extract)
    app = _app_with_storage(tmp_path)
    app.get("file_uploader")[0].upload("draft.pdf", _pdf_bytes("Draft procurement schedule"), "application/pdf").run()
    app.button(key="analyze_pdf").click().run()

    assert not app.exception
    assert any("Manual document review" in warning.value for warning in app.warning)
    assert any("AI processing time" in caption.value for caption in app.caption)
    assert any("page 1" in item.value for item in app.text)
    structured = json.loads(app.json[0].value)
    assert structured["verified_changes"] == structured["unverified_changes"] == []
    assert app.button(key="retry_extraction").proto.disabled

    app.get("segmented_control")[0].set_value("tender").run()
    extract.assert_called_once()
    app.button(key="retry_extraction").click().run()
    assert not app.exception
    assert extract.call_args.kwargs == {"manual_type": "tender", "previous_classification": classification}
    assert "TEST-2" in app.json[0].value
    assert not app.get("segmented_control")


def test_unrelated_shows_skip_message_and_exports_no_changes(tmp_path, monkeypatch):
    classification = DocumentClassification(
        document_type="unrelated", source_page=1, evidence_quote="Interview guide",
    )
    extract = Mock(return_value=(DocumentExtraction(
        document_type="unrelated", classification=classification,
        tender_id="invented", changes=[DocumentChange(field_name="irrelevant")],
    ), []))
    monkeypatch.setattr(llm_extractor, "extract_document", extract)
    app = _app_with_storage(tmp_path)
    app.get("file_uploader")[0].upload("guide.pdf", _pdf_bytes("Interview guide"), "application/pdf").run()
    app.button(key="analyze_pdf").click().run()
    assert not app.exception
    assert any("Detailed extraction was skipped" in item.value for item in app.info)
    assert not app.get("segmented_control")
    structured = json.loads(app.json[0].value)
    assert structured["metadata"]["tender_id"] is None
    assert structured["verified_changes"] == structured["unverified_changes"] == []


def test_reviewed_registration_and_reanalysis_are_saved_from_the_app(tmp_path, monkeypatch):
    extract = Mock(return_value=(DocumentExtraction(
        document_type="tender", tender_id="AI-42", tender_title="AI title",
    ), []))
    monkeypatch.setattr(llm_extractor, "extract_document", extract)
    app = _app_with_storage(tmp_path)
    app.get("file_uploader")[0].upload("tender.pdf", _pdf_bytes("Invitation to bid"), "application/pdf").run()
    app.button(key="analyze_pdf").click().run()

    app.text_input[0].set_value("REVIEWED-42")
    app.text_input[1].set_value("Reviewed title")
    app.text_input[3].set_value("2025-03-25")
    next(button for button in app.button if button.label == "Register Tender").click().run()
    assert not app.exception
    assert any("REVIEWED-42" in item.value for item in app.success)
    assert any("Registered tender: REVIEWED-42" == item.value for item in app.text)
    app.button(key="analyze_pdf").click().run()
    app.run()

    database = TenderDatabase(tmp_path / "tenderlens.db")
    [document] = database.list_documents()
    assert len(database.list_analyses(document["id"])) == 2
    [tender] = database.list_tenders()
    assert (tender["title"], tender["submission_deadline"]) == ("Reviewed title", "2025-03-25")

    app.radio[0].set_value("Document History").run()
    app.selectbox[0].set_value(document["id"]).run()
    assert not app.exception
    assert len([item for item in app.expander if item.label.startswith("Analysis ")]) == 2


def test_manual_registration_and_confirmed_link_from_history(tmp_path, monkeypatch):
    extract = Mock(return_value=(DocumentExtraction(
        document_type="corrigendum", tender_id="ORIGINAL-42",
    ), []))
    monkeypatch.setattr(llm_extractor, "extract_document", extract)
    app = _app_with_storage(tmp_path)
    app.get("file_uploader")[0].upload("corrigendum.pdf", _pdf_bytes("Corrigendum"), "application/pdf").run()
    app.button(key="analyze_pdf").click().run()
    assert any("unmatched" in item.value for item in app.info)

    app.radio[0].set_value("Registered Tenders").run()
    app.text_input[0].set_value("ORIGINAL-42")
    app.text_input[1].set_value("Original title")
    next(button for button in app.button if button.label == "Register Tender").click().run()
    assert not app.exception
    assert "ORIGINAL-42" in app.success[0].value

    database = TenderDatabase(tmp_path / "tenderlens.db")
    [tender] = database.list_tenders()
    [document] = database.list_documents()
    assert tender["registration_source"] == "manual"
    assert document["tender_id"] is None

    app.radio[0].set_value("Document History").run()
    app.selectbox[0].set_value(document["id"]).run()
    app.selectbox[1].set_value(tender["id"])
    next(button for button in app.button if button.label == "Confirm tender link").click().run()
    assert not app.exception
    assert database.get_document(document["id"])["linked_tender_id"] == "ORIGINAL-42"
    assert any("Linked tender: ORIGINAL-42" in item.value for item in app.text)


def test_pending_and_registered_tender_history_views_apply_explicitly(tmp_path):
    app = _app_with_storage(tmp_path)
    database = TenderDatabase(tmp_path / "tenderlens.db")
    tender_id = database.register_tender("TENDER-42", "IT services", "C-DAC", "2026-12-09")
    document_id = database.save_document("d" * 64, "corrigendum.pdf", tmp_path / "corrigendum.pdf")
    analysis = ValidatedExtraction(
        metadata=DocumentMetadata(document_type="corrigendum", tender_id="TENDER-42"),
        verified_changes=[DocumentChange(
            change_type="deadline", field_name="Bid submission deadline",
            previous_value="2026-12-09", revised_value="2026-12-22",
            source_page=1, evidence_quote="Bid submission deadline extended from 9 December 2026 to 22 December 2026.",
        )], unverified_changes=[], notices=[],
    )
    database.save_analysis(document_id, "qwen2.5:7b", analysis)

    app.radio[0].set_value("Pending Amendments").run()
    apply = next(button for button in app.button if button.label == "Apply Amendment")
    assert not apply.proto.disabled
    assert database.list_tenders()[0]["submission_deadline"] == "2026-12-09"
    apply.click().run()
    assert not app.exception
    assert "Submission deadline updated." == app.success[0].value
    assert database.list_tenders()[0]["submission_deadline"] == "2026-12-22"

    app.radio[0].set_value("Amendment History").run()
    assert any(expander.label.startswith("Applied · TENDER-42") for expander in app.expander)
    app.radio[0].set_value("Registered Tenders").run()
    app.selectbox[0].set_value(tender_id).run()
    assert any(expander.label.startswith("Applied · TENDER-42") for expander in app.expander)


def test_ui_blocks_application_and_records_rejection(tmp_path):
    app = _app_with_storage(tmp_path)
    database = TenderDatabase(tmp_path / "tenderlens.db")
    document_id = database.save_document("e" * 64, "unmatched.pdf", tmp_path / "unmatched.pdf")
    database.save_analysis(
        document_id, "qwen2.5:7b", ValidatedExtraction(
            metadata=DocumentMetadata(document_type="corrigendum", tender_id="MISSING"),
            verified_changes=[DocumentChange(
                change_type="deadline", field_name="Bid submission deadline", previous_value="2026-12-09",
                revised_value="2026-12-22", source_page=1, evidence_quote="Explicit amendment.",
            )], unverified_changes=[], notices=[],
        ),
    )
    app.radio[0].set_value("Pending Amendments").run()
    assert next(button for button in app.button if button.label == "Apply Amendment").proto.disabled
    assert any("Link the corrigendum" in warning.value for warning in app.warning)
    app.text_input[0].set_value("Unmatched source.")
    next(button for button in app.button if button.label == "Reject Amendment").click().run()
    assert not app.exception
    [entry] = database.list_amendment_history()
    assert entry["action"] == "rejected"
    assert entry["rejection_reason"] == "Unmatched source."


def test_watchlist_alerts_and_checklist_workflow_in_app(tmp_path):
    app = _app_with_storage(tmp_path, start_on_analysis=False)
    assert app.radio[0].value == "Watchlist"
    assert any("No registered tenders" in item.value for item in app.info)
    database = TenderDatabase(tmp_path / "tenderlens.db")
    tender_id = database.register_tender("IT-42", "Managed IT", "C-DAC", "2026-12-09")
    database.register_tender("OTHER", "Other tender")
    document = database.save_document("f" * 64, "corrigendum.pdf", tmp_path / "corrigendum.pdf")
    database.save_analysis(
        document, "qwen2.5:7b", ValidatedExtraction(
            metadata=DocumentMetadata(document_type="corrigendum", tender_id="IT-42"),
            verified_changes=[DocumentChange(
                change_type="deadline", field_name="Bid submission deadline", source_page=1,
                previous_value="2026-12-09", revised_value="2026-12-22", evidence_quote="Verified test quote.",
            )], unverified_changes=[], notices=[],
        ),
    )
    database.apply_amendment(database.list_pending_amendments()[0]["id"])
    app.run()
    app.text_input[0].set_value("managed").run()
    assert list(app.dataframe[0].value["Tender ID"]) == ["IT-42"]
    assert app.dataframe[0].value.iloc[0]["Open tasks"] == 3
    app.selectbox[1].set_value(tender_id).run()
    assert any(item.value == "Linked documents" for item in app.subheader)
    assert any(item.label.startswith("Applied · IT-42") for item in app.expander)

    app.radio[0].set_value("Alerts").run()
    assert app.metric[0].value == "1"
    assert any(item.label.startswith("Deadline extended · IT-42") for item in app.expander)
    next(item for item in app.button if item.label == "Mark as read").click().run()
    assert app.metric[0].value == "0"
    assert database.list_alerts()[0]["read_at"]

    app.radio[0].set_value("Checklist").run()
    app.selectbox[0].set_value("completed")
    app.date_input[0].set_value(date(2026, 12, 20))
    next(item for item in app.button if item.label == "Save task").click().run()
    assert not app.exception
    completed = [row for row in database.list_checklist() if row["status"] == "completed"]
    assert len(completed) == 1 and completed[0]["due_date"] == "2026-12-20"
    assert any("Completed" in item.label for item in app.expander)


def test_document_history_can_reprocess_saved_pdf_and_accept_correction(tmp_path, monkeypatch):
    quote = "Bid submission deadline has been revised from 2026-12-09 to 2026-12-22."
    extraction = DocumentExtraction(
        document_type="corrigendum", tender_id="IT-42", changes=[DocumentChange(
            field_name="Bid submission deadline", source_page=1, evidence_quote=quote,
            previous_value="2026-12-09", revised_value="2026-12-22",
        )],
    )
    extract = Mock(return_value=(extraction, []))
    monkeypatch.setattr(llm_extractor, "extract_document", extract)
    app = _app_with_storage(tmp_path, start_on_analysis=False)
    database = TenderDatabase(tmp_path / "tenderlens.db")
    database.register_tender("IT-42", submission_deadline="2026-12-09")
    pdf = ingest_pdf(_pdf_bytes(quote), tmp_path / "uploads")
    document = database.save_document(pdf.sha256, "corrigendum.pdf", pdf.path)
    original = database.save_analysis(
        document, "qwen2.5:7b", ValidatedExtraction(
            metadata=DocumentMetadata(document_type="corrigendum", tender_id="IT-42"),
            verified_changes=[], unverified_changes=[], notices=[],
        ),
    )
    app.radio[0].set_value("Document History").run()
    app.selectbox[0].set_value(document).run()
    next(button for button in app.button if button.label == "Reprocess saved PDF for review").click().run()
    assert not app.exception
    assert database.get_document(document)["latest_analysis_id"] == original
    assert len(database.list_analyses(document)) == 2
    assert not database.list_pending_amendments()
    next(button for button in app.button if button.label == "Accept corrected analysis").click().run()
    assert not app.exception
    assert len(database.list_pending_amendments()) == 1
    assert database.list_tenders()[0]["submission_deadline"] == "2026-12-09"
    extract.assert_called_once()
