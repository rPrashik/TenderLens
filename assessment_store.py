"""Transactional assessment snapshots, idempotency and freshness checks."""

from contextlib import nullcontext
from hashlib import sha256
import json

from assessment_engine import assess
from assessment_rules import VERSION
from company_store import CompanyStore


SCHEMA = """
CREATE TABLE IF NOT EXISTS assessment_runs (
    id INTEGER PRIMARY KEY,
    tender_id INTEGER NOT NULL REFERENCES tenders(id),
    eligibility_run_id INTEGER NOT NULL REFERENCES eligibility_runs(id),
    company_id INTEGER NOT NULL REFERENCES company_facts(id),
    request_id TEXT NOT NULL UNIQUE,
    fingerprint TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    overall TEXT NOT NULL,
    snapshot TEXT NOT NULL CHECK (json_valid(snapshot)),
    summary TEXT NOT NULL CHECK (json_valid(summary)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS assessments_by_tender ON assessment_runs(tender_id, id DESC);
CREATE INDEX IF NOT EXISTS assessments_by_input ON assessment_runs(tender_id, fingerprint, id DESC);
CREATE TABLE IF NOT EXISTS assessment_results (
    run_id INTEGER NOT NULL REFERENCES assessment_runs(id),
    criterion_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    result TEXT NOT NULL CHECK (json_valid(result)),
    PRIMARY KEY (run_id, criterion_id),
    UNIQUE (run_id, ordinal)
);
CREATE TABLE IF NOT EXISTS assessment_requests (
    request_id TEXT PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES assessment_runs(id)
);
"""
TRIGGERS = tuple(
    f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.casefold()}
        BEFORE {operation} ON {table}
        BEGIN SELECT RAISE(ABORT, 'Completed assessments are immutable'); END"""
    for table in ("assessment_runs", "assessment_results") for operation in ("UPDATE", "DELETE")
)


class AssessmentMissing(ValueError):
    pass


class AssessmentConflict(ValueError):
    pass


def require_tender(connection, tender_id):
    if connection.execute("SELECT id FROM tenders WHERE id = ?", (tender_id,)).fetchone() is None:
        raise AssessmentMissing("Tender not found.")


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def snapshot(connection, tender_id, extraction_id):
    tender = connection.execute(
        "SELECT id, tender_id, submission_deadline, registration_source FROM tenders WHERE id = ?", (tender_id,),
    ).fetchone()
    if tender is None:
        raise AssessmentMissing("Tender not found.")
    source = connection.execute(
        """SELECT r.*, a.extraction_json, d.original_filename, d.sha256, d.document_type
           FROM eligibility_runs r JOIN analyses a ON a.id = r.analysis_id AND a.document_id = r.document_id
           JOIN documents d ON d.id = r.document_id AND d.tender_id = r.tender_id
           WHERE r.id = ? AND r.tender_id = ?""", (extraction_id, tender_id),
    ).fetchone()
    if source is None:
        raise AssessmentMissing("Eligibility run not found for this tender.")
    if source["status"] == "failed" or source["document_type"] != "tender":
        raise AssessmentConflict("Choose a complete or partial extraction of a linked original tender.")
    rows = list(connection.execute("SELECT * FROM company_facts WHERE archived_at IS NULL ORDER BY id"))
    identity = next((row for row in rows if row["kind"] == "identity"), None)
    if identity is None:
        raise AssessmentConflict("Create a company profile before running an assessment.")
    company = []
    for row in rows:
        # Avoid clock-dependent validity calculations in historical inputs.
        item = CompanyStore.public_fact(row)
        item["data"].pop("validity", None)
        company.append(item)
    links = [dict(row) for row in connection.execute(
        """SELECT l.id, l.fact_id, l.document_id, l.source_page, l.note, d.original_filename,
                  d.sha256, d.category, d.issue_date, d.expiry_date, d.verification_status,
                  d.archived_at AS document_archived_at
           FROM company_evidence_links l JOIN company_evidence d ON d.id = l.document_id
           JOIN company_facts f ON f.id = l.fact_id
           WHERE l.archived_at IS NULL AND f.archived_at IS NULL ORDER BY l.id""",
    )]
    result = {
        "tender": dict(tender), "company_id": identity["id"], "facts": company, "links": links,
        "document_id": source["document_id"], "filename": source["original_filename"], "sha256": source["sha256"],
        "analysis_id": source["analysis_id"], "analysis": json.loads(source["extraction_json"]),
        "eligibility_run_id": extraction_id, "status": source["status"], "summary": json.loads(source["summary"]),
        "criteria": [json.loads(row["result"]) for row in connection.execute(
            "SELECT result FROM eligibility_criteria WHERE run_id = ? ORDER BY criterion_id", (extraction_id,),
        )],
        "latest_analysis": connection.execute(
            """SELECT max(id) FROM analyses WHERE document_id = ?
               AND (review_required = 0 OR accepted_at IS NOT NULL)""", (source["document_id"],),
        ).fetchone()[0],
        "latest_eligibility": connection.execute(
            "SELECT max(id) FROM eligibility_runs WHERE tender_id = ? AND status <> 'failed'", (tender_id,),
        ).fetchone()[0],
    }
    from amendment_impact import apply_overlay, input_versions

    versions = input_versions(connection, tender_id, "eligibility")
    if versions:
        result["requirement_versions"] = versions
        result["criteria"], unresolved = apply_overlay(result["criteria"], versions, "eligibility")
        if unresolved:
            result["status"] = "partial"
            diagnostics = result["summary"].setdefault("diagnostics", {})
            diagnostics.setdefault("unresolved_clause_ids", []).extend(f"amendment version {item}" for item in unresolved)
    return result


def start(database, tender_id, extraction_id, request_id, force=False, *, transaction=None):
    with (nullcontext(transaction) if transaction is not None else database.connect(write=True)) as connection:
        existing = connection.execute(
            """SELECT r.* FROM assessment_requests q JOIN assessment_runs r ON r.id = q.run_id WHERE q.request_id = ?""",
            (request_id,),
        ).fetchone()
        if existing:
            if (existing["tender_id"], existing["eligibility_run_id"]) != (tender_id, extraction_id):
                raise AssessmentConflict("This request ID already belongs to another assessment.")
            return existing["id"]
        data = snapshot(connection, tender_id, extraction_id)
        fingerprint = sha256(canonical(data | {"engine_version": VERSION}).encode()).hexdigest()
        if not force:
            existing = connection.execute(
                "SELECT id FROM assessment_runs WHERE tender_id = ? AND fingerprint = ? ORDER BY id DESC LIMIT 1",
                (tender_id, fingerprint),
            ).fetchone()
            if existing:
                connection.execute("INSERT INTO assessment_requests VALUES (?, ?)", (request_id, existing["id"]))
                return existing["id"]
        output = assess(data)
        items = output.pop("results")
        cursor = connection.execute(
            """INSERT INTO assessment_runs(tender_id, eligibility_run_id, company_id, request_id,
               fingerprint, engine_version, overall, snapshot, summary) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (tender_id, extraction_id, data["company_id"], request_id, fingerprint, VERSION,
             output["overall"], canonical(data), canonical(output)),
        )
        run_id = cursor.lastrowid
        connection.execute("INSERT INTO assessment_requests VALUES (?, ?)", (request_id, run_id))
        connection.executemany(
            "INSERT INTO assessment_results(run_id, criterion_id, ordinal, result) VALUES (?, ?, ?, ?)",
            [(run_id, item["criterion_id"], index, canonical(item)) for index, item in enumerate(items)],
        )
        return run_id


