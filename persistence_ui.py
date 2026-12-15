"""Streamlit views for tender registration and stored procurement history."""

import sqlite3

import streamlit as st

from amendment_ui import show_amendment_history
from database import RegistrationError, TenderDatabase
from schemas import DocumentMetadata, ValidatedExtraction


def registration_form(
    database: TenderDatabase, metadata: DocumentMetadata | None = None, analysis_id: int | None = None,
) -> None:
    st.subheader("Review and register tender" if metadata else "Register a tender manually")
    st.caption(
        "Fields are prefilled from AI extraction. Review or edit them before registering."
        if metadata else "Enter the original tender details for historical replay."
    )
    metadata = metadata or DocumentMetadata()
    with st.form(f"register_tender_{analysis_id or 'manual'}"):
        identifier = st.text_input("Tender ID (required)", value=metadata.tender_id or "")
        title = st.text_input("Title", value=metadata.tender_title or "")
        organization = st.text_input("Issuing organization", value=metadata.issuing_organization or "")
        deadline = st.text_input("Submission deadline", value=metadata.bid_submission_deadline or "")
        submitted = st.form_submit_button("Register Tender")
    if submitted:
        try:
            database.register_tender(identifier, title, organization, deadline, analysis_id=analysis_id)
        except RegistrationError as error:
            st.error(str(error))
        except sqlite3.Error:
            st.error("The tender could not be registered in the local database.")
        else:
            st.session_state["registration_notice"] = f"Tender {identifier.strip()} registered."
            st.rerun()


def show_registration_notice() -> None:
    notice = st.session_state.pop("registration_notice", None)
    if notice:
        st.success(notice)


def corrigendum_link(
    database: TenderDatabase, document: sqlite3.Row, *, location: str, extracted_id: str | None = None,
) -> None:
    if document["linked_tender_id"] is not None:
        linked = document["linked_tender_id"]
        st.text(f"Linked tender: {linked} · {document['linked_tender_title'] or 'Untitled tender'}")
        if extracted_id and extracted_id.strip().casefold() != linked.casefold():
            st.warning("The latest extracted tender ID differs from the existing link. Review the source PDF.")
        return

    st.info("This corrigendum is unmatched. Its analysis and amendment candidates are saved.")
    tenders = {tender["id"]: tender for tender in database.list_tenders()}
    if not tenders:
        st.caption("Register the original tender in Registered Tenders to link this corrigendum.")
        return
    with st.form(f"{location}_link_{document['id']}"):
        selected = st.selectbox(
            "Tender to link",
            options=list(tenders),
            index=None,
            format_func=lambda key: f"{tenders[key]['tender_id']} · {tenders[key]['title'] or 'Untitled tender'}",
        )
        submitted = st.form_submit_button("Confirm tender link")
    if submitted:
        if selected is None:
            st.error("Select a tender to confirm the link.")
            return
        try:
            database.link_corrigendum(document["id"], selected)
        except RegistrationError as error:
            st.error(str(error))
        except sqlite3.Error:
            st.error("The corrigendum could not be linked in the local database.")
        else:
            st.rerun()


def show_registered_tenders(database: TenderDatabase) -> None:
    st.header("Registered Tenders")
    show_registration_notice()
    tenders = database.list_tenders()
    if not tenders:
        st.info("No tenders have been registered.")
    else:
        st.dataframe([
            {
                "Tender ID": tender["tender_id"],
                "Title": tender["title"],
                "Organization": tender["issuing_organization"],
                "Submission deadline": tender["submission_deadline"],
                "Linked documents": tender["linked_document_count"],
                "Registration source": "Manual" if tender["registration_source"] == "manual" else "AI-assisted, reviewed",
            }
            for tender in tenders
        ], hide_index=True, alt="Registered tenders, submission deadlines, and linked document counts")
        tender_labels = {tender["id"]: tender["tender_id"] for tender in tenders}
        selected = st.selectbox(
            "View amendment history for tender", options=list(tender_labels), index=None,
            format_func=tender_labels.__getitem__,
        )
        if selected is not None:
            show_amendment_history(database, selected)
    registration_form(database)


def show_document_history(database: TenderDatabase, *, reprocess=None) -> None:
    st.header("Document History")
    documents = {row["id"]: row for row in database.list_documents()}
    if not documents:
        st.info("No documents have been saved.")
        return
    st.dataframe([
        {
            "Document": row["original_filename"],
            "Classification": row["latest_classification"] or "—",
            "Analysis status": (row["verification_status"] or "not analyzed").replace("_", " ").capitalize(),
            "Uploaded (UTC)": row["uploaded_at"],
            "Linked tender": row["linked_tender_id"],
        }
        for row in documents.values()
    ], hide_index=True, alt="Saved documents, their latest classification, and analysis status")
    selected = st.selectbox(
        "View saved document",
        options=list(documents),
        index=None,
        format_func=lambda key: f"{documents[key]['original_filename']} · {documents[key]['sha256'][:12]}",
    )
    if selected is None:
        return
    document = documents[selected]
    analyses = database.list_analyses(selected)
    if not analyses:
        st.caption("No completed analyses for this document.")
    active = next((run for run in analyses if run["id"] == document["latest_analysis_id"]), None)
    if active is not None:
        latest = ValidatedExtraction.model_validate_json(active["extraction_json"])
        if latest.metadata.document_type == "corrigendum":
            corrigendum_link(database, document, location="history", extracted_id=latest.metadata.tender_id)
        elif latest.metadata.document_type == "tender" and document["tender_id"] is None:
            show_registration_notice()
            registration_form(database, latest.metadata, active["id"])
    if analyses and reprocess is not None:
        reprocess(database, document, analyses[0])
    for run in analyses:
        status = run["verification_status"].replace("_", " ")
        with st.expander(f"Analysis {run['id']} · {run['classification']} · {run['analyzed_at']} UTC"):
            st.text(f"{run['model_name']} · {status}")
            if run["review_required"]:
                st.text(f"Correction accepted {run['accepted_at']} UTC" if run["accepted_at"] else "Correction preview")
            st.json(run["extraction_json"])
