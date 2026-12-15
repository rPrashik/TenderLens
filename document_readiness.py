"""Deterministic company evidence checks for a saved requirements extraction."""

from datetime import date
import re

from assessment_engine import reference_date
from assessment_rules import day, label, number, prior_years
from document_requirements import canonical_keys, financial_years


VERSION = "1.0"
STATES = ("ready", "available_unverified", "missing", "expired", "incomplete", "requires_review",
          "preparation_required", "not_applicable")
PRIORITY = ("ready", "available_unverified", "incomplete", "expired", "requires_review", "preparation_required", "missing")


def document_periods(document, facts):
    identifiers = set(document.get("fact_ids", []))
    return sorted({year for fact in facts if fact["id"] in identifiers and fact["kind"] == "financials"
                   for year in financial_years(fact["data"]["financial_year"])})


def matched_facts(document, facts):
    ids = set(document.get("fact_ids", []))
    return [fact for fact in facts if fact["id"] in ids]


def suggested(item, documents, links):
    for doc in documents:
        decision = links.get(doc["id"])
        if decision and decision["action"] == "removed":
            continue
        kinds = set(canonical_keys(doc["category"]))
        overlap = kinds.intersection(item["alternatives"])
        if (overlap and not item["tender_specific"]) or decision:
            yield doc | {"matching_keys": sorted(overlap), "manual": bool(decision),
                         "review": decision["payload"] if decision else {}}


def conditions(item, document, option, facts, reference):
    linked = matched_facts(document, facts)
    decision = document["review"]
    if document["verification_status"] == "requires_review":
        return "requires_review", ["Resolve the company PDF review note."]
    issue, expiry = day(document["issue_date"]), day(document["expiry_date"])
    if reference and issue and issue > reference:
        return "requires_review", ["The supporting PDF was issued after the applicable reference date."]
    if expiry and not reference:
        return "requires_review", ["Resolve the reference date for this expiring document."]
    if expiry and reference and expiry < reference:
        return "expired", [f"Evidence expired before {reference}."]
    if item["validity_required"]:
        if not reference:
            return "requires_review", ["Resolve the applicable tender reference date."]
        if not issue or issue > reference or not expiry:
            return "requires_review", ["Confirm that the document was valid at the applicable date."]
        if item.get("validity_condition") and not decision.get("validity_confirmed"):
            return "available_unverified", ["Confirm the full validity condition against the tender."]
    if option == "certification" and item.get("standard"):
        matches = [fact["data"] for fact in linked if fact["kind"] == "certifications"]
        wanted = label(item["standard"])
        certificates = []
        for cert in matches:
            standards = {label(cert.get(key)) for key in ("name", "standard")}
            if any(f"{value} {label(cert.get('version'))}" == wanted for value in standards if value):
                standards.add(wanted)
            if any(f"{value} level {label(cert.get('level')).removeprefix('level ')}" == wanted for value in standards if value):
                standards.add(wanted)
            if wanted in standards and (not item["scope"] or label(cert.get("scope")) == label(item["scope"])):
                certificates.append(cert)
        if not certificates:
            return "requires_review", ["Link a company certification with the exact standard, version and scope."]
        if reference and not any(day(cert["issue_date"]) and day(cert["issue_date"]) <= reference and day(cert["expiry_date"])
                                 and day(cert["expiry_date"]) >= reference for cert in certificates):
            if all(day(cert["expiry_date"]) and day(cert["expiry_date"]) < reference for cert in certificates):
                return "expired", ["The linked certification expired before the applicable date."]
            return "requires_review", ["Verify the issue and expiry dates of the linked certification."]
    if option in {"pan", "tin", "gst", "service_tax", "incorporation"}:
        recorded = [fact["data"] for fact in linked if fact["kind"] == "registrations"]
        if recorded and not any(option in canonical_keys(row.get("registration_type")) for row in recorded):
            return "requires_review", ["The linked registration has a different type."]
    authority = item["authority"]
    if option == "audited_statements" and "turnover_certificate" in item["alternatives"] and authority == "Chartered Accountant":
        authority = None
    if authority and label(document.get("issuing_authority")) != label(authority):
        return "requires_review", [f"Verify the issuing authority: {authority}."]
    issues = []
    if item.get("context_required") and not decision.get("scope_confirmed"):
        issues.append("Confirm the required project and client scope against the cited clause.")
    for field, title in (
        ("signature", "required signature"), ("attestation", "required attestation"),
        ("certification", "required certification"), ("format", "required format"),
    ):
        if field == "certification" and option == "audited_statements" and "turnover_certificate" in item["alternatives"]:
            continue
        if item[field] and not decision.get(field + "_confirmed"):
            issues.append(f"Confirm the {title}.")
    if option == "audited_statements" and any(row["kind"] == "financials" and row["data"]["audited_status"] == "unaudited" for row in linked):
        return "requires_review", ["A linked year is recorded as unaudited."]
    if document["verification_status"] != "verified":
        issues.append("Review the uploaded PDF and record its evidence verification status.")
    return ("available_unverified", issues) if issues else ("ready", [])


