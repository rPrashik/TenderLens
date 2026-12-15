from datetime import datetime, timezone
import json
from typing import Annotated

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException

from amendment_comparison import normalize_deadline
from database import compare_candidate
from field_normalization import canonical_field
from llm_extractor import LOCAL_HOST, MODEL
from tender_api.models import (
    AlertRow, AmendmentRow, DashboardResult, DecisionForm, Health, HistoryRow, Identifier, Mutation,
    TaskForm, TaskRow, TenderForm, TenderRow,
)
from tender_api.services import Services, services
from tender_workflow import deadline_clock


Context = Annotated[Services, Depends(services)]
tenders = APIRouter(prefix="/tenders", tags=["Tenders"])
dashboard = APIRouter(prefix="/dashboard", tags=["Dashboard"])
amendments = APIRouter(prefix="/amendments", tags=["Amendments"])
checklist = APIRouter(prefix="/checklist", tags=["Checklist"])
alerts = APIRouter(prefix="/alerts", tags=["Alerts"])
history = APIRouter(prefix="/history", tags=["History"])
health = APIRouter(prefix="/health", tags=["Health"])


def tender_rows(context: Services) -> list[dict]:
    from readiness_store import indicators

    now = datetime.now(timezone.utc)
    output = []
    document_readiness = indicators(context.database)
    for row in context.database.list_watchlist():
        value = row["submission_deadline"]
        deadline = normalize_deadline(value)
        remaining, upcoming = deadline_clock(value, now)
        output.append({**dict(row), "remaining": remaining, "upcoming": upcoming,
                       "document_readiness": document_readiness.get(row["id"]),
                       "deadline_sort": deadline.isoformat() if deadline else None,
                       "expired": remaining.startswith("Expired")})
    return output


def candidate(row, proposal=None) -> dict:
    comparison = compare_candidate(row)
    issues = [
        issue
        for item in json.loads(row["extraction_json"]).get("unverified_changes", [])
        if all(item["change"].get(key) == row[key] for key in ("field_name", "previous_value", "revised_value", "source_page"))
        for issue in item["issues"]
    ]
    previous, revised = normalize_deadline(row["previous_value"]), normalize_deadline(row["revised_value"])
    shift = (revised - previous).total_seconds() if type(previous) is type(revised) and previous is not None and (
        not isinstance(previous, datetime) or (previous.tzinfo is None) == (revised.tzinfo is None)
    ) else None
    return {**{key: row[key] for key in row.keys() if key not in {"extraction_json", "applied_transitions"}},
            "canonical_field": row["canonical_field"] or canonical_field(row["field_name"]),
            "outcome": proposal["outcome"] if proposal else comparison.outcome,
            "reason": proposal["reason"] if proposal else comparison.reason, "issues": issues, "shift_seconds": shift}


def requirement_plan(connection, row):
    from amendment_impact import plan
    from requirement_amendments import parse

    if not canonical_field(row["field_name"]) and parse(row["evidence_quote"]):
        return plan(connection, row)
    return None


@tenders.get("", response_model=list[TenderRow])
def list_tenders(context: Context) -> list[dict]:
    return tender_rows(context)


@tenders.post("", status_code=201, response_model=Identifier)
def register_tender(form: TenderForm, context: Context) -> Identifier:
    return Identifier(id=context.database.register_tender(**form.model_dump()))


@tenders.get("/{tender_id}", response_model=TenderRow)
def tender_detail(tender_id: int, context: Context) -> dict:
    row = next((item for item in tender_rows(context) if item["id"] == tender_id), None)
    if row is None:
        raise HTTPException(404, "Tender not found.")
    return row


