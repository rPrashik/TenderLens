"""Streamlit entry point for TenderLens."""

from html import escape
from hashlib import sha256
from pathlib import Path
import sqlite3
from time import perf_counter

import streamlit as st

from amendment_ui import show_amendment_history, show_pending_amendments
from database import RegistrationError, TenderDatabase
from evidence_validator import validate_evidence
from field_normalization import SUBMISSION_DEADLINE
from llm_extractor import MODEL, ExtractionError, extract_document
from pdf_ingestion import IngestedPDF, InvalidPDF, extract_pages, ingest_pdf
from persistence_ui import (
    corrigendum_link, registration_form, show_document_history, show_registered_tenders, show_registration_notice,
)
from schemas import DocumentChange, ProcurementType, ValidatedExtraction
from workflow_ui import show_alerts, show_checklist, show_watchlist


UPLOAD_DIR = Path(__file__).resolve().parent / "uploads"
DATABASE_PATH = Path(__file__).resolve().parent / "data" / "tenderlens.db"


def _show_changes(changes: list[DocumentChange], review_notes: list[str] | None = None) -> None:
    for index, change in enumerate(changes):
        field = change.field_name or "Unknown field"
        page = f"Page {change.source_page}" if change.source_page is not None else "Unknown page"
        with st.expander(f"{page} · {field}"):
            st.text(f"Original field: {field}")
            st.text(f"Canonical field: {change.canonical_field or 'Unmapped'}")
            st.text(f"Category: {change.change_type or 'Unknown'}")
            st.text(f"Previous: {change.previous_value or '—'}")
            st.text(f"Revised: {change.revised_value or '—'}")
            if review_notes is not None:
                st.warning(review_notes[index])
            elif change.scope in {"historical", "duplicate"}:
                st.info("Portal snapshot for inspection. It does not establish a previous/revised pair.")
            else:
                st.success("Evidence verified.")
            for reference in change.source_references:
                headers = " · ".join(reference.headers)
                st.text(f"Page {reference.page} · {reference.method.capitalize()}" + (f" · {headers}" if headers else ""))
                if reference.bbox:
                    st.caption(f"PDF row bounds: {', '.join(f'{coordinate:.1f}' for coordinate in reference.bbox)}")
                st.html(f'<pre style="white-space: pre-wrap"><span>{escape(reference.quote)}</span></pre>')
            if not change.source_references and change.evidence_quote:
                st.html(f'<pre style="white-space: pre-wrap"><span>{escape(change.evidence_quote)}</span></pre>')
            elif not change.source_references:
                st.text("No quotation supplied.")
            if change.suggested_action:
                st.text(f"AI-suggested action: {change.suggested_action}")


def _show_analysis(analysis: ValidatedExtraction, filename: str, duration: float) -> None:
    document_type = analysis.metadata.document_type or "unknown"
    st.subheader(f"Document classification: {document_type.capitalize()}")
    st.caption(f"AI processing time: {duration:.2f} seconds")
    if analysis.diagnostics:
        with st.expander("Processing diagnostics"):
            for metric, value in analysis.diagnostics.items():
                label = metric.removesuffix("_seconds").replace("_", " ").capitalize()
                st.text(f"{label}: {value:.3f} s" if metric.endswith("_seconds") else f"{label}: {value}")
    classification = analysis.classification
    if analysis.manual_type:
        st.text(f"Document type selected for retry: {analysis.manual_type.capitalize()}.")
    if classification and classification.evidence_quote:
        st.text(f"AI classification evidence ({classification.document_type}, page {classification.source_page})")
        st.text(classification.evidence_quote)
    else:
        st.caption("No supporting classification quotation is available.")

    if document_type == "unrelated":
        st.info("This document is unrelated to tender procurement. Detailed extraction was skipped.")
    elif document_type == "unknown":
        st.warning("Manual document review is required. The analysis did not produce amendment records.")
    else:
        st.subheader("Document metadata")
        st.caption("AI-extracted metadata. Check critical fields against the PDF.")
        st.table([
            {"Field": field.replace("_", " ").capitalize(), "Value": value or "—"}
            for field, value in analysis.metadata.model_dump(exclude={"document_type"}).items()
        ])
    for notice in analysis.notices:
        st.warning(notice)

    actionable = [change for change in analysis.verified_changes if change.canonical_field == SUBMISSION_DEADLINE]
    unsupported = [change for change in analysis.verified_changes if change.canonical_field != SUBMISSION_DEADLINE]
    if actionable:
        st.subheader("Verified submission deadline changes")
        st.caption("Eligibility to apply depends on the linked tender and its current registered deadline.")
        _show_changes(actionable)
    if unsupported:
        st.subheader("Verified changes outside the supported field")
        st.caption("These changes cannot update the submission deadline.")
        _show_changes(unsupported)
    review = [item for item in analysis.unverified_changes if item.change.canonical_field in (None, SUBMISSION_DEADLINE)]
    unsupported_review = [item for item in analysis.unverified_changes if item not in review]
    if review:
        st.subheader("Changes requiring manual review")
        _show_changes([item.change for item in review], [" ".join(item.issues) for item in review])
    if unsupported_review:
        st.subheader("Unsupported changes requiring review")
        _show_changes([item.change for item in unsupported_review], [" ".join(item.issues) for item in unsupported_review])
    if analysis.historical_references:
        st.subheader("Historical and duplicate references")
        _show_changes(analysis.historical_references)
    if document_type == "corrigendum" and not analysis.verified_changes and not analysis.unverified_changes:
        st.info("No changes were extracted from the available text.")

    structured_json = analysis.model_dump_json(indent=2)
    with st.expander("Structured JSON"):
        st.json(structured_json)
    st.download_button(
        "Download validated JSON",
        data=structured_json,
        file_name=f"{Path(filename).stem}-analysis.json",
        mime="application/json",
        on_click="ignore",
    )


