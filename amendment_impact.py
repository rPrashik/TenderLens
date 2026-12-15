"""Effective requirement overlays, read-only previews and transactional approval."""

from datetime import date
import json
import re

from amendment_comparison import normalize_deadline
from field_normalization import SUBMISSION_DEADLINE, canonical_field
from requirement_amendments import (
    choose, clean, document_draft, identity, key, make_certification, parse, revised_criterion, target_id,
)


SCHEMA = """
CREATE TABLE IF NOT EXISTS requirement_versions (
    id INTEGER PRIMARY KEY,
    tender_id INTEGER NOT NULL REFERENCES tenders(id),
    amendment_id INTEGER NOT NULL REFERENCES amendments(id),
    history_id INTEGER NOT NULL REFERENCES amendment_history(id),
    domain TEXT NOT NULL CHECK(domain IN ('eligibility','documents','reference')),
    target_key TEXT NOT NULL,
    supersedes_id INTEGER REFERENCES requirement_versions(id),
    operation TEXT NOT NULL CHECK(operation IN ('add','modify','remove','replace','clarify')),
    source_run_id INTEGER,
    effective_date TEXT,
    original_payload TEXT CHECK(original_payload IS NULL OR json_valid(original_payload)),
    revised_payload TEXT CHECK(revised_payload IS NULL OR json_valid(revised_payload)),
    approved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(amendment_id, domain, target_key)
);
CREATE INDEX IF NOT EXISTS effective_versions ON requirement_versions(tender_id,domain,target_key,id);
CREATE TABLE IF NOT EXISTS amendment_requirement_matches (
    amendment_id INTEGER PRIMARY KEY REFERENCES amendments(id),
    domain TEXT NOT NULL CHECK(domain IN ('eligibility','documents')),
    source_run_id INTEGER NOT NULL,
    target_id TEXT NOT NULL,
    target_key TEXT NOT NULL,
    target_fingerprint TEXT NOT NULL,
    confirmed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS amendment_reassessments (
    id INTEGER PRIMARY KEY,
    tender_id INTEGER NOT NULL REFERENCES tenders(id),
    amendment_id INTEGER NOT NULL UNIQUE REFERENCES amendments(id),
    history_id INTEGER NOT NULL UNIQUE REFERENCES amendment_history(id),
    eligibility_extraction_id INTEGER REFERENCES eligibility_runs(id),
    document_extraction_id INTEGER REFERENCES requirement_runs(id),
    previous_assessment_id INTEGER REFERENCES assessment_runs(id),
    previous_readiness_id INTEGER REFERENCES readiness_runs(id),
    assessment_id INTEGER REFERENCES assessment_runs(id),
    readiness_id INTEGER REFERENCES readiness_runs(id),
    status TEXT NOT NULL CHECK(status IN ('pending','complete','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    preview TEXT NOT NULL CHECK(json_valid(preview)),
    comparison TEXT CHECK(comparison IS NULL OR json_valid(comparison)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT
);
CREATE INDEX IF NOT EXISTS amendment_reassessments_queue ON amendment_reassessments(status,id);
CREATE INDEX IF NOT EXISTS amendment_reassessments_tender ON amendment_reassessments(tender_id,id);
CREATE TABLE IF NOT EXISTS reassessment_alerts (
    id INTEGER PRIMARY KEY,
    tender_id INTEGER NOT NULL REFERENCES tenders(id),
    amendment_id INTEGER NOT NULL REFERENCES amendments(id),
    reassessment_id INTEGER NOT NULL REFERENCES amendment_reassessments(id),
    deduplication_key TEXT NOT NULL UNIQUE,
    alert_type TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    severity TEXT NOT NULL CHECK(severity IN ('info','high')),
    previous_value TEXT,
    revised_value TEXT,
    is_read INTEGER NOT NULL DEFAULT 0 CHECK(is_read IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    read_at TEXT
);
"""
TRIGGERS = tuple(
    f"""CREATE TRIGGER IF NOT EXISTS requirement_versions_no_{action.lower()}
        BEFORE {action} ON requirement_versions
        BEGIN SELECT RAISE(ABORT, 'Requirement versions are immutable'); END"""
    for action in ("UPDATE", "DELETE")
)


