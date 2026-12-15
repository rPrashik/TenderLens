"""Streamlit views for the registered-tender watchlist and local follow-ups."""

from datetime import date, datetime, timezone
from itertools import groupby
import sqlite3

import streamlit as st

from amendment_comparison import normalize_deadline
from amendment_ui import show_amendment_history
from database import TenderDatabase
from tender_workflow import deadline_clock


TASK_LABELS = {"pending": "Pending", "in_progress": "In progress", "completed": "Completed"}


def show_watchlist(database: TenderDatabase) -> None:
    st.header("Watchlist")
    tenders = database.list_watchlist()
    if not tenders:
        st.info("No registered tenders yet. Add one in Registered Tenders.")
        return
    search = st.text_input("Search by tender ID or title").strip().casefold()
    pending = st.checkbox("With pending amendments")
    upcoming = st.checkbox("Upcoming deadlines (next 30 days)")
    tasks = st.checkbox("With open checklist tasks")
    order = st.selectbox("Sort by", ("Tender ID", "Submission deadline (earliest first)", "Submission deadline (latest first)"))
    now = datetime.now(timezone.utc)
    filtered = []
    for tender in tenders:
        clock, is_upcoming = deadline_clock(tender["submission_deadline"], now)
        if upcoming and not is_upcoming or pending and not tender["pending_count"] or tasks and not tender["open_task_count"]:
            continue
        if search and search not in tender["tender_id"].casefold() and search not in (tender["title"] or "").casefold():
            continue
        deadline = normalize_deadline(tender["submission_deadline"])
        filtered.append((tender, clock, deadline.isoformat() if deadline else None))
    if order != "Tender ID":
        dated = [item for item in filtered if item[2] is not None]
        dated.sort(key=lambda item: item[2], reverse=order.endswith("(latest first)"))
        filtered = dated + [item for item in filtered if item[2] is None]
    st.caption("Countdowns and the upcoming filter require an explicit time zone. Offset deadlines sort in UTC.")
    if not filtered:
        st.info("No tenders match these filters.")
        return
    st.dataframe([
        {
            "Tender ID": row["tender_id"], "Title": row["title"], "Organization": row["issuing_organization"],
            "Submission deadline": row["submission_deadline"], "Time remaining": clock,
            "Pending amendments": row["pending_count"], "Applied amendments": row["applied_count"],
            "Open tasks": row["open_task_count"], "Unread alerts": row["unread_count"], "Updated (UTC)": row["updated_at"],
        }
        for row, clock, _ in filtered
    ], hide_index=True, alt="Registered tenders with deadlines and outstanding work")
    options = {row["id"]: row for row, _, _ in filtered}
    selected = st.selectbox(
        "View tender details", list(options), index=None,
        format_func=lambda key: f"{options[key]['tender_id']} · {options[key]['title'] or 'Untitled tender'}",
    )
    if selected is None:
        return
    tender = options[selected]
    st.subheader(tender["tender_id"])
    st.text(tender["title"] or "Untitled tender")
    st.text(tender["issuing_organization"] or "Issuing organization unspecified")
    st.text(f"Submission deadline: {tender['submission_deadline'] or 'Not recorded'}")
    st.subheader("Linked documents")
    documents = database.list_documents(tender_id=selected)
    if documents:
        st.dataframe([
            {"Document": row["original_filename"], "Classification": row["document_type"], "Uploaded (UTC)": row["uploaded_at"]}
            for row in documents
        ], hide_index=True, alt="Documents linked to the selected tender")
    else:
        st.info("No documents linked to this tender.")
    st.subheader("Amendment history")
    show_amendment_history(database, selected)
    st.subheader("Checklist")
    show_checklist(database, tender_id=selected)


def show_alerts(database: TenderDatabase) -> None:
    st.header("Alerts")
    _, unread = database.navigation_counts()
    st.metric("Unread alerts", unread)
    if st.button("Mark all as read", disabled=not unread):
        database.mark_alerts_read()
        st.rerun()
    unread_only = st.checkbox("Unread only")
    tenders = {row["id"]: row["tender_id"] for row in database.list_tenders()}
    tender_id = st.selectbox("Filter by tender", list(tenders), index=None, format_func=tenders.__getitem__)
    alerts = database.list_alerts(tender_id=tender_id, unread_only=unread_only)
    if not alerts:
        st.info("No alerts match these filters.")
    for alert in alerts:
        severity = "High severity" if alert["severity"] == "high" else "Informational"
        read_state = "Read" if alert["is_read"] else "Unread"
        with st.expander(f"{alert['title']} · {alert['tender_code']} · {severity} · {read_state}"):
            st.text(alert["message"])
            st.text(f"Previous: {alert['previous_value']}")
            st.text(f"Revised: {alert['revised_value']}")
            st.text(f"{alert['original_filename']} · Page {alert['source_page']} · {alert['created_at']} UTC")
            st.text(alert["evidence_quote"])
            if st.button("Mark as read", key=f"read_alert_{alert['id']}", disabled=bool(alert["is_read"])):
                database.mark_alerts_read(alert_id=alert["id"])
                st.rerun()


def _show_task(database: TenderDatabase, task: sqlite3.Row) -> None:
    status = "Superseded" if task["superseded_at"] else TASK_LABELS[task["status"]]
    with st.expander(f"{task['title']} · {status} · Task {task['id']}"):
        st.text(task["description"])
        st.text(f"Due date: {task['due_date'] or 'Not set'}")
        if task["source_page"] is not None:
            st.text(f"Amendment {task['amendment_id']} · {task['original_filename']} · Page {task['source_page']}")
        if task["evidence_quote"]:
            st.text(task["evidence_quote"])
        if task["superseded_at"]:
            st.info(f"Superseded by amendment {task['superseded_by_amendment_id']} on {task['superseded_at']} UTC.")
            return
        if task["completed_at"]:
            st.text(f"Completed: {task['completed_at']} UTC")
        if task["status"] == "completed" and task["newer_deadline"]:
            st.caption("A newer deadline has its own checklist. This completed task is retained for reference.")
            return
        with st.form(f"checklist_task_{task['id']}"):
            status_options = list(TASK_LABELS)
            selected = st.selectbox("Task status", status_options, index=status_options.index(task["status"]),
                                    format_func=TASK_LABELS.__getitem__)
            due = st.date_input("Due date (optional)", value=date.fromisoformat(task["due_date"]) if task["due_date"] else None)
            if st.form_submit_button("Save task"):
                try:
                    database.update_checklist_task(task["id"], status=selected, due_date=due)
                except ValueError as error:
                    st.error(str(error))
                else:
                    st.rerun()


def show_checklist(database: TenderDatabase, *, tender_id: int | None = None) -> None:
    if tender_id is None:
        st.header("Checklist")
    labels = {**TASK_LABELS, "superseded": "Superseded"}
    selection = st.multiselect(
        "Filter by checklist status", list(labels), default=list(labels), format_func=labels.__getitem__,
        key=f"checklist_filter_{tender_id or 'all'}",
    )
    tasks = [
        task for task in database.list_checklist(tender_id=tender_id)
        if ("superseded" if task["superseded_at"] else task["status"]) in selection
    ]
    if not tasks:
        st.info("No checklist tasks match these filters.")
    for tender_code, items in groupby(tasks, key=lambda task: task["tender_code"]):
        if tender_id is None:
            st.subheader(tender_code)
        for task in items:
            _show_task(database, task)
