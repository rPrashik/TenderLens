"""Deterministic alerts and follow-up tasks for applied deadline changes."""

from datetime import datetime, timedelta
from hashlib import sha256
import json
import sqlite3

from amendment_comparison import normalize_deadline


WORKFLOW_SCHEMA = """
CREATE UNIQUE INDEX IF NOT EXISTS history_alert_reference ON amendment_history(id, amendment_id, tender_id);
CREATE UNIQUE INDEX IF NOT EXISTS amendment_task_reference ON amendments(id, tender_id);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY,
    tender_id INTEGER NOT NULL REFERENCES tenders(id),
    amendment_id INTEGER NOT NULL,
    history_id INTEGER NOT NULL,
    alert_type TEXT NOT NULL CHECK (alert_type IN ('deadline_extended', 'deadline_shortened')),
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('info', 'high')),
    source_page INTEGER NOT NULL CHECK (source_page > 0),
    evidence_quote TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    read_at TEXT,
    deduplication_key TEXT NOT NULL UNIQUE,
    UNIQUE (history_id, alert_type),
    CHECK (is_read = (read_at IS NOT NULL)),
    FOREIGN KEY (history_id, amendment_id, tender_id) REFERENCES amendment_history(id, amendment_id, tender_id)
);
CREATE TABLE IF NOT EXISTS checklist_tasks (
    id INTEGER PRIMARY KEY,
    tender_id INTEGER NOT NULL REFERENCES tenders(id),
    amendment_id INTEGER,
    task_type TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    due_date TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'in_progress', 'completed')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT,
    superseded_at TEXT,
    superseded_by_amendment_id INTEGER,
    deduplication_key TEXT NOT NULL UNIQUE,
    UNIQUE (amendment_id, task_type),
    CHECK ((status = 'completed') = (completed_at IS NOT NULL)),
    CHECK ((superseded_at IS NULL) = (superseded_by_amendment_id IS NULL)),
    CHECK (superseded_at IS NULL OR status != 'completed'),
    FOREIGN KEY (amendment_id, tender_id) REFERENCES amendments(id, tender_id),
    FOREIGN KEY (superseded_by_amendment_id, tender_id) REFERENCES amendments(id, tender_id)
);
CREATE INDEX IF NOT EXISTS alerts_by_tender_read ON alerts(tender_id, is_read);
CREATE INDEX IF NOT EXISTS alerts_by_read ON alerts(is_read);
CREATE INDEX IF NOT EXISTS tasks_by_tender_status ON checklist_tasks(tender_id, superseded_at, status);
"""

TASKS = (
    ("review_deadline", "Review revised submission deadline",
     "Check the revised deadline against the corrigendum and update the bid calendar."),
    ("reschedule_review", "Reschedule internal bid review",
     "Coordinate a new internal review slot based on the revised submission deadline."),
    ("confirm_submission", "Confirm revised submission arrangements",
     "Confirm responsibility, submission method, and readiness with the bid team."),
)


def _duration(delta: timedelta) -> str:
    delta = abs(delta)
    hours, seconds = divmod(delta.seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    seconds += delta.microseconds / 1_000_000
    parts = [
        f"{amount:g} {unit}{'' if amount == 1 else 's'}"
        for amount, unit in ((delta.days, "day"), (hours, "hour"), (minutes, "minute"), (seconds, "second"))
        if amount
    ]
    return ", ".join(parts) or "0 seconds"


def deadline_clock(value: str | None, now: datetime) -> tuple[str, bool]:
    """Return a reliable countdown only when the source supplies an offset."""
    if not value or not value.strip():
        return "Missing deadline", False
    deadline = normalize_deadline(value)
    if deadline is None:
        return "Unrecognized or ambiguous deadline", False
    if not isinstance(deadline, datetime):
        if deadline < (now - timedelta(days=1)).date():
            return "Expired · date only", False
        return "Date only · time unavailable", False
    if deadline.tzinfo is None:
        if deadline <= (now - timedelta(days=1)).replace(tzinfo=None):
            return "Expired · time zone unspecified", False
        return "Time zone unspecified", False
    remaining = deadline - now
    if remaining <= timedelta(0):
        return "Expired", False
    displayed = timedelta(seconds=max(1, int(remaining.total_seconds())))
    return f"{_duration(displayed)} remaining", remaining <= timedelta(days=30)


def record_deadline_followups(connection: sqlite3.Connection, candidate: sqlite3.Row, history_id: int) -> None:
    """Insert follow-ups using the caller's amendment transaction."""
    previous = normalize_deadline(candidate["current_value"])
    revised = normalize_deadline(candidate["revised_value"])
    if previous is None or revised is None:
        raise ValueError("An applied deadline change must have two valid deadlines.")
    change = revised - previous
    shortened = change < timedelta(0)
    title = "Deadline shortened" if shortened else "Deadline extended"
    alert_type = "deadline_shortened" if shortened else "deadline_extended"
    action = "Reprioritize submission work and confirm the bid team can meet the earlier deadline." if shortened else (
        "Update the bid calendar and reconfirm internal review and submission arrangements."
    )
    clock_note = "; local clock difference" if isinstance(previous, datetime) and previous.tzinfo is None else ""
    message = (
        f"{candidate['registered_tender_id']}: {candidate['current_value']} → {candidate['revised_value']} "
        f"({_duration(change)} {'earlier' if shortened else 'later'}{clock_note}). "
        f"Source: {candidate['original_filename']}, page {candidate['source_page']}. "
        f"Recommended action: {action}"
    )
    identity = (candidate["tender_id"], candidate["document_sha256"], "submission_deadline",
                previous.isoformat(), revised.isoformat())

    def key(kind: str) -> str:
        return sha256(json.dumps((*identity, kind)).encode("utf-8")).hexdigest()

    tender_id, amendment_id = candidate["tender_id"], candidate["id"]
    connection.execute(
        """INSERT INTO alerts (
               tender_id, amendment_id, history_id, alert_type, title, message,
               severity, source_page, evidence_quote, deduplication_key
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (tender_id, amendment_id, history_id, alert_type, title, message, "high" if shortened else "info",
         candidate["source_page"], candidate["evidence_quote"], key(alert_type)),
    )
    task_types = tuple(task_type for task_type, _, _ in TASKS)
    connection.execute(
        """UPDATE checklist_tasks SET superseded_at = CURRENT_TIMESTAMP,
                   superseded_by_amendment_id = ?, updated_at = CURRENT_TIMESTAMP
           WHERE tender_id = ? AND status != 'completed' AND superseded_at IS NULL
             AND task_type IN (?, ?, ?)""",
        (amendment_id, tender_id, *task_types),
    )
    connection.executemany(
        """INSERT INTO checklist_tasks (tender_id, amendment_id, task_type, title, description, deduplication_key)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [(tender_id, amendment_id, task_type, task_title, description, key(task_type))
         for task_type, task_title, description in TASKS],
    )