def dumps(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def latest_run(connection, tender_id, domain):
    if domain == "eligibility":
        sql = "SELECT max(id) FROM eligibility_runs WHERE tender_id=? AND status<>'failed'"
    else:
        sql = "SELECT max(id) FROM requirement_runs WHERE tender_id=? AND request_id NOT LIKE 'amendment-anchor:%'"
    return connection.execute(sql, (tender_id,)).fetchone()[0]


def version_rows(connection, tender_id, domain=None):
    return connection.execute(
        """SELECT * FROM requirement_versions WHERE tender_id=? AND (? IS NULL OR domain=?) ORDER BY id""",
        (tender_id, domain, domain),
    ).fetchall()


def public_version(row):
    return {k: row[k] for k in ("id", "tender_id", "amendment_id", "history_id", "domain", "target_key", "supersedes_id",
                                 "operation", "effective_date", "approved_at")} | {
        "before": json.loads(row["original_payload"]) if row["original_payload"] else None,
        "after": json.loads(row["revised_payload"]) if row["revised_payload"] else None,
    }


def input_versions(connection, tender_id, domain):
    return [public_version(row) for row in version_rows(connection, tender_id) if row["domain"] in (domain, "reference")]


def apply_overlay(rows, versions, domain):
    """Resolve versions against the same original requirement without mutating it."""
    current = [(target_id(row, domain), row) for row in rows]
    unresolved = []
    identity_field = "criterion_id" if domain == "eligibility" else "id"
    for version in versions:
        if version["domain"] != domain:
            continue
        target, before, after = version["target_key"], version["before"], version["after"]
        hits = [(index, row) for index, (candidate, row) in enumerate(current) if candidate == target]
        if before is None:
            if not hits and after is not None:
                current.append((target, after))
            continue
        if len(hits) != 1:
            # An extraction before an addition or after a withdrawal can legitimately lack the target.
            if after is not None:
                unresolved.append(version["id"])
            continue
        index, existing = hits[0]
        if signature(existing, domain) != signature(before, domain):
            unresolved.append(version["id"])
            continue
        if after is None:
            current.pop(index)
        else:
            current[index] = (target, after | {identity_field: existing[identity_field]})
    return [row for _, row in current], unresolved


def signature(item, domain):
    if domain == "documents":
        return item["semantic_key"]
    threshold = item.get("numeric_value")
    if threshold is not None:
        from decimal import Decimal
        threshold = Decimal(threshold)
    return (threshold, *(item.get(key) for key in ("operator", "unit", "currency", "measurement_period", "aggregation_method",
                                                   "text_value", "original_requirement", "mandatory_status", "exemptions")))


def clause_wording(text, clause):
    value = clean(text)
    marker = clean(clause).rstrip(".)")
    if marker:
        value = re.sub(rf"^{re.escape(marker)}[.)]\s+", "", value, flags=re.I)
    return value.rstrip(".")


def baselines(connection, tender_id, domain, run_id):
    if not run_id:
        return [], []
    if domain == "eligibility":
        rows = [json.loads(row[0]) for row in connection.execute(
            "SELECT result FROM eligibility_criteria WHERE run_id=? ORDER BY criterion_id", (run_id,),
        )]
        rows = [row for row in rows if row["requirement_type"] == "eligibility_criterion"]
    else:
        from readiness_store import requirements
        rows = requirements(connection, run_id)
    return apply_overlay(rows, input_versions(connection, tender_id, domain), domain)


def source_context(candidate):
    return {"amendment_id": candidate["id"], "document_id": candidate["document_id"],
            "source_page": candidate["source_page"], "evidence_quote": candidate["evidence_quote"],
            "filename": candidate["original_filename"]}


def plan(connection, candidate, *, selection=None):
    from database import compare_candidate

    proposal = source_context(candidate) | {"tender_id": candidate["tender_id"], "matches": [], "changes": []}
    if (candidate["canonical_field"] or canonical_field(candidate["field_name"])) == SUBMISSION_DEADLINE:
        comparison = compare_candidate(candidate)
        proposal.update(domain="reference", category="submission_deadline", operation="modify",
                        previous_wording=candidate["previous_value"], revised_wording=candidate["revised_value"], effective_date=None,
                        outcome=comparison.outcome, reason=comparison.reason)
        if comparison.outcome == "ready_to_apply":
            proposal["changes"] = [{"domain": "reference", "target_key": "submission_deadline", "source_run_id": None,
                                    "before": {"value": candidate["current_value"]}, "after": {"value": candidate["revised_value"]}}]
        return proposal
    parsed = parse(candidate["evidence_quote"]) or {}
    domain, category, canonical = identity(parsed.get("field") or candidate["field_name"])
    proposal.update(parsed, domain=domain, category=category, canonical_field=canonical)
    proposal.setdefault("operation", "unknown")
    proposal.setdefault("previous_wording", candidate["previous_value"])
    proposal.setdefault("revised_wording", candidate["revised_value"])
    proposal.setdefault("effective_date", None)
    if candidate["application_status"] == "applied":
        return proposal | {"outcome": "already_applied", "reason": "The amendment has an approved audit record."}
    if candidate["superseded_by_analysis_id"] is not None or candidate["application_status"] != "pending":
        return proposal | {"outcome": "outdated", "reason": "The candidate is no longer pending."}
    if not candidate["tender_id"] or candidate["tender_id"] != candidate["document_tender_id"]:
        return proposal | {"outcome": "unmatched_tender", "reason": "Link the corrigendum to the registered tender first."}
    if (candidate["document_type"] != "corrigendum" or candidate["analysis_classification"] != "corrigendum"
            or candidate["verification_status"] != "verified" or not candidate["source_page"] or not candidate["evidence_quote"]):
        return proposal | {"outcome": "insufficient_evidence", "reason": "Only verified operative corrigendum evidence can be applied."}
    if not parsed or domain == "unsupported" or parsed["operation"] == "clarify":
        return proposal | {"outcome": "unsupported_field", "reason": "This wording has no supported, explicit requirement operation."}
    if (clean(parsed["previous_wording"]) != clean(candidate["previous_value"])
            or clean(parsed["revised_wording"]) != clean(candidate["revised_value"])):
        return proposal | {"outcome": "insufficient_evidence", "reason": "The stored values differ from the literal source change."}
    if parsed["effective_date"] and date.fromisoformat(parsed["effective_date"]) > date.today():
        return proposal | {"outcome": "requires_review", "reason": "Review this future-effective amendment when its effective date is reached."}
    tender = candidate["tender_id"]
    run_id = latest_run(connection, tender, domain)
    items, unresolved = baselines(connection, tender, domain, run_id)
    if unresolved:
        return proposal | {"outcome": "outdated", "reason": "An approved version could not be mapped to the latest extraction. Review the effective baseline first."}
    if parsed["operation"] == "add":
        generated = make_certification(proposal) if domain == "eligibility" else document_draft(proposal)
        if not generated:
            return proposal | {"outcome": "unsupported_field", "reason": "The additional requirement lacks a supported, explicit mandatory rule."}
        if any(signature(item, domain) == signature(generated, domain) for item in items):
            return proposal | {"outcome": "already_reflected", "reason": "An equivalent requirement is already effective."}
        if parsed["clause"] and choose(items, proposal):
            return proposal | {"outcome": "conflict", "reason": "The stated addition targets an existing clause."}
        changes = [{"domain": domain, "target_key": target_id(generated, domain), "before": None, "after": generated, "source_run_id": run_id}]
        if domain == "eligibility" and category == "certification_requirements":
            text = "The bidder must submit a valid " + generated["text_value"] + " certificate."
            proof = document_draft(proposal | {"revised_wording": text})
            if proof:
                changes.append({"domain": "documents", "target_key": target_id(proof, "documents"),
                                "before": None, "after": proof, "source_run_id": latest_run(connection, tender, "documents")})
        if any(change["domain"] == "documents" for change in changes) and not original_anchor(connection, tender):
            return proposal | {"outcome": "missing_requirement", "reason": "Link an analyzed original tender before approving a new document requirement."}
        proposal["changes"] = changes
        return proposal | {"outcome": "ready_to_apply", "reason": "The source explicitly adds a supported requirement."}
    saved = connection.execute("SELECT * FROM amendment_requirement_matches WHERE amendment_id=?", (candidate["id"],)).fetchone()
    matches = choose(items, proposal)
    proposal["matches"] = [{
        "id": str(item.get("criterion_id", item.get("id"))), "clause": item.get("clause_reference"),
        "wording": item.get("original_requirement", item.get("wording")), "target_key": target_id(item, domain),
        "source_run_id": run_id,
    } for item in matches]
    if selection is not None:
        matches = choose(items, proposal, selection)
    elif saved:
        matches = [item for item in matches if str(item.get("criterion_id", item.get("id"))) == saved["target_id"]
                   and run_id == saved["source_run_id"] and key(item) == saved["target_fingerprint"]]
        if len(matches) != 1:
            return proposal | {"outcome": "outdated", "reason": "The confirmed requirement changed. Inspect and confirm the match again."}
    if len(matches) != 1:
        return proposal | {"outcome": "ambiguous_match" if matches else "missing_requirement",
                           "reason": "Match the cited clause and original requirement before approval."}
    before = matches[0]
    if before["verification_status"] != "verified":
        return proposal | {"outcome": "insufficient_evidence", "reason": "The original requirement has not been verified."}
    previous = clean(parsed["previous_wording"])
    original = clean(before.get("original_requirement", before.get("wording")))
    same_wording = clause_wording(previous, before.get("clause_reference")) == clause_wording(original, before.get("clause_reference"))
    if parsed["operation"] == "remove":
        if not same_wording:
            return proposal | {"outcome": "conflict", "reason": "The explicit withdrawal does not match the full current wording."}
        after, error = None, None
    elif domain == "eligibility":
        after, error = revised_criterion(before, proposal)
    else:
        after = document_draft(proposal)
        error = None if after and same_wording else "Review the current document wording or unsupported revised conditions."
        if after:
            after["id"] = before["id"]
    if error:
        return proposal | {"outcome": "conflict", "reason": error}
    if after is not None and domain == "eligibility":
        updated = (original.replace(parsed["previous_wording"], parsed["revised_wording"], 1)
                   if parsed["previous_wording"] in original else original + " Approved revision: " + parsed["revised_wording"])
        after.update(original_requirement=updated, normalized_requirement=updated,
                     clause_reference=parsed["revised_clause"] or before["clause_reference"])
    target = target_id(before, domain)
    # Resolve the original anchor for successive changes whose current label or period changed.
    for version in reversed(input_versions(connection, tender, domain)):
        prior = version["after"]
        if version["domain"] == domain and prior and signature(prior, domain) == signature(before, domain) and (
            prior.get("criterion_id", prior.get("id")) == before.get("criterion_id", before.get("id"))
        ):
            target = version["target_key"]
            break
    proposal["changes"] = [{"domain": domain, "target_key": target, "source_run_id": run_id, "before": before, "after": after}]
    return proposal | {"outcome": "ready_to_apply", "reason": "The source and previous values match one effective requirement."}


def confirm(database, amendment_id, target):
    from database import AmendmentDecisionError
    with database.connect(write=True) as connection:
        row = database._get_amendment(connection, amendment_id)
        proposal = plan(connection, row, selection=target)
        if proposal["outcome"] != "ready_to_apply" or not proposal["changes"] or proposal["changes"][0]["before"] is None:
            raise AmendmentDecisionError(proposal["reason"])
        change = proposal["changes"][0]
        connection.execute(
            """INSERT INTO amendment_requirement_matches(amendment_id,domain,source_run_id,target_id,target_key,target_fingerprint)
               VALUES (?,?,?,?,?,?) ON CONFLICT(amendment_id) DO UPDATE SET domain=excluded.domain,
               source_run_id=excluded.source_run_id,target_id=excluded.target_id,target_key=excluded.target_key,
               target_fingerprint=excluded.target_fingerprint,confirmed_at=CURRENT_TIMESTAMP""",
            (amendment_id, change["domain"], change["source_run_id"], str(target), change["target_key"], key(change["before"])),
        )


def materialize(proposal, change):
    value = change["after"]
    if value is None or change["domain"] == "reference":
        return value
    source = {k: proposal[k] for k in ("amendment_id", "document_id", "source_page", "evidence_quote", "filename")}
    if change["domain"] == "eligibility":
        return value | {"amendment_source": source, "source_pages": [source["source_page"]],
                        "evidence_quotes": [{"page": source["source_page"], "quote": source["evidence_quote"], "source": "text"}]}
    return value | {"amendment_source": source, "citations": [
        {"page": source["source_page"], "quote": source["evidence_quote"], "method": "text",
         "document_id": source["document_id"], "table_row": None},
    ]}


def projected_version(proposal, change, identifier):
    return {"id": identifier, "domain": change["domain"], "target_key": change["target_key"],
            "before": change["before"], "after": materialize(proposal, change)}


def describe(before, after, domain):
    identifier = "criterion_id" if domain == "eligibility" else "requirement_id"
    before = {str(row[identifier]): row for row in before}
    after = {str(row[identifier]): row for row in after}
    effects = []
    for identifier in dict.fromkeys([*before, *after]):
        old, new = before.get(identifier), after.get(identifier)
        current = new or old
        field = "outcome" if domain == "eligibility" else "status"
        previous = old[field] if old else None
        revised = new[field] if new else None
        old_input = (old.get("original_requirement") if domain == "eligibility" else old["requirement"]["wording"]) if old else None
        new_input = (new.get("original_requirement") if domain == "eligibility" else new["requirement"]["wording"]) if new else None
        if previous == revised and old_input == new_input and (old or {}).get("evidence_readiness") == (new or {}).get("evidence_readiness"):
            continue
        event = {
            ("met", "not_met"): "previously_met_now_not_met", ("not_met", "met"): "previously_not_met_now_met",
            ("ready", "incomplete"): "previously_ready_now_incomplete", ("ready", "expired"): "evidence_expired",
            ("met", "insufficient_information"): "additional_information_required",
        }.get((previous, revised))
        if domain == "eligibility" and (new or {}).get("evidence_readiness") == "expired" and (old or {}).get("evidence_readiness") != "expired":
            event = "evidence_expired"
        if event is None:
            event = ("newly_required_evidence" if not old and domain == "documents" else
                     "evidence_no_longer_required" if not new and domain == "documents" else
                     "impact_requires_review" if revised == "requires_review" else
                     "additional_information_required" if revised == "insufficient_information" else "no_material_impact")
        name = current["criterion_name"] if domain == "eligibility" else current["requirement"]["name"]
        mandatory = (current["mandatory_status"] if domain == "eligibility" else current["requirement"]["mandatory"]) == "mandatory"
        effects.append({"domain": domain, "requirement_id": identifier, "name": name, "mandatory": mandatory, "impact": event,
                        "previous_outcome": previous, "revised_outcome": revised,
                        "previous_wording": old_input, "revised_wording": new_input,
                        "company_value": (new or old).get("company_value"),
                        "company_evidence": (new or old).get("company_evidence", (new or old).get("matches", [])),
                        "action": (new or old).get("recommended_action") or (new or old).get("explanation"),
                        "reference_date": (new or old).get("reference_date")})
    return effects


def preview(connection, candidate):
    from assessment_engine import assess
    from assessment_store import AssessmentConflict, AssessmentMissing, snapshot
    from document_readiness import evaluate
    from readiness_store import ReadinessConflict, ReadinessMissing, inputs

    proposal = plan(connection, candidate)
    tender = candidate["tender_id"]
    eligibility_id = latest_run(connection, tender, "eligibility") if tender else None
    document_id = latest_run(connection, tender, "documents") if tender else None
    proposal.update(eligibility_extraction_id=eligibility_id, document_extraction_id=document_id, effects=[], assessment_notes=[])
    if proposal["outcome"] != "ready_to_apply":
        return proposal | {"preview_token": None}
    examples = []
    for domain, run_id, loader in (("eligibility", eligibility_id, snapshot), ("documents", document_id, inputs)):
        if not run_id:
            proposal["assessment_notes"].append(f"No saved {domain} extraction is available.")
            continue
        try:
            current = loader(connection, tender, run_id)
        except (AssessmentConflict, AssessmentMissing, ReadinessConflict, ReadinessMissing) as exc:
            proposal["assessment_notes"].append(str(exc))
            continue
        revised = current.copy()
        versions = [projected_version(proposal, change, -(index + 1)) for index, change in enumerate(proposal["changes"])]
        revised["requirement_versions"] = current.get("requirement_versions", []) + versions
        if domain == "eligibility":
            values, unresolved = apply_overlay(current["criteria"], versions, domain)
            revised["criteria"] = values
            if unresolved:
                revised["status"] = "partial"
            before, after = assess(current), assess(revised)
            proposal["eligibility_before"] = before["overall"]
            proposal["eligibility_after"] = after["overall"]
            effects = describe(before["results"], after["results"], domain)
        else:
            for item in versions:
                if item["domain"] == "documents" and item["after"] and "id" not in item["after"]:
                    item["after"] = item["after"] | {"id": item["id"]}
            values, unresolved = apply_overlay(current["requirements"], versions, domain)
            revised["requirements"] = values
            if unresolved:
                revised["coverage"] = "partial"
            before, previous_rows = evaluate(current)
            after, revised_rows = evaluate(revised)
            proposal["readiness_before"] = before["percentage"]
            proposal["readiness_after"] = after["percentage"]
            effects = describe(previous_rows, revised_rows, domain)
        proposal["effects"].extend(effects)
        examples.append(key(current))
    return proposal | {"preview_token": key([proposal["changes"], proposal["effects"], examples])}


def original_anchor(connection, tender_id):
    return connection.execute(
        """SELECT d.id, max(a.id) AS analysis_id FROM documents d JOIN analyses a ON a.document_id=d.id
           WHERE d.tender_id=? AND d.document_type='tender' AND a.classification='tender'
             AND (a.review_required=0 OR a.accepted_at IS NOT NULL)
           GROUP BY d.id ORDER BY max(a.id) DESC LIMIT 1""", (tender_id,),
    ).fetchone()


def anchor_document(connection, candidate, after):
    """Allocate a relational requirement ID without editing an original extraction."""
    source = original_anchor(connection, candidate["tender_id"])
    if not source:
        raise ValueError("A linked original-tender analysis is required to anchor the added document.")
    anchor = connection.execute(
        """INSERT INTO requirement_runs(request_id,tender_id,document_id,analysis_id,status,diagnostics)
           VALUES (?,?,?,?, 'complete', '{}') RETURNING id""",
        (f'amendment-anchor:{candidate["id"]}', candidate["tender_id"], source["id"], source["analysis_id"]),
    ).fetchone()[0]
    identifier = connection.execute(
        "INSERT INTO document_requirements(run_id,semantic_key,payload) VALUES (?,?,?) RETURNING id",
        (anchor, after["semantic_key"], dumps(after)),
    ).fetchone()[0]
    return after | {"id": identifier}


def record(connection, candidate, history_id, proposal):
    tender = candidate["tender_id"]
    for change in proposal["changes"]:
        kind, target, before = change["domain"], change["target_key"], change["before"]
        after = materialize(proposal, change)
        if kind == "documents" and before is None:
            after = anchor_document(connection, candidate, after)
        prior = connection.execute(
            "SELECT max(id) FROM requirement_versions WHERE tender_id=? AND domain=? AND target_key=?", (tender, kind, target),
        ).fetchone()[0]
        connection.execute(
            """INSERT INTO requirement_versions(tender_id,amendment_id,history_id,domain,target_key,supersedes_id,operation,
               source_run_id,effective_date,original_payload,revised_payload) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (tender, candidate["id"], history_id, kind, target, prior,
             "add" if before is None else "remove" if after is None else proposal["operation"],
             change["source_run_id"], proposal["effective_date"], dumps(before) if before is not None else None,
             dumps(after) if after is not None else None),
        )
        if kind == "documents" and before and (after is None or before["semantic_key"] != after["semantic_key"]):
            connection.execute(
                """UPDATE checklist_tasks SET superseded_at=CURRENT_TIMESTAMP, superseded_by_amendment_id=?,updated_at=CURRENT_TIMESTAMP
                   WHERE tender_id=? AND status<>'completed' AND superseded_at IS NULL AND id IN (
                     SELECT rt.task_id FROM requirement_tasks rt JOIN document_requirements q ON q.id=rt.requirement_id
                     WHERE q.semantic_key IN (?,?)
                   )""", (candidate["id"], tender, before["semantic_key"], target),
            )
    eligibility_id = proposal.get("eligibility_extraction_id")
    document_id = proposal.get("document_extraction_id")
    if eligibility_id or document_id:
        old_assessment = connection.execute("SELECT max(id) FROM assessment_runs WHERE tender_id=?", (tender,)).fetchone()[0]
        old_readiness = connection.execute("SELECT max(id) FROM readiness_runs WHERE tender_id=?", (tender,)).fetchone()[0]
        connection.execute(
            """INSERT INTO amendment_reassessments(tender_id,amendment_id,history_id,eligibility_extraction_id,
               document_extraction_id,previous_assessment_id,previous_readiness_id,status,preview) VALUES (?,?,?,?,?,?,?,'pending',?)""",
            (tender, candidate["id"], history_id, eligibility_id, document_id, old_assessment, old_readiness, dumps(proposal)),
        )


def deadline_reference(metadata, versions):
    """A verified operative deadline can be used by explicitly tied clauses."""
    rows = [row for row in versions if row["domain"] == "reference" and row["after"]]
    if not rows:
        return None
    evidence = metadata.get("metadata_evidence", {}).get("bid_submission_deadline", {})
    if evidence.get("status") == "conflicting":
        return None
    original = normalize_deadline(metadata.get("metadata", {}).get("bid_submission_deadline"))
    first = normalize_deadline(rows[0]["before"]["value"])
    if original is not None and original != first:
        return None
    for previous, current in zip(rows, rows[1:]):
        if normalize_deadline(previous["after"]["value"]) != normalize_deadline(current["before"]["value"]):
            return None
    return rows[-1]["after"]["value"]


def tied_to_submission(text):
    return bool(re.search(
        r"\b(?:as (?:of|on|at)|(?:valid|validity|qualification cutoff)(?:\s+date)?\s+(?:through|until|on|at))\s+"
        r"(?:the\s+)?(?:bid )?submission\s+(?:deadline|closing date|date)\b", str(text or ""), re.I,
    ))
