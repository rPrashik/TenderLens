"""Durable deterministic reassessment and follow-up after amendment approval."""

import json
import logging

from amendment_impact import describe, dumps
from requirement_amendments import key


class RetryConflict(ValueError):
    pass


def results(connection, table, run_id):
    if run_id is None:
        return []
    # The two table names come from this module only.
    return [json.loads(row[0]) for row in connection.execute(f"SELECT result FROM {table} WHERE run_id=?", (run_id,))]


def alert(connection, job, event, identity, name, before, after, action, high=False):
    connection.execute(
        """INSERT INTO reassessment_alerts(tender_id,amendment_id,reassessment_id,deduplication_key,alert_type,title,message,
           severity,previous_value,revised_value) VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(deduplication_key) DO NOTHING""",
        (job["tender_id"], job["amendment_id"], job["id"], key([job["tender_id"],job["amendment_id"],identity,event]),
         event, name, f"{name}. {action}", "high" if high else "info", before, after),
    )


def task(connection, job, identity, title, description):
    connection.execute(
        """INSERT INTO checklist_tasks(tender_id,amendment_id,task_type,title,description,deduplication_key)
           VALUES (?,?,?,?,?,?) ON CONFLICT(deduplication_key) DO NOTHING""",
        (job["tender_id"], job["amendment_id"], "reassess_" + key(identity)[:20], title, description,
         key(["reassessment", job["tender_id"], job["amendment_id"], identity])),
    )


def followups(connection, job, effects, readiness, readiness_id):
    from document_readiness import task_specs
    from readiness_store import digest

    affected = {"previously_met_now_not_met", "previously_not_met_now_met", "newly_required_evidence",
                "evidence_expired", "previously_ready_now_incomplete", "impact_requires_review", "additional_information_required"}
    by_id = {str(row["requirement_id"]): row for row in readiness}
    for event in effects:
        marker = event["impact"]
        if not event["mandatory"] or marker not in affected:
            continue
        identity = [event["domain"], event["requirement_id"]]
        name = event["name"]
        verb = {"previously_met_now_not_met": "Mandatory criterion now fails", "previously_not_met_now_met": "Mandatory criterion now passes",
                "newly_required_evidence": "New mandatory document", "evidence_expired": "Evidence expired under the revised cutoff",
                "previously_ready_now_incomplete": "Document evidence is now incomplete",
                "impact_requires_review": "Reassessment requires manual review",
                "additional_information_required": "Reassessment needs more information"}[marker]
        action = event["action"] or "Review the linked requirement and evidence."
        alert(connection, job, marker, identity, f"{verb}: {name}",
              event["previous_outcome"], event["revised_outcome"], action,
              marker in {"previously_met_now_not_met", "evidence_expired"})
        if marker == "previously_not_met_now_met":
            connection.execute(
                """UPDATE checklist_tasks SET superseded_at=CURRENT_TIMESTAMP,superseded_by_amendment_id=?,updated_at=CURRENT_TIMESTAMP
                   WHERE tender_id=? AND task_type=? AND status<>'completed' AND superseded_at IS NULL AND amendment_id<>?""",
                (job["amendment_id"], job["tender_id"], "reassess_" + key(identity)[:20], job["amendment_id"]),
            )
            continue
        if event["domain"] == "eligibility":
            task(connection, job, identity, "Review amended eligibility: " + name, action)
            continue
        row = by_id.get(event["requirement_id"])
        if not row:
            continue
        for code, title in task_specs(row):
            item = row["requirement"]
            semantic = digest(["submission-document", job["tender_id"], item["semantic_key"], code])
            saved = connection.execute(
                """INSERT INTO checklist_tasks(tender_id,amendment_id,task_type,title,description,deduplication_key)
                   VALUES (?,?,?,?,?,?) ON CONFLICT(deduplication_key) DO NOTHING RETURNING id""",
                (job["tender_id"], job["amendment_id"], "prepare_document_" + semantic[:20], title, action, semantic),
            ).fetchone()
            if saved:
                cite = item["citations"][0] if item["citations"] else {}
                connection.execute("INSERT INTO requirement_tasks VALUES (?,?,?,?,?,?,?)",
                                   (saved["id"], item["id"], readiness_id, code, cite.get("page"), cite.get("quote"),
                                    dumps(sorted({match["id"] for match in row["matches"]}))))


