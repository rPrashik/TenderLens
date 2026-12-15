"""Persistence for immutable eligibility extraction runs."""

import json
from typing import TYPE_CHECKING

from eligibility import Result

if TYPE_CHECKING:
    from database import TenderDatabase


SCHEMA = """
CREATE TABLE IF NOT EXISTS eligibility_runs (
    id INTEGER PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    tender_id INTEGER NOT NULL REFERENCES tenders(id),
    document_id INTEGER NOT NULL REFERENCES documents(id),
    analysis_id INTEGER NOT NULL,
    model_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('complete','partial','failed')),
    summary TEXT NOT NULL CHECK (json_valid(summary)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (analysis_id, document_id) REFERENCES analyses(id, document_id),
    FOREIGN KEY (document_id, tender_id) REFERENCES documents(id, tender_id)
);
CREATE TABLE IF NOT EXISTS eligibility_criteria (
    run_id INTEGER NOT NULL REFERENCES eligibility_runs(id),
    criterion_id TEXT NOT NULL,
    category TEXT NOT NULL,
    verification_status TEXT NOT NULL CHECK (verification_status IN ('verified','manual_review')),
    result TEXT NOT NULL CHECK (json_valid(result)),
    PRIMARY KEY (run_id, criterion_id)
);
CREATE INDEX IF NOT EXISTS eligibility_runs_tender ON eligibility_runs(tender_id, id);
CREATE INDEX IF NOT EXISTS eligibility_criteria_filters ON eligibility_criteria(run_id, category, verification_status);
"""


def source_analysis(database: "TenderDatabase", document_id: int):
    document = database.get_document(document_id)
    if not document or document["document_type"] != "tender" or not document["tender_id"] or not document["latest_analysis_id"]:
        raise ValueError("Register or link an analyzed original tender before extracting eligibility.")
    return document


def save_run(database: "TenderDatabase", document, request_id: str, model: str, result: Result) -> int:
    summary = result.model_dump_json(exclude={"criteria"})
    with database.connect(write=True) as connection:
        row = connection.execute(
            """INSERT INTO eligibility_runs(request_id,tender_id,document_id,analysis_id,model_name,status,summary)
               VALUES (?,?,?,?,?,?,?) ON CONFLICT(request_id) DO NOTHING RETURNING id""",
            (request_id, document["tender_id"], document["id"], document["latest_analysis_id"], model, result.status, summary),
        ).fetchone()
        if not row:
            return connection.execute("SELECT id FROM eligibility_runs WHERE request_id=?", (request_id,)).fetchone()[0]
        run_id = row[0]
        connection.executemany(
            "INSERT INTO eligibility_criteria VALUES (?,?,?,?,?)",
            [(run_id, item.criterion_id, item.category, item.verification_status, item.model_dump_json())
             for item in result.criteria],
        )
        return run_id


def list_runs(database: "TenderDatabase", tender_id: int) -> list[dict]:
    with database.connect() as connection:
        rows = connection.execute(
            """SELECT r.*,d.original_filename FROM eligibility_runs r JOIN documents d ON d.id=r.document_id
               WHERE r.tender_id=? ORDER BY r.id DESC""", (tender_id,),
        ).fetchall()
    return [{**{key: row[key] for key in row.keys() if key not in {"request_id", "summary"}},
             **json.loads(row["summary"])} for row in rows]


def list_criteria(database: "TenderDatabase", tender_id: int, run_id: int, category=None, verification=None) -> list[dict]:
    with database.connect() as connection:
        rows = connection.execute(
            """SELECT c.result FROM eligibility_criteria c JOIN eligibility_runs r ON r.id=c.run_id
               WHERE r.tender_id=? AND r.id=? AND (? IS NULL OR c.category=?)
                 AND (? IS NULL OR c.verification_status=?) ORDER BY c.criterion_id""",
            (tender_id, run_id, category, category, verification, verification),
        ).fetchall()
    return [json.loads(row[0]) for row in rows]