def freshness(connection, row, previous):
    try:
        current = snapshot(connection, row["tender_id"], row["eligibility_run_id"])
    except (AssessmentMissing, AssessmentConflict):
        return ["The original assessment inputs are no longer available as active records."]
    changes = []
    checks = (
        (("tender",), "The registered tender reference date or registration details changed."),
        (("analysis", "latest_analysis", "status", "summary", "criteria", "latest_eligibility", "sha256"),
         "The tender analysis or eligibility extraction changed."),
        (("facts", "links"), "Company facts or linked evidence changed."),
    )
    for keys, message in checks:
        if any(current[key] != previous[key] for key in keys):
            changes.append(message)
    if row["engine_version"] != VERSION:
        changes.append("The deterministic rule version changed.")
    if current.get("requirement_versions", []) != previous.get("requirement_versions", []):
        changes.append("An approved amendment changed the effective requirements or qualification date.")
    return changes


def get(database, tender_id, run_id=None):
    with database.connect() as connection:
        connection.execute("BEGIN")
        require_tender(connection, tender_id)
        row = connection.execute(
            """SELECT * FROM assessment_runs WHERE tender_id = ? AND (? IS NULL OR id = ?) ORDER BY id DESC LIMIT 1""",
            (tender_id, run_id, run_id),
        ).fetchone()
        if row is None:
            if run_id is None:
                return None
            raise AssessmentMissing("Assessment not found for this tender.")
        data = json.loads(row["snapshot"])
        changes = freshness(connection, row, data)
        results = [json.loads(item[0]) for item in connection.execute(
            "SELECT result FROM assessment_results WHERE run_id = ? ORDER BY ordinal", (row["id"],),
        )]
        return public_run(row) | {"results": results, "outdated": bool(changes), "freshness_reasons": changes,
                                  "requirement_versions": data.get("requirement_versions", []),
                                  "source_filename": data["filename"], "source_document_id": data["document_id"]}


def public_run(row):
    return {key: row[key] for key in ("id", "tender_id", "eligibility_run_id", "company_id", "engine_version", "created_at")} | json.loads(row["summary"])


def history(database, tender_id):
    with database.connect() as connection:
        require_tender(connection, tender_id)
        return [public_run(row) for row in connection.execute(
            "SELECT * FROM assessment_runs WHERE tender_id = ? ORDER BY id DESC", (tender_id,),
        )]


def criterion(database, tender_id, run_id, criterion_id):
    with database.connect() as connection:
        row = connection.execute(
            """SELECT r.result FROM assessment_results r JOIN assessment_runs a ON a.id = r.run_id
               WHERE a.tender_id = ? AND r.run_id = ? AND r.criterion_id = ?""", (tender_id, run_id, criterion_id),
        ).fetchone()
        if row is None:
            raise AssessmentMissing("Assessment criterion not found.")
        return json.loads(row[0])