def option_result(item, option, candidates, snapshot, reference):
    all_periods = set(item["periods"])
    rows, covered, verified, notices = [], set(), set(), []
    for doc in candidates:
        if option not in doc["matching_keys"] and doc["review"].get("option") != option:
            continue
        state, issues = conditions(item, doc, option, snapshot["facts"], reference)
        periods = set(document_periods(doc, snapshot["facts"]))
        # Periods entered during manual review are explicit, never inferred from PDF names.
        periods.update(doc["review"].get("periods", ()))
        if all_periods and state in {"ready", "available_unverified"}:
            covered.update(periods & all_periods)
            if state == "ready":
                verified.update(periods & all_periods)
        rows.append({"id": doc["id"], "name": doc["original_filename"], "status": state, "periods": sorted(periods),
                     "verification_status": doc["verification_status"], "manual": doc["manual"], "issues": issues,
                     "source_page": doc["review"].get("source_page"), "option": option})
        notices.extend(issues)
    if not rows:
        state = "preparation_required" if item["tender_specific"] else "missing"
    elif all_periods:
        if all_periods <= verified:
            state = "ready"
        elif all_periods <= covered:
            state = "available_unverified"
        elif covered or any(row["status"] in {"ready", "available_unverified"} for row in rows):
            state = "incomplete"
        else:
            state = next(value for value in PRIORITY if any(row["status"] == value for row in rows))
    else:
        state = next(value for value in PRIORITY if any(row["status"] == value for row in rows))
    return {"status": state, "matches": rows, "missing_periods": sorted(all_periods - covered),
            "unverified_periods": sorted(covered - verified), "issues": list(dict.fromkeys(notices)), "option": option}


def compatible_exemption(item, snapshot, reference):
    if not {"emd", "tender_fee"}.intersection(item["alternatives"]) or not reference or not item["exemptions"]:
        return False
    if not any(re.search(r"\b(?:NSIC|SSI)\b", clause, re.I) for clause in item["exemptions"]):
        return False
    valid = {row["id"] for row in snapshot["facts"] if row["kind"] == "registrations"
             and label(row["data"]["registration_type"]) in {"nsic", "ssi", "national small industries corporation", "small scale industry"}
             and row["data"]["verification_status"] == "verified" and day(row["data"]["issue_date"])
             and day(row["data"]["issue_date"]) <= reference and day(row["data"]["expiry_date"]) and day(row["data"]["expiry_date"]) >= reference}
    return any(valid.intersection(doc.get("fact_ids", [])) and doc["verification_status"] == "verified"
               and day(doc["issue_date"]) and day(doc["issue_date"]) <= reference
               and day(doc["expiry_date"]) and day(doc["expiry_date"]) >= reference for doc in snapshot["evidence"])


def assess_requirement(item, snapshot, reference):
    if item["stage"] == "post_award":
        return dict(status="not_applicable", matches=[], missing_periods=[], issues=["Post-award obligation."], option=None)
    review = snapshot["reviews"].get(str(item["id"]))
    links = snapshot["decisions"].get(str(item["id"]), {})
    candidates = list(suggested(item, snapshot["evidence"], links))
    options = [option_result(item, option, candidates, snapshot, reference) for option in item["alternatives"]]
    mode = item.get("alternative_mode")
    if mode == "unresolved" and review:
        mode = review.get("alternative_mode") or mode
    best = (max if mode == "all" else min)(options, key=lambda result: (PRIORITY.index(result["status"]), len(result["missing_periods"])))
    details = best | {"matches": [match for option in options for match in option["matches"]],
                      "alternatives": [{"option": opt["option"], "status": opt["status"]} for opt in options]}
    if compatible_exemption(item, snapshot, reference):
        details.update(status="not_applicable", issues=["Verified dated evidence establishes the stated exemption."])
    elif mode == "unresolved":
        details.update(status="requires_review", issues=["Confirm whether the listed documents are alternatives or must all be supplied."])
    elif item["verification_status"] != "verified" and not review:
        details.update(status="requires_review", issues=[item["review_reason"] or "Review the cited requirement."])
    elif item["conditions"] and not review:
        details.update(status="requires_review", issues=["Review the applicability condition against the cited source."])
    elif item["period_condition"] and not item["periods"]:
        details.update(status="requires_review", issues=["Resolve the relative period before treating evidence as complete."])
    elif item["validity_required"] and reference is None:
        details.update(status="requires_review", issues=["The applicable tender reference date is unresolved."])
    return details