def _run_analysis(
    database: TenderDatabase, document_id: int, result: IngestedPDF,
    manual_type: ProcurementType | None = None,
    previous: ValidatedExtraction | None = None,
) -> bool:
    try:
        with st.spinner("Analyzing the PDF with local Ollama…"):
            started = perf_counter()
            if manual_type and previous:
                extraction, notices = extract_document(
                    result.pages, manual_type=manual_type, previous_classification=previous.classification,
                )
            else:
                extraction, notices = extract_document(result.pages)
            analysis = validate_evidence(extraction, result.pages, notices)
            duration = perf_counter() - started
            analysis.diagnostics.update(pdf_extraction_seconds=result.extraction_seconds, analysis_seconds=duration)
            analysis_id = database.save_analysis(document_id, MODEL, analysis)
            st.session_state["saved_analysis_result"] = (analysis, duration, analysis_id)
    except ExtractionError as error:
        st.error(str(error))
        return False
    except (RegistrationError, sqlite3.Error):
        st.error("The analysis could not be saved in the local database.")
        return False
    return True


def _reprocess_saved(database: TenderDatabase, document: sqlite3.Row, latest: sqlite3.Row) -> None:
    if st.button("Reprocess saved PDF for review", key=f"reprocess_{document['id']}"):
        try:
            with st.spinner("Reprocessing the original PDF locally…"):
                content = Path(document["file_path"]).read_bytes()
                if sha256(content).hexdigest() != document["sha256"]:
                    raise InvalidPDF("The stored PDF no longer matches the original upload.")
                started = perf_counter()
                pages = extract_pages(content)
                pdf_seconds = perf_counter() - started
                extraction, notices = extract_document(pages)
                analysis = validate_evidence(extraction, pages, notices)
                analysis.diagnostics.update(pdf_extraction_seconds=pdf_seconds, analysis_seconds=perf_counter() - started - pdf_seconds)
                database.save_analysis(document["id"], MODEL, analysis, review_required=True)
        except (InvalidPDF, ExtractionError) as error:
            st.error(str(error))
        except (OSError, sqlite3.Error, RegistrationError):
            st.error("The stored PDF could not be reprocessed or the result could not be saved.")
        else:
            st.rerun()
    if not latest["review_required"] or latest["accepted_at"]:
        return
    st.subheader("Corrected analysis awaiting acceptance")
    analysis = ValidatedExtraction.model_validate_json(latest["extraction_json"])
    _show_analysis(analysis, document["original_filename"], analysis.diagnostics.get("analysis_seconds", 0))
    st.caption("Acceptance replaces obsolete pending candidates. Existing decisions remain in the audit history.")
    eligible = analysis.metadata.document_type == "corrigendum" and bool(analysis.verified_changes)
    if st.button("Accept corrected analysis", key=f"accept_reprocess_{latest['id']}", disabled=not eligible):
        try:
            database.accept_reprocessing(document["id"], latest["id"])
        except RegistrationError as error:
            st.error(str(error))
        else:
            st.rerun()


