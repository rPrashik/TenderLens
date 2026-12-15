"""Compose eligibility rules and evidence readiness without model inference."""

from dataclasses import asdict
import re

from assessment_rules import (
    FINANCIAL, PROJECT_RULES, VERSION, Evaluation, Facts, age, credential, cutoff, day, financial,
    label, presence, projects, review, workforce,
)
from eligibility import Criterion


def reference_date(metadata, registered_deadline):
    evidence = metadata.get("metadata_evidence", {}).get("bid_submission_deadline", {})
    status = evidence.get("status")
    extracted = metadata.get("metadata", {}).get("bid_submission_deadline")
    if status == "conflicting":
        return None, "Competing submission deadlines are printed in the tender."
    if status == "verified" and day(extracted):
        if registered_deadline and day(registered_deadline) != day(extracted):
            return None, "The registered deadline differs from the verified tender schedule."
        return day(extracted), "Verified original tender submission date."
    return None, "A verified original tender reference date is unavailable."


def evidence_for(ids, links, reference, expired=False):
    if expired:
        return "expired"
    if not ids:
        return "missing"
    statuses = []
    for identifier in set(ids):
        refs = [link for link in links if link["fact_id"] == identifier and not link["document_archived_at"]]
        if not refs:
            statuses.append("missing")
            continue
        compatible = [link for link in refs if reference is None or not day(link["issue_date"]) or day(link["issue_date"]) <= reference]
        current = [link for link in compatible if reference is None or not day(link["expiry_date"]) or day(link["expiry_date"]) >= reference]
        if not compatible:
            statuses.append("requires_review")
        elif not current:
            statuses.append("expired")
        elif any(link["verification_status"] == "verified" for link in current):
            statuses.append("verified")
        elif any(link["verification_status"] == "requires_review" for link in current):
            statuses.append("requires_review")
        else:
            statuses.append("unverified")
    return next(status for status in ("expired", "missing", "requires_review", "unverified", "verified") if status in statuses)


def applicability(criterion, context, links, reference):
    conditions = criterion.applicability_conditions
    exemptions = criterion.exemptions
    if not conditions and not exemptions and criterion.mandatory_status != "conditional":
        return None
    if len(conditions) + len(exemptions) != 1 or reference is None:
        return review("Applicability cannot be determined from a single explicit dated condition.")
    phrase = label((conditions or exemptions)[0])
    source = label(" ".join(quote.quote for quote in criterion.evidence_quotes))
    if phrase not in source:
        return review("The applicability wording does not appear verbatim in the verified source.")
    pattern = (r"(?:registered )?(msmes?|startups?) (?:are )?exempt(?: from this requirement)?" if exemptions else
               r"(?:applies to|applicable to) (?:registered )?(msmes?|startups?) only")
    match = re.fullmatch(pattern, phrase)
    if not match:
        return review("This applicability or exemption wording needs manual interpretation.")
    identity = context.identity
    msme = match[1].startswith("msme")
    state = identity["data"].get("msme_status" if msme else "startup_status")
    allowed = {"udyam", "udyam msme"} if msme else {"startup recognition", "startup india"}
    records = [row for row in context.of("registrations") if label(row["data"]["registration_type"]) in allowed
               and row["data"]["verification_status"] == "verified" and (issued := day(row["data"]["issue_date"]))
               and issued <= reference and (expiry := day(row["data"]["expiry_date"])) and expiry >= reference]
    ids = [row["id"] for row in records]
    if state != "yes" or evidence_for(ids, links, reference) != "verified":
        return review("The company's historical exemption or conditional status is not established by verified evidence.")
    if exemptions:
        return Evaluation("not_applicable", f"The verified {match[1]} exemption applies at {reference}.", ids, rule="applicability")
    return ids