@dashboard.get("", response_model=DashboardResult)
def dashboard_summary(context: Context) -> dict:
    db = context.database
    rows = tender_rows(context)
    pending = [candidate(row) for row in db.list_pending_amendments()]
    tasks = db.list_checklist()
    notices = db.list_alerts()
    recent = [
        {"label": "Tender registered", "detail": row["tender_id"], "at": row["created_at"], "path": f"/tenders/{row['id']}"}
        for row in rows
    ]
    recent.extend(
        {"label": "Document analyzed", "detail": row["original_filename"], "at": row["analyzed_at"],
         "path": f"/analyze/{row['document_id']}"}
        for row in db.list_recent_analyses()
    )
    recent.extend(
        {"label": f"Amendment {row['action']}", "detail": row["registered_tender_id"] or row["original_filename"],
         "at": row["action_timestamp"], "path": f"/history#{row['id']}"}
        for row in db.list_amendment_history()
    )
    recent.extend(
        {"label": "Checklist task completed", "detail": row["title"], "at": row["completed_at"], "path": "/checklist?filter=completed"}
        for row in tasks if row["completed_at"]
    )
    open_tasks = [row for row in tasks if row["status"] != "completed" and not row["superseded_at"]]
    today = datetime.now().astimezone().date().isoformat()
    upcoming = sorted((row for row in rows if row["upcoming"]), key=lambda row: row["deadline_sort"])
    return {
        "active": sum(not row["expired"] for row in rows), "pending": len(pending), "upcoming_count": len(upcoming),
        "open_tasks": len(open_tasks), "unread": sum(not row["is_read"] for row in notices),
        "ready": sum(row["outcome"] == "ready_to_apply" for row in pending),
        "conflicts": sum(row["outcome"] == "conflict" for row in pending),
        "shortened": sum(row["alert_type"] == "deadline_shortened" and not row["is_read"] for row in notices),
        "overdue": sum(bool(row["due_date"] and row["due_date"] < today) for row in open_tasks),
        "tenders": rows, "upcoming": upcoming[:8], "recent": sorted(recent, key=lambda row: row["at"], reverse=True)[:8],
    }


@amendments.get("", response_model=list[AmendmentRow])
def pending_amendments(context: Context, tender_id: int | None = None) -> list[dict]:
    rows = context.database.list_pending_amendments()
    with context.database.connect() as connection:
        return [candidate(row, requirement_plan(connection, row)) for row in rows
                if tender_id is None or row["tender_id"] == tender_id]


@amendments.get("/{amendment_id}", response_model=AmendmentRow)
def amendment_detail(amendment_id: int, context: Context) -> dict:
    with context.database.connect() as connection:
        row = context.database._get_amendment(connection, amendment_id)
        return candidate(row, requirement_plan(connection, row))


@amendments.post("/{amendment_id}/decision", response_model=Mutation)
def amendment_decision(amendment_id: int, form: DecisionForm, context: Context, background: BackgroundTasks) -> Mutation:
    from amendment_reassessment import process

    db = context.database
    changed = db.apply_amendment(amendment_id, form.preview_token) if form.action == "apply" else db.reject_amendment(amendment_id, form.reason)
    if changed and form.action == "apply":
        background.add_task(process, db, amendment_id)
    return Mutation(changed=changed)


@checklist.get("", response_model=list[TaskRow])
def tasks(context: Context, tender_id: int | None = None) -> list[dict]:
    return [dict(row) for row in context.database.list_checklist(tender_id=tender_id)]


@checklist.patch("/{task_id}", response_model=Mutation)
def update_task(task_id: int, form: TaskForm, context: Context) -> Mutation:
    context.database.update_checklist_task(task_id, **form.model_dump())
    return Mutation(changed=True)


@alerts.get("", response_model=list[AlertRow])
def list_alerts(context: Context, tender_id: int | None = None, unread_only: bool = False) -> list[dict]:
    return [dict(row) for row in context.database.list_alerts(tender_id=tender_id, unread_only=unread_only)]


@alerts.post("/read", response_model=Mutation)
def mark_all_read(context: Context) -> Mutation:
    return Mutation(changed=bool(context.database.mark_alerts_read()))


@alerts.post("/{alert_id}/read", response_model=Mutation)
def mark_read(alert_id: int, context: Context) -> Mutation:
    return Mutation(changed=bool(context.database.mark_alerts_read(alert_id=alert_id)))


@history.get("", response_model=list[HistoryRow])
def decisions(context: Context, tender_id: int | None = None) -> list[dict]:
    return [dict(row) for row in context.database.list_amendment_history(tender_id)]


@health.get("", response_model=Health)
def local_health() -> Health:
    try:
        with httpx.Client(timeout=1.5, trust_env=False) as client:
            result = client.get(f"{LOCAL_HOST}/api/tags")
            result.raise_for_status()
            ready = any(row.get("name") == MODEL for row in result.json().get("models", []))
            return Health(available=True, model_ready=ready, model=MODEL)
    except (httpx.HTTPError, ValueError):
        return Health(available=False, model_ready=False, model=MODEL)