def process(database, amendment_id=None):
    """Replay pending work after restart. Failed work is retried explicitly."""
    from assessment_store import AssessmentConflict, AssessmentMissing, start as assess
    from readiness_store import ReadinessConflict, ReadinessMissing, readiness_start

    with database.connect() as connection:
        ids = [row["id"] for row in connection.execute(
            "SELECT id FROM amendment_reassessments WHERE status='pending' AND (? IS NULL OR amendment_id=?) ORDER BY id",
            (amendment_id, amendment_id),
        )]
    for identifier in ids:
        try:
            with database.connect(write=True) as connection:
                job = connection.execute("SELECT * FROM amendment_reassessments WHERE id=? AND status='pending'", (identifier,)).fetchone()
                if not job:
                    continue
                approval = json.loads(job["preview"])
                newer = connection.execute(
                    "SELECT 1 FROM requirement_versions WHERE tender_id=? AND history_id>? LIMIT 1", (job["tender_id"], job["history_id"]),
                ).fetchone()
                assessment_id = readiness_id = None
                missing_inputs = []
                if job["eligibility_extraction_id"]:
                    try:
                        assessment_id = assess(database, job["tender_id"], job["eligibility_extraction_id"],
                                               f"amendment:{job['amendment_id']}:eligibility", transaction=connection)
                    except (AssessmentConflict, AssessmentMissing) as error:
                        missing_inputs.append(str(error))
                if job["document_extraction_id"]:
                    try:
                        readiness_id = readiness_start(database, job["tender_id"], job["document_extraction_id"],
                                                       f"amendment:{job['amendment_id']}:documents", transaction=connection)
                    except (ReadinessConflict, ReadinessMissing) as error:
                        missing_inputs.append(str(error))
                after_readiness = results(connection, "readiness_results", readiness_id)
                current_effects = describe(results(connection, "assessment_results", job["previous_assessment_id"]),
                                           results(connection, "assessment_results", assessment_id), "eligibility") if assessment_id else []
                if readiness_id:
                    current_effects += describe(results(connection, "readiness_results", job["previous_readiness_id"]),
                                                after_readiness, "documents")
                # Alert only for effects shown by this amendment's own preview, not unrelated edits since the previous run.
                expected = {(row["domain"], row["requirement_id"], row["impact"]) for row in approval["effects"]}
                affected = [row for row in current_effects if (row["domain"], row["requirement_id"], row["impact"]) in expected]
                # Added documents have a provisional preview ID, then a durable ID after approval.
                if approval["operation"] == "add" and not newer:
                    added = {row["name"] for row in approval["effects"] if row["impact"] == "newly_required_evidence"}
                    affected.extend(row for row in current_effects if row["impact"] == "newly_required_evidence"
                                    and row["name"] in added and row not in affected)
                if not newer:
                    followups(connection, job, affected, after_readiness, readiness_id)
                message = " ".join(missing_inputs) or None
                if message:
                    alert(connection, job, "reassessment_failed", "retry", "Reassessment requires review", None, "failed", message, True)
                connection.execute(
                    """UPDATE amendment_reassessments SET status=?,attempts=attempts+1,error=?,assessment_id=?,
                       readiness_id=?,comparison=?,completed_at=CURRENT_TIMESTAMP WHERE id=?""",
                    ("failed" if message else "complete", message, assessment_id, readiness_id,
                     dumps({"effects": affected, "newer_amendments": bool(newer)}), identifier),
                )
        except Exception as exc:
            expected = (AssessmentConflict, AssessmentMissing, ReadinessConflict, ReadinessMissing)
            logging.getLogger(__name__).exception("Deterministic reassessment %s failed", identifier)
            message = str(exc) if isinstance(exc, expected) else "The reassessment could not finish. Check the local server log and retry."
            with database.connect(write=True) as connection:
                job = connection.execute("SELECT * FROM amendment_reassessments WHERE id=? AND status='pending'", (identifier,)).fetchone()
                if job:
                    connection.execute(
                        "UPDATE amendment_reassessments SET attempts=attempts+1,status='failed',error=? WHERE id=?", (message, identifier),
                    )
                    alert(connection, job, "reassessment_failed", "retry", "Reassessment requires review", None, "failed", message, True)


def select(database, tender_id=None, amendment_id=None):
    with database.connect() as connection:
        return [
            {key: row[key] for key in row.keys() if key not in {"preview", "comparison"}} | {
                "comparison": json.loads(row["comparison"]) if row["comparison"] else None,
                "preview": json.loads(row["preview"]),
            } for row in connection.execute(
                """SELECT * FROM amendment_reassessments WHERE (? IS NULL OR tender_id=?) AND (? IS NULL OR amendment_id=?)
                   ORDER BY id DESC""", (tender_id, tender_id, amendment_id, amendment_id),
            )
        ]


def retry(database, amendment_id):
    with database.connect(write=True) as connection:
        cursor = connection.execute("UPDATE amendment_reassessments SET status='pending',error=NULL WHERE amendment_id=? AND status='failed'",
                                    (amendment_id,))
        if cursor.rowcount != 1:
            raise RetryConflict("Only a failed reassessment can be retried.")