def _analyze(database: TenderDatabase, document_id: int, result: IngestedPDF, filename: str) -> None:
    document_key = (result.sha256, filename)
    if st.session_state.get("analysis_document") != document_key:
        st.session_state.pop("saved_analysis_result", None)
        st.session_state["analysis_document"] = document_key

    if st.button("Analyze with AI", key="analyze_pdf"):
        _run_analysis(database, document_id, result)
    if "saved_analysis_result" in st.session_state:
        analysis, duration, analysis_id = st.session_state["saved_analysis_result"]
        _show_analysis(analysis, filename, duration)
        if analysis.metadata.document_type == "unknown":
            manual_type = st.segmented_control(
                "Document type for manual retry",
                ("tender", "corrigendum"),
                format_func=str.capitalize,
                key=f"manual_type_{result.sha256}",
            )
            if st.button("Retry extraction", disabled=manual_type is None, key="retry_extraction"):
                if _run_analysis(database, document_id, result, manual_type, analysis):
                    st.rerun()
        document = database.get_document(document_id)
        if document is None or document["latest_analysis_id"] != analysis_id:
            st.info("A newer analysis or database change exists. Open Document History to review it.")
        elif analysis.metadata.document_type == "tender":
            if document["linked_tender_id"] is None:
                registration_form(database, analysis.metadata, analysis_id)
            else:
                st.text(f"Registered tender: {document['linked_tender_id']}")
        elif analysis.metadata.document_type == "corrigendum":
            corrigendum_link(database, document, location="analysis", extracted_id=analysis.metadata.tender_id)


def _show_document_analysis(database: TenderDatabase) -> None:
    show_registration_notice()
    upload = st.file_uploader("Upload a tender or corrigendum PDF", type=["pdf"])
    if upload is None:
        st.session_state.pop("analysis_document", None)
        st.session_state.pop("saved_analysis_result", None)
        st.session_state.pop("parsed_upload", None)
        return

    try:
        parsed = st.session_state.get("parsed_upload")
        if parsed and parsed[0] == upload.file_id and parsed[1].path.is_file():
            result = parsed[1]
        else:
            result = ingest_pdf(upload.getvalue(), UPLOAD_DIR)
            st.session_state["parsed_upload"] = (upload.file_id, result)
    except InvalidPDF as error:
        st.session_state.pop("analysis_document", None)
        st.session_state.pop("saved_analysis_result", None)
        st.error(str(error))
        return
    except OSError:
        st.session_state.pop("analysis_document", None)
        st.session_state.pop("saved_analysis_result", None)
        st.error("TenderLens could not save the PDF. Check that the uploads folder is writable.")
        return

    st.text(upload.name)
    st.metric("Pages", len(result.pages))
    st.text(f"SHA-256: {result.sha256}")
    if result.duplicate:
        st.info("An identical PDF is already saved locally.")
    else:
        st.success("PDF saved locally.")

    document_id = database.save_document(result.sha256, upload.name, result.path)
    _analyze(database, document_id, result, upload.name)

    for page in result.pages:
        label = f"Page {page.number}"
        if page.needs_ocr:
            label += " · OCR required"
        with st.expander(label):
            if page.needs_ocr:
                st.warning("This page contains images but has no extractable text. It requires OCR.")
            elif not page.text.strip():
                st.info("No extractable text on this page.")
            if page.text:
                st.html(f'<pre style="white-space: pre-wrap"><span>{escape(page.text)}</span></pre>')


def main() -> None:
    st.set_page_config(page_title="TenderLens")
    st.title("TenderLens")
    section = st.sidebar.radio(
        "Navigation",
        ("Watchlist", "Analyze Document", "Registered Tenders", "Pending Amendments",
         "Amendment History", "Checklist", "Alerts", "Document History"),
    )
    database = TenderDatabase(DATABASE_PATH)
    try:
        database.initialize()
        pending, unread = database.navigation_counts()
        st.sidebar.caption(f"Pending amendments: {pending} · Unread alerts: {unread}")
        if section == "Watchlist":
            show_watchlist(database)
        elif section == "Registered Tenders":
            show_registered_tenders(database)
        elif section == "Document History":
            show_document_history(database, reprocess=_reprocess_saved)
        elif section == "Pending Amendments":
            show_pending_amendments(database)
        elif section == "Amendment History":
            show_amendment_history(database)
        elif section == "Checklist":
            show_checklist(database)
        elif section == "Alerts":
            show_alerts(database)
        else:
            _show_document_analysis(database)
    except (OSError, sqlite3.Error):
        st.error("TenderLens could not access the local database. Check that the data folder is writable.")


if __name__ == "__main__":
    main()