def period_for(item, facts, reference):
    text = (item["period_condition"] or "").casefold()
    if not reference or item["periods"] or "financial year" not in text:
        return item
    ends = {day(row["data"].get("period_end")) for row in facts if row["kind"] == "financials"}
    calendar_ends = {(value.month, value.day) for value in ends if value and value <= reference}
    if len(calendar_ends) != 1:
        return item
    match = re.search(r"\b(?:last|previous|preceding|prior)\s+(?:(\d+|[a-z]+)\s+)?financial\s+years?\b", text)
    if not match:
        return item
    count = number(match[1]) if match[1] else 1
    if not count or count > 30 or reference.year <= count + 1:
        return item
    month, end_day = calendar_ends.pop()
    try:
        cutoff = date(reference.year, month, end_day)
    except ValueError:
        return item
    end = cutoff if cutoff <= reference else prior_years(cutoff, 1)
    if month == 12 and end_day == 31:
        # Calendar year labels cannot be inferred from a fiscal-year pair.
        return item
    return item | {"periods": [f"{year-1}-{year}" for year in range(end.year - count + 1, end.year + 1)]}


def evaluate(snapshot):
    from amendment_impact import deadline_reference, tied_to_submission
    from assessment_rules import DATE

    versions = [item for item in snapshot.get("requirement_versions", []) if item["domain"] == "reference"]
    original_deadline = versions[0]["before"]["value"] if versions else snapshot["deadline"]
    reference, basis = reference_date(snapshot["analysis"], original_deadline)
    amended = day(deadline_reference(snapshot["analysis"], versions))
    rows = []
    for item in snapshot["requirements"]:
        explicit = set(re.findall(rf"\bas (?:of|on)\s+({DATE})", item["wording"], re.I))
        if explicit:
            applicable_date = day(next(iter(explicit))) if len(explicit) == 1 else None
        else:
            applicable_date = amended if versions and tied_to_submission(item["wording"]) else reference
        item = period_for(item, snapshot["facts"], applicable_date)
        manual = snapshot["reviews"].get(str(item["id"]))
        if manual and manual.get("mandatory") and item["mandatory"] == "unknown":
            item = item | {"mandatory": manual["mandatory"]}
        details = assess_requirement(item, snapshot, applicable_date)
        explanation = {
            "ready": "Verified evidence covers the required document and known conditions.",
            "missing": "No matching evidence is on file.", "preparation_required": "Prepare this tender-specific document.",
            "incomplete": "The available evidence covers only part of the required period.",
            "available_unverified": "Evidence is available and needs verification or condition checks.",
            "expired": "The evidence was expired at the applicable date.",
            "requires_review": "Review the source or supporting facts before relying on this requirement.",
            "not_applicable": "The submission requirement does not apply based on the recorded context.",
        }[details["status"]]
        rows.append({"requirement_id": item["id"], "requirement": item, **details, "explanation": explanation,
                     **({"reference_date": str(applicable_date) if applicable_date else None} if versions else {})})
    applicable = [row for row in rows if row["status"] != "not_applicable"]
    mandatory = [row for row in applicable if row["requirement"]["mandatory"] == "mandatory" or
                 (row["requirement"]["mandatory"] == "conditional" and str(row["requirement_id"]) in snapshot["reviews"])]
    provisional = snapshot["coverage"] != "complete" or any(
        row["status"] == "requires_review" and row["requirement"]["mandatory"] != "optional"
        or row["requirement"]["mandatory"] == "unknown"
        or row["requirement"]["mandatory"] == "conditional" and str(row["requirement_id"]) not in snapshot["reviews"]
        for row in applicable
    )
    ready_count = sum(row["status"] == "ready" for row in mandatory)
    percentage = (100 * ready_count) // len(mandatory) if mandatory else None
    show_percentage = None if provisional and percentage == 100 else percentage
    summary = {"counts": {state: sum(row["status"] == state for row in rows) for state in STATES},
               "applicable": len(applicable), "mandatory": len(mandatory), "mandatory_ready": ready_count,
               "missing_mandatory": sum(row["status"] == "missing" for row in mandatory),
               "percentage": show_percentage, "provisional": provisional, "reference_date": str(reference) if reference else None,
               "reference_basis": basis, "coverage": snapshot["coverage"], "engine_version": VERSION}
    return summary, rows


def task_specs(row):
    requirement = row["requirement"]
    name = requirement["name"]
    status = row["status"]
    if status in {"ready", "not_applicable"} or (requirement["mandatory"] == "optional" and status in {"missing", "preparation_required"}):
        return []
    if row["missing_periods"] and status in {"missing", "incomplete"}:
        return [(f"period:{period}", f"Obtain {name.lower()} for FY {period}") for period in row["missing_periods"]]
    if status == "available_unverified":
        issues = [("signature", "Confirm required signature"), ("attestation", "Confirm required attestation"),
                  ("certification", "Confirm required certification"), ("format", "Confirm required format")]
        actions = [(code, f"{title} for {name.lower()}") for code, title in issues if any(code in issue.casefold() for issue in row["issues"])]
        return actions or [("verify", f"Review uploaded {name.lower()}")]
    label_text = {"missing": "Obtain", "expired": "Replace expired", "incomplete": "Complete evidence for",
                  "requires_review": "Review submission requirement for", "preparation_required": "Prepare signed" if requirement["signature"] else "Prepare"}[status]
    return [(status, f"{label_text} {name.lower()}")]
