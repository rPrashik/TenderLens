"""Streamlit views for reviewing pending amendments and their audit history."""

import sqlite3
import json

import streamlit as st

from database import AmendmentDecisionError, TenderDatabase, compare_candidate
from field_normalization import canonical_field


def _decide(database: TenderDatabase, amendment_id: int, *, reject: bool = False, reason: str = "") -> None:
    try:
        if reject:
            changed = database.reject_amendment(amendment_id, reason)
        else:
            changed = database.apply_amendment(amendment_id)
    except AmendmentDecisionError as error:
        st.error(str(error))
    except sqlite3.Error:
        st.error("The amendment decision could not be saved. The transaction was rolled back.")
    else:
        st.session_state["amendment_notice"] = (
            ("Amendment rejected." if reject else "Submission deadline updated.")
            if changed else "This amendment was already decided."
        )
        st.rerun()


def show_pending_amendments(database: TenderDatabase) -> None:
    st.header("Pending Amendments")
    notice = st.session_state.pop("amendment_notice", None)
    if notice:
        st.success(notice)
    candidates = database.list_pending_amendments()
    if not candidates:
        st.info("There are no pending amendments.")

    for candidate in candidates:
        comparison = compare_candidate(candidate)
        status = comparison.outcome.replace("_", " ").capitalize()
        amendment_id = candidate["id"]
        field = candidate["field_name"] or "Unknown field"
        with st.expander(f"{status} · {field} · Amendment {amendment_id}"):
            tender = candidate["registered_tender_id"] or "Unmatched"
            title = candidate["tender_title"] or "—"
            st.text(f"Tender: {tender} · {title}")
            st.text(f"Source document: {candidate['original_filename']}")
            st.text(f"Original field: {field}")
            st.text(f"Canonical field: {candidate['canonical_field'] or canonical_field(field) or 'Unmapped'}")
            st.text(f"Category: {candidate['change_type'] or 'Unknown'}")
            st.text(f"Current database value: {candidate['current_value'] or '—'}")
            st.text(f"Extracted previous value: {candidate['previous_value'] or '—'}")
            st.text(f"Proposed revised value: {candidate['revised_value'] or '—'}")
            st.text(f"Verification: {candidate['verification_status'].replace('_', ' ').capitalize()}")
            st.text(f"Source page: {candidate['source_page'] if candidate['source_page'] is not None else '—'}")
            st.text(candidate["evidence_quote"] or "No evidence quotation supplied.")
            if candidate["verification_status"] == "manual_review":
                analysis = json.loads(candidate["extraction_json"])
                for item in analysis.get("unverified_changes", []):
                    change = item["change"]
                    if all(change.get(key) == candidate[key] for key in (
                        "field_name", "previous_value", "revised_value", "source_page",
                    )):
                        for issue in item["issues"]:
                            st.warning(issue)
            eligible = comparison.outcome == "ready_to_apply"
            if eligible:
                st.success(comparison.reason)
            elif comparison.outcome == "already_reflected":
                st.info(comparison.reason)
            else:
                st.warning(comparison.reason)
            if st.button("Apply Amendment", key=f"apply_amendment_{amendment_id}", disabled=not eligible):
                _decide(database, amendment_id)

            with st.form(f"reject_amendment_{amendment_id}"):
                reason = st.text_input("Rejection reason (optional)")
                if st.form_submit_button("Reject Amendment"):
                    _decide(database, amendment_id, reject=True, reason=reason)


def show_amendment_history(database: TenderDatabase, tender_id: int | None = None) -> None:
    if tender_id is None:
        st.header("Amendment History")
    history = database.list_amendment_history(tender_id)
    if not history:
        st.info("There are no recorded amendment decisions.")
        return
    for entry in history:
        action = entry["action"].capitalize()
        tender = entry["registered_tender_id"] or "Unmatched"
        timestamp = entry["action_timestamp"]
        with st.expander(f"{action} · {tender} · Amendment {entry['amendment_id']} · {timestamp} UTC"):
            st.text(f"Field: {entry['field_name'] or '—'}")
            st.text(f"Previous value: {entry['previous_value'] or '—'}")
            st.text(f"Revised value: {entry['revised_value'] or '—'}")
            st.text(f"Source document: {entry['original_filename']}")
            st.text(f"Source page: {entry['source_page'] if entry['source_page'] is not None else '—'}")
            st.text(entry["evidence_quote"] or "No evidence quotation supplied.")
            if entry["rejection_reason"]:
                st.text(f"Rejection reason: {entry['rejection_reason']}")