def evaluate(criterion, context, links):
    if criterion.verification_status != "verified" or not any(q.source != "unlocated" and q.quote.strip() and q.page in criterion.source_pages for q in criterion.evidence_quotes):
        return review(criterion.review_reason or "Tender wording or evidence has not been verified."), None
    reference, note = cutoff(criterion, context)
    from qualification_reliability import preaward_wording, waiver
    if preaward_wording(criterion.original_requirement) is None:
        return Evaluation("not_applicable", "This obligation is triggered after award."), note
    waiver_source = criterion.waiver or waiver(" ".join(ref.quote for ref in criterion.evidence_quotes))
    if waiver_source and waiver_source.action != "none" and (
            not criterion.exemptions or waiver_source.action in {"partial", "alternative"} or waiver_source.scope == "emd"):
        return review("Do not apply the waiver without establishing its scope and verified supporting evidence."), note
    # These restrictions require company-side facts/rules that the current assessor
    # does not evaluate reliably. A grounded tender clause alone cannot prove compliance.
    from requirement_structure import canonical_text, conditions
    restricted = {"office_location", "project_location", "subperiod", "experience_after_registration"}
    qualifiers = criterion.structured_conditions + conditions(" ".join(q.quote for q in criterion.evidence_quotes))
    if criterion.qualification_relation or any(item.kind in restricted for item in qualifiers):
        return review("A location, post-registration or nested experience restriction needs independent verification."), note
    service_locations = [item.canonical for item in qualifiers if item.kind == "service_center_location"]
    if service_locations:
        described = re.search(r"\bin\s+(.+)$", canonical_text(criterion.text_value or ""))
        locations = {re.split(r"\b(?:in|within|at)\s+", value, maxsplit=1)[-1] for value in service_locations}
        if not described or locations != {described[1]}:
            return review("The mapped service location does not match the geographic restriction in the cited source."), note
    applies = applicability(criterion, context, links, reference)
    if isinstance(applies, Evaluation):
        applies.reference_date = str(reference) if reference else None
        return applies, note
    name = label(criterion.criterion_name)
    category = criterion.category
    rule = None
    if category == "financial" and name in FINANCIAL:
        field = FINANCIAL[name]
        text = label(criterion.original_requirement)
        named_fields = {field_id for term, field_id in FINANCIAL.items()
                        if field_id != "total_turnover" and re.search(rf"\b{re.escape(term)}\b", text)}
        restricted_revenue = re.search(
            r"\bturnover (?:from|in respect of|relating to|attributable to)\b"
            r"|\b(?:hardware|software|maintenance|it services|technical support) (?:services )?turnover\b", text,
        )
        if re.search(r"\b(?:no (?:net )?loss|(?:must|shall) not incur (?:a )?(?:net )?loss)\b", text):
            named_fields.add("net_profit")
        if (field == "total_turnover" and (named_fields or restricted_revenue or "turnover" not in text.split())
                or field != "total_turnover" and field not in named_fields):
            return review("The source wording does not establish the mapped financial field."), note
        rule = "financial." + field
        # Explicit financial year labels can establish independent periods.
        value = financial(criterion, context, reference, field)
    elif reference is None:
        return review(note), note
    elif category == "experience" and name in {"company age", "incorporation age", "years since incorporation",
                                                "business age", "years since business commencement", "trade experience"}:
        field = ("trade_start_date" if name == "trade experience" else "commencement_date"
                 if name in {"business age", "years since business commencement"} else "incorporation_date")
        rule = "experience." + field
        value = age(criterion, context, reference, field)
    elif category in {"experience", "technical"} and name in PROJECT_RULES:
        rule = "projects." + PROJECT_RULES[name]
        value = projects(criterion, context, reference, PROJECT_RULES[name])
    elif category in {"certification", "legal"}:
        target = "certifications" if category == "certification" else "registrations"
        rule = "credential." + target
        value = credential(criterion, context, reference, target)
    elif category == "workforce":
        rule = "workforce.snapshot"
        value = workforce(criterion, context, reference)
    elif category in {"technical", "compliance"}:
        target = ("service-centers" if name in {"service location", "service center", "operational service location"}
                  else "declarations" if category == "compliance" else "capabilities")
        rule = "presence." + target
        value = presence(criterion, context, reference, target)
    else:
        return review("The verified requirement has no supported canonical rule mapping."), note
    value.reference_date = str(reference) if reference else None
    value.rule = rule
    if applies:
        value.fact_ids.extend(applies)
    return value, note


def logic(operator, outcomes):
    active = [item for item in outcomes if item != "not_applicable"]
    if not active:
        return "not_applicable"
    if operator == "AND" and "not_met" in active:
        return "not_met"
    if operator == "OR" and "met" in active:
        return "met"
    if "requires_review" in active:
        return "requires_review"
    if "insufficient_information" in active:
        return "insufficient_information"
    return "met" if operator == "AND" else "not_met"


def mandatory_outcomes(results):
    groups, roots, independent = {}, {}, []
    for item in results:
        mandatory = item["mandatory_status"] in {"mandatory", "conditional", "unknown"}
        if item["logical_group"]:
            group = item["logical_group"]
            groups.setdefault(group["group_id"], []).append((group, item, mandatory))
        elif mandatory:
            independent.append({"reference": item["criterion_id"], "outcome": item["outcome"] if item["mandatory_status"] != "unknown" else "requires_review"})
    parents = {}
    for identifier, members in groups.items():
        configs = {(group["operator"], group["parent_group_id"]) for group, _, _ in members}
        if len(configs) == 1:
            parents[identifier] = next(iter(configs))[1]
        else:
            parents[identifier] = None
    for identifier in groups:
        parent = parents[identifier]
        if parent in groups:
            roots.setdefault(parent, []).append(identifier)

    def visit(identifier, stack):
        if identifier in stack:
            return "requires_review", True
        members = groups[identifier]
        relevant = [mandatory for _, _, mandatory in members]
        children = [visit(child, stack | {identifier}) for child in roots.get(identifier, [])]
        mandatory = any(relevant) or any(child[1] for child in children)
        configs = {(group["operator"], group["parent_group_id"]) for group, _, _ in members}
        if (len(configs) != 1 or (parents[identifier] is not None and parents[identifier] not in groups)
                or (mandatory and (not all(relevant) or any(not child[1] for child in children)))):
            return "requires_review", mandatory
        outcomes = [item["outcome"] if item["mandatory_status"] != "unknown" else "requires_review" for _, item, _ in members]
        return logic(next(iter(configs))[0], outcomes + [child[0] for child in children]), mandatory

    for identifier in groups:
        ancestors = {identifier}
        parent = parents[identifier]
        while parent in groups and parent not in ancestors:
            ancestors.add(parent)
            parent = parents[parent]
        if parent in ancestors:
            if any(mandatory for node in ancestors for _, _, mandatory in groups[node]):
                independent.append({"reference": identifier, "outcome": "requires_review"})
        elif parents[identifier] not in groups:
            outcome, mandatory = visit(identifier, set())
            if mandatory:
                independent.append({"reference": identifier, "outcome": outcome})
    return independent


