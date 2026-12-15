"""Transactional extraction, evidence review, snapshots, and preparation tasks."""

from contextlib import nullcontext
from hashlib import sha256
import json

from assessment_store import canonical
from company_store import CompanyStore
from document_requirements import canonical_keys
from document_readiness import VERSION, evaluate, suggested, task_specs


SCHEMA = """
CREATE TABLE IF NOT EXISTS requirement_runs (
    id INTEGER PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    tender_id INTEGER NOT NULL REFERENCES tenders(id),
    document_id INTEGER NOT NULL REFERENCES documents(id),
    analysis_id INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('complete', 'partial')),
    diagnostics TEXT NOT NULL CHECK(json_valid(diagnostics)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(analysis_id, document_id) REFERENCES analyses(id, document_id),
    FOREIGN KEY(document_id, tender_id) REFERENCES documents(id, tender_id)
);
CREATE INDEX IF NOT EXISTS requirement_runs_by_tender ON requirement_runs(tender_id, id DESC);
CREATE TABLE IF NOT EXISTS document_requirements (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES requirement_runs(id),
    semantic_key TEXT NOT NULL,
    payload TEXT NOT NULL CHECK(json_valid(payload)),
    UNIQUE(run_id, semantic_key)
);
CREATE TABLE IF NOT EXISTS requirement_decisions (
    id INTEGER PRIMARY KEY,
    tender_id INTEGER NOT NULL REFERENCES tenders(id),
    requirement_id INTEGER NOT NULL REFERENCES document_requirements(id),
    semantic_key TEXT NOT NULL,
    evidence_id INTEGER REFERENCES company_evidence(id),
    action TEXT NOT NULL CHECK(action IN ('linked', 'removed', 'reviewed')),
    payload TEXT NOT NULL CHECK(json_valid(payload)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK((action = 'reviewed') = (evidence_id IS NULL))
);
CREATE INDEX IF NOT EXISTS requirement_decisions_context ON requirement_decisions(tender_id, semantic_key, evidence_id, id);
CREATE TABLE IF NOT EXISTS readiness_runs (
    id INTEGER PRIMARY KEY,
    tender_id INTEGER NOT NULL REFERENCES tenders(id),
    requirement_run_id INTEGER NOT NULL REFERENCES requirement_runs(id),
    request_id TEXT NOT NULL UNIQUE,
    fingerprint TEXT NOT NULL,
    snapshot TEXT NOT NULL CHECK(json_valid(snapshot)),
    summary TEXT NOT NULL CHECK(json_valid(summary)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS readiness_runs_by_tender ON readiness_runs(tender_id, id DESC);
CREATE INDEX IF NOT EXISTS readiness_runs_input ON readiness_runs(requirement_run_id, fingerprint);
CREATE TABLE IF NOT EXISTS readiness_results (
    run_id INTEGER NOT NULL REFERENCES readiness_runs(id),
    requirement_id INTEGER NOT NULL REFERENCES document_requirements(id),
    result TEXT NOT NULL CHECK(json_valid(result)),
    PRIMARY KEY(run_id, requirement_id)
);
CREATE TABLE IF NOT EXISTS readiness_requests (
    request_id TEXT PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES readiness_runs(id)
);
CREATE TABLE IF NOT EXISTS requirement_tasks (
    task_id INTEGER PRIMARY KEY REFERENCES checklist_tasks(id),
    requirement_id INTEGER NOT NULL REFERENCES document_requirements(id),
    readiness_run_id INTEGER NOT NULL REFERENCES readiness_runs(id),
    action_key TEXT NOT NULL,
    source_page INTEGER,
    evidence_quote TEXT,
    evidence_ids TEXT NOT NULL CHECK(json_valid(evidence_ids))
);
CREATE INDEX IF NOT EXISTS requirement_tasks_by_requirement ON requirement_tasks(requirement_id, task_id);
"""
TRIGGERS = tuple(
    f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()} BEFORE {operation} ON {table}
        BEGIN SELECT RAISE(ABORT, 'Document readiness history is immutable'); END"""
    for table in ("requirement_runs", "document_requirements", "requirement_decisions", "readiness_runs", "readiness_results")
    for operation in ("UPDATE", "DELETE")
)


class ReadinessMissing(ValueError):
    pass


class ReadinessConflict(ValueError):
    pass


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def save_extraction(database, source, request_id, output):
    with database.connect(write=True) as connection:
        prior = connection.execute("SELECT id FROM requirement_runs WHERE request_id = ?", (request_id,)).fetchone()
        if prior:
            return prior["id"]
        cursor = connection.execute(
            """INSERT INTO requirement_runs(request_id,tender_id,document_id,analysis_id,status,diagnostics) VALUES (?,?,?,?,?,?)""",
            (request_id, source["tender_id"], source["id"], source["latest_analysis_id"], output["status"],
             canonical({key: value for key, value in output.items() if key != "requirements"})),
        )
        run_id = cursor.lastrowid
        connection.executemany("INSERT INTO document_requirements(run_id,semantic_key,payload) VALUES (?,?,?)", [
            (run_id, row["semantic_key"], canonical(row)) for row in output["requirements"]
        ])
        return run_id


def source_run(connection, tender_id, run_id):
    row = connection.execute(
        """SELECT r.*, d.original_filename, d.document_type, d.tender_id AS linked_tender, d.sha256,
                  a.extraction_json, t.submission_deadline
           FROM requirement_runs r JOIN tenders t ON t.id = r.tender_id JOIN documents d ON d.id = r.document_id
           JOIN analyses a ON a.id = r.analysis_id WHERE r.tender_id = ? AND r.id = ?""", (tender_id, run_id),
    ).fetchone()
    if row is None:
        raise ReadinessMissing("Document requirement extraction not found for this tender.")
    if row["document_type"] != "tender" or row["linked_tender"] != tender_id:
        raise ReadinessConflict("The extraction source must remain a linked original tender.")
    return row


def requirements(connection, run_id):
    return [json.loads(row["payload"]) | {"id": row["id"]} for row in connection.execute(
        "SELECT * FROM document_requirements WHERE run_id=? ORDER BY id", (run_id,),
    )]


def extraction_list(database, tender_id):
    with database.connect() as connection:
        return [dict(row) | {"diagnostics": json.loads(row["diagnostics"])} for row in connection.execute(
            """SELECT r.id,r.document_id,r.status,r.diagnostics,r.created_at,d.original_filename FROM requirement_runs r
               JOIN documents d ON d.id=r.document_id WHERE r.tender_id=? AND r.request_id NOT LIKE 'amendment-anchor:%'
               ORDER BY r.id DESC""", (tender_id,),
        )]


def extraction(database, tender_id, run_id):
    with database.connect() as connection:
        row = source_run(connection, tender_id, run_id)
        return {key: row[key] for key in ("id","tender_id","document_id","status","created_at","original_filename")} | {
            "diagnostics": json.loads(row["diagnostics"]), "requirements": inputs(connection, tender_id, run_id)["requirements"],
        }


def inputs(connection, tender_id, extraction_id):
    from amendment_impact import apply_overlay, input_versions, latest_run

    source = source_run(connection, tender_id, extraction_id)
    items = requirements(connection, extraction_id)
    versions = input_versions(connection, tender_id, "documents")
    items, unresolved = apply_overlay(items, versions, "documents")
    by_key = {item["semantic_key"]: item["id"] for item in items}
    facts = []
    for row in connection.execute("SELECT * FROM company_facts WHERE archived_at IS NULL ORDER BY id"):
        fact = CompanyStore.public_fact(row)
        fact["data"].pop("validity", None)
        facts.append(fact)
    evidence = {row["id"]: dict(row) | {"fact_ids": []} for row in connection.execute(
        "SELECT * FROM company_evidence WHERE archived_at IS NULL ORDER BY id",
    )}
    for row in connection.execute("""SELECT l.document_id,l.fact_id FROM company_evidence_links l
                                   JOIN company_facts f ON f.id=l.fact_id
                                   WHERE l.archived_at IS NULL AND f.archived_at IS NULL ORDER BY l.id"""):
        if row["document_id"] in evidence:
            evidence[row["document_id"]]["fact_ids"].append(row["fact_id"])
    decisions, reviews = {}, {}
    for row in connection.execute(
        "SELECT * FROM requirement_decisions WHERE tender_id=? ORDER BY id", (tender_id,),
    ):
        requirement_id = by_key.get(row["semantic_key"])
        if requirement_id is None:
            continue
        if row["evidence_id"] is None:
            reviews[str(requirement_id)] = json.loads(row["payload"])
        else:
            decisions.setdefault(str(requirement_id), {})[row["evidence_id"]] = {
                "action": row["action"], "payload": json.loads(row["payload"]), "decision_id": row["id"],
            }
    latest = latest_run(connection, tender_id, "documents")
    latest_analysis = connection.execute(
        "SELECT max(id) FROM analyses WHERE document_id=? AND (review_required=0 OR accepted_at IS NOT NULL)", (source["document_id"],),
    ).fetchone()[0]
    result = {"requirements": items, "coverage": "partial" if unresolved else source["status"], "facts": facts, "evidence": list(evidence.values()),
            "decisions": decisions, "reviews": reviews, "deadline": source["submission_deadline"],
            "analysis": json.loads(source["extraction_json"]), "document_id": source["document_id"],
            "filename": source["original_filename"], "sha256": source["sha256"], "latest_extraction": latest,
            "latest_analysis": latest_analysis, "engine_version": VERSION}
    if versions:
        result["requirement_versions"] = versions
    return result


def get_requirement(connection, tender_id, identifier):
    row = connection.execute(
        """SELECT q.*,r.document_id,r.tender_id FROM document_requirements q JOIN requirement_runs r ON r.id=q.run_id
           WHERE q.id=? AND r.tender_id=?""", (identifier, tender_id),
    ).fetchone()
    if row is None:
        raise ReadinessMissing("Document requirement not found for this tender.")
    return row


def details(database, tender_id, identifier):
    with database.connect() as connection:
        row = get_requirement(connection, tender_id, identifier)
        item = json.loads(row["payload"]) | {"id": identifier}
        sample = inputs(connection, tender_id, row["run_id"])
        item = next((value for value in sample["requirements"] if value["id"] == identifier), item)
        history = [dict(event) | {"payload": json.loads(event["payload"])} for event in connection.execute(
            "SELECT * FROM requirement_decisions WHERE tender_id=? AND semantic_key=? ORDER BY id DESC",
            (tender_id, item["semantic_key"]),
        )]
        matches = list(suggested(item, sample["evidence"], sample["decisions"].get(str(identifier), {})))
        tasks = [dict(task) for task in connection.execute(
            """SELECT c.id,c.title,c.status,c.due_date,rt.evidence_ids FROM requirement_tasks rt JOIN checklist_tasks c ON c.id=rt.task_id
               JOIN document_requirements q ON q.id=rt.requirement_id WHERE q.semantic_key=? AND c.tender_id=? ORDER BY c.id""",
            (row["semantic_key"], tender_id),
        )]
        latest = connection.execute(
            """SELECT r.result,r.run_id FROM readiness_results r JOIN readiness_runs a ON a.id=r.run_id
               JOIN document_requirements q ON q.id=r.requirement_id
               WHERE a.tender_id=? AND r.requirement_id=? ORDER BY a.id DESC LIMIT 1""", (tender_id, identifier),
        ).fetchone()
        can_complete = False
        if latest and json.loads(latest["result"])["status"] in {"ready", "not_applicable"}:
            latest_run = connection.execute(
                "SELECT * FROM readiness_runs WHERE tender_id=? ORDER BY id DESC LIMIT 1", (tender_id,),
            ).fetchone()
            can_complete = latest_run["id"] == latest["run_id"] and not outdated(connection, latest_run)
        return item | {"document_id": row["document_id"], "suggestions": matches, "decisions": history,
                       "tasks": [task | {"can_complete": can_complete and task["status"] != "completed"} for task in tasks]}


def decide(database, tender_id, identifier, action, evidence_id, body):
    with database.connect(write=True) as connection:
        row = get_requirement(connection, tender_id, identifier)
        item = next((value for value in inputs(connection, tender_id, row["run_id"])["requirements"] if value["id"] == identifier), None)
        if item is None:
            raise ReadinessConflict("This requirement was withdrawn or needs to be mapped again.")
        if action == "reviewed" and item["stage"] == "post_award":
            raise ReadinessConflict("Post-award obligations are outside submission readiness.")
        if action == "reviewed" and body.get("alternative_mode") and item.get("alternative_mode") != "unresolved":
            raise ValueError("Only unresolved evidence groups can be assigned a document relationship.")
        if evidence_id is not None:
            doc = connection.execute("SELECT * FROM company_evidence WHERE id=?", (evidence_id,)).fetchone()
            if doc is None:
                raise ReadinessMissing("Company evidence not found.")
            if action == "linked":
                if doc["archived_at"]:
                    raise ReadinessConflict("Archived evidence cannot be linked.")
                if body.get("option") not in item["alternatives"]:
                    raise ValueError("Select an acceptable evidence option for this requirement.")
                if body["option"] not in canonical_keys(doc["category"]) and not body.get("note"):
                    raise ValueError("Explain how this PDF satisfies the selected evidence option.")
                if body.get("source_page") and body["source_page"] > doc["page_count"]:
                    raise ValueError("The source page is outside the company PDF.")
        previous = connection.execute(
            """SELECT id,action,payload FROM requirement_decisions WHERE tender_id=? AND semantic_key=? AND evidence_id IS ?
               ORDER BY id DESC LIMIT 1""", (tender_id, item["semantic_key"], evidence_id),
        ).fetchone()
        serialized = canonical(body)
        if previous and previous["action"] == action and previous["payload"] == serialized:
            return previous["id"]
        cursor = connection.execute(
            """INSERT INTO requirement_decisions(tender_id,requirement_id,semantic_key,evidence_id,action,payload) VALUES (?,?,?,?,?,?)""",
            (tender_id, identifier, item["semantic_key"], evidence_id, action, serialized),
        )
        return cursor.lastrowid


def readiness_start(database, tender_id, extraction_id, request_id, force=False, *, transaction=None):
    with (nullcontext(transaction) if transaction is not None else database.connect(write=True)) as connection:
        existing = connection.execute(
            "SELECT r.* FROM readiness_requests k JOIN readiness_runs r ON r.id=k.run_id WHERE k.request_id=?", (request_id,),
        ).fetchone()
        if existing:
            if (existing["tender_id"], existing["requirement_run_id"]) != (tender_id, extraction_id):
                raise ReadinessConflict("This request identifier belongs to a different readiness assessment.")
            return existing["id"]
        sample = inputs(connection, tender_id, extraction_id)
        fingerprint = digest(sample)
        previous = None if force else connection.execute(
            "SELECT id FROM readiness_runs WHERE requirement_run_id=? AND fingerprint=? ORDER BY id DESC LIMIT 1",
            (extraction_id, fingerprint),
        ).fetchone()
        if previous:
            run_id = previous["id"]
        else:
            summary, rows = evaluate(sample)
            cursor = connection.execute(
                """INSERT INTO readiness_runs(tender_id,requirement_run_id,request_id,fingerprint,snapshot,summary) VALUES (?,?,?,?,?,?)""",
                (tender_id, extraction_id, request_id, fingerprint, canonical(sample), canonical(summary)),
            )
            run_id = cursor.lastrowid
            connection.executemany("INSERT INTO readiness_results VALUES (?,?,?)", [
                (run_id, row["requirement_id"], canonical(row)) for row in rows
            ])
        connection.execute("INSERT INTO readiness_requests VALUES (?,?)", (request_id, run_id))
        return run_id


def run_row(connection, tender_id, run_id):
    row = connection.execute("SELECT * FROM readiness_runs WHERE tender_id=? AND id=?", (tender_id, run_id)).fetchone()
    if row is None:
        raise ReadinessMissing("Readiness assessment not found for this tender.")
    return row


def summary_row(row):
    return {key: row[key] for key in ("id", "tender_id", "requirement_run_id", "created_at")} | json.loads(row["summary"])


def outdated(connection, row):
    try:
        return row["fingerprint"] != digest(inputs(connection, row["tender_id"], row["requirement_run_id"]))
    except (ReadinessMissing, ReadinessConflict):
        return True


def readiness_history(database, tender_id):
    with database.connect() as connection:
        return [summary_row(row) for row in connection.execute("SELECT * FROM readiness_runs WHERE tender_id=? ORDER BY id DESC", (tender_id,))]


def readiness_run(database, tender_id, run_id):
    with database.connect() as connection:
        connection.execute("BEGIN")
        row = run_row(connection, tender_id, run_id)
        sample = json.loads(row["snapshot"])
        return summary_row(row) | {"results": [json.loads(item[0]) for item in connection.execute(
            "SELECT result FROM readiness_results WHERE run_id=? ORDER BY requirement_id", (run_id,),
        )], "outdated": outdated(connection, row), "document_id": sample["document_id"], "filename": sample["filename"],
            "requirement_versions": sample.get("requirement_versions", [])}


def generate_tasks(database, tender_id, run_id, requirement_id=None):
    with database.connect(write=True) as connection:
        run = run_row(connection, tender_id, run_id)
        if outdated(connection, run):
            raise ReadinessConflict("Check readiness again before generating preparation tasks.")
        rows = [json.loads(record[0]) for record in connection.execute(
            "SELECT result FROM readiness_results WHERE run_id=? AND (? IS NULL OR requirement_id=?)",
            (run_id, requirement_id, requirement_id),
        )]
        if requirement_id is not None and not rows:
            raise ReadinessMissing("This assessment does not contain the selected requirement.")
        created = 0
        task_ids = []
        for row in rows:
            item = row["requirement"]
            quote = item["citations"][0] if item["citations"] else {}
            for action, title in task_specs(row):
                key = digest(["submission-document", tender_id, item["semantic_key"], action])
                task = connection.execute(
                    """INSERT INTO checklist_tasks(tender_id,task_type,title,description,deduplication_key)
                       VALUES (?,'prepare_document',?,?,?) ON CONFLICT(deduplication_key) DO NOTHING RETURNING id""",
                    (tender_id, title, row["explanation"] + (" " + " ".join(row["issues"]) if row["issues"] else ""), key),
                ).fetchone()
                if task:
                    created += 1
                    connection.execute("INSERT INTO requirement_tasks VALUES (?,?,?,?,?,?,?)",
                                       (task["id"], item["id"], run_id, action, quote.get("page"), quote.get("quote"),
                                        canonical(sorted({match["id"] for match in row["matches"]}))))
                else:
                    task = connection.execute("SELECT id FROM checklist_tasks WHERE deduplication_key=?", (key,)).fetchone()
                task_ids.append(task["id"])
        return {"created": created, "task_ids": task_ids}


def indicators(database):
    with database.connect() as connection:
        rows = connection.execute(
            """SELECT r.*, (SELECT count(*) FROM checklist_tasks c JOIN requirement_tasks rt ON rt.task_id=c.id
                            WHERE c.tender_id=r.tender_id AND c.status <> 'completed') AS pending_tasks
               FROM readiness_runs r WHERE r.id=(SELECT max(id) FROM readiness_runs WHERE tender_id=r.tender_id)""",
        )
        return {row["tender_id"]: {
            "percentage": None if stale else value["percentage"], "provisional": stale or value["provisional"],
            "outdated": stale,
            "missing_mandatory": value["missing_mandatory"], "expired": value["counts"]["expired"],
            "pending_tasks": row["pending_tasks"],
        } for row in rows if (value := json.loads(row["summary"])) for stale in [outdated(connection, row)]}