ACTIONS = {
    "met": "Retain the supporting facts and evidence for bid review.",
    "not_met": "Review the mandatory threshold and recorded values with the bid team.",
    "insufficient_information": "Add the missing dated company facts or evidence and reassess.",
    "requires_review": "Review the cited source, period and applicability before making a decision.",
    "not_applicable": "Retain the evidence establishing the exemption.",
}


def assess(snapshot):
    from amendment_impact import deadline_reference

    versions = [item for item in snapshot.get("requirement_versions", []) if item["domain"] == "reference"]
    original_deadline = versions[0]["before"]["value"] if versions else snapshot["tender"]["submission_deadline"]
    reference, reason = reference_date(snapshot["analysis"], original_deadline)
    company = snapshot["facts"]
    amended = day(deadline_reference(snapshot["analysis"], versions))
    context = Facts(company, reference, reason, amended, bool(versions))
    by_id = {row["id"]: row for row in company}
    links = snapshot["links"]
    results = []
    verified = 0
    for raw in snapshot["criteria"]:
        criterion = Criterion.model_validate(raw)
        if criterion.requirement_type != "eligibility_criterion":
            continue
        record, date_basis = evaluate(criterion, context, links)
        verified += int(criterion.mandatory_status in {"mandatory", "conditional"} and criterion.verification_status == "verified"
                        and any(q.source != "unlocated" and q.page in criterion.source_pages and q.quote.strip() for q in criterion.evidence_quotes))
        ids = set(record.fact_ids)
        related = [link for link in links if link["fact_id"] in ids]
        readiness = ("not_required" if record.outcome == "not_applicable" else
                     "requires_review" if record.outcome == "requires_review" else evidence_for(ids, related, day(record.reference_date), record.expiry))
        recommendation = ACTIONS[record.outcome]
        if record.outcome == "met" and readiness != "verified":
            recommendation = "Collect or verify the outstanding supporting evidence before relying on this result."
        results.append(criterion.model_dump(mode="json") | asdict(record) | {
            "document_id": raw.get("amendment_source", {}).get("document_id", snapshot["document_id"]),
            "amendment_source": raw.get("amendment_source"),
            "evidence_readiness": readiness, "facts": [by_id[i] for i in sorted(ids)],
            "company_evidence": related, "rule_version": VERSION, "reference_basis": date_basis, "recommended_action": recommendation,
        })
    diagnostics = snapshot["summary"].get("diagnostics", {})
    unresolved = diagnostics.get("unresolved_clause_ids") or []
    partial = snapshot["status"] != "complete" or bool(unresolved)
    for index, clause in enumerate(dict.fromkeys(unresolved), 1):
        page = re.match(r"p(\d+)c", str(clause), re.I)
        results.append(asdict(review(f"An unresolved source clause ({clause}) needs inspection against the original PDF.")) | {
            "criterion_id": f"unresolved-{index}", "category": "other", "criterion_name": str(clause), "original_requirement": "",
            "normalized_requirement": "", "mandatory_status": "unknown", "logical_group": None, "operator": "unknown",
            "verification_status": "manual_review", "source_pages": [int(page[1])] if page else [], "evidence_quotes": [],
            "document_id": snapshot["document_id"], "evidence_readiness": "requires_review", "facts": [], "company_evidence": [],
            "rule_version": VERSION, "reference_basis": None, "recommended_action": ACTIONS["requires_review"],
        })
    groups = mandatory_outcomes(results)
    outcomes = {item["outcome"] for item in groups}
    if "not_met" in outcomes:
        overall = "mandatory_requirements_not_met"
    elif not verified or not groups:
        overall = "insufficient_verified_criteria"
    elif partial or "requires_review" in outcomes:
        overall = "manual_review_required"
    elif "insufficient_information" in outcomes:
        overall = "incomplete_information"
    else:
        overall = "mandatory_requirements_met"
    counts = {key: sum(item["outcome"] == key for item in results) for key in ACTIONS}
    return {
        "overall": overall, "results": results, "groups": groups, "counts": counts, "partial_coverage": partial,
        "unresolved_clauses": unresolved, "reference_date": str(reference) if reference else None, "reference_basis": reason,
        "evidence_gaps": sum(item["evidence_readiness"] not in {"verified", "not_required"} for item in results),
    }
