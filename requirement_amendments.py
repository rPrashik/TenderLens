"""Conservative literal parsing and matching for operative requirement changes."""

from decimal import Decimal
from hashlib import sha256
import json
import re

from assessment_rules import FINANCIAL, PROJECT_RULES, WORKFORCE, day, label
from document_requirements import canonical_keys, extract_requirements
from eligibility import Criterion, normalize_value
from pdf_ingestion import ExtractedPage
from schemas import DocumentChange


CLAUSE = re.compile(r"^(?:clause|section|item)\s+([A-Za-z0-9]+(?:[.(-][A-Za-z0-9]+\)?)*)\s*[:–-]\s*", re.I)
TRANSITION = re.compile(r"^(?P<field>[^:]{2,150}):\s*(?:previous|existing|original)\s*[:=]\s*(?P<old>.+?)\s*[;|]\s*(?:revised|new)\s*[:=]\s*(?P<new>.+)$", re.I)
EXPLICIT = re.compile(r"^(?P<action>Add|Remove|Withdraw|Delete)\s+(?P<field>[^:]{2,150})\s*:\s*(?P<text>.+)$", re.I)
OPS = (
    ("greater_than_or_equal", r"at least|not less than|greater than or equal to|minimum(?: of)?|≥|>="),
    ("less_than_or_equal", r"at most|not more than|less than or equal to|maximum(?: of)?|≤|<="),
    ("greater_than", r"greater than|more than|over|>"),
    ("less_than", r"less than|below|<"),
    ("equal", r"exactly|equal to|="),
)
ELIGIBILITY = {
    **{key: ("financial", value) for key, value in FINANCIAL.items()},
    **{key: ("experience", value) for key, value in PROJECT_RULES.items()},
    **{key: ("workforce", key) for key in WORKFORCE},
    **{key: ("experience", key) for key in ("trade experience", "company age", "incorporation age", "business age")},
    "certification": ("certification", "certification"), "required certification": ("certification", "certification"),
    "certification validity": ("certification", "certification"),
    "firm or company registration": ("legal", "company_registration"),
    "legal registration": ("legal", "registration"),
    "technical capability": ("technical", "technical_capability"),
    "service location": ("technical", "service_location"),
}
CATEGORY = {"financial": "financial_eligibility", "experience": "experience_eligibility", "technical": "technical_eligibility",
            "workforce": "workforce_requirements", "legal": "legal_requirements", "certification": "certification_requirements"}


def key(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def clean(text):
    return " ".join(str(text or "").split())


def clean_clause(value):
    return label(value).replace("clause ", "")


def parse(quotation):
    text = clean(quotation).rstrip(".")
    clause = CLAUSE.match(text)
    text = text[clause.end():] if clause else text
    # A separately marked effective date is retained, rather than inferred from publication.
    effective = re.search(r"\s*;\s*effective (?:on|from)\s+(\d{4}-\d\d-\d\d)$", text, re.I)
    date = day(effective[1]) if effective else None
    if effective and not date:
        return None
    if effective:
        text = text[:effective.start()]
    operation = "modify"
    if verb := re.match(r"^(Replace|Modify|Clarify)\s+", text, re.I):
        operation = verb[1].casefold()
        text = text[verb.end():]
    previous = revised = None
    if match := TRANSITION.fullmatch(text):
        field, previous, revised = match["field"].strip(), match["old"].strip(), match["new"].strip()
    elif match := EXPLICIT.fullmatch(text):
        field = match["field"].strip()
        operation = "add" if match["action"].lower() == "add" else "remove"
        previous = match["text"].strip() if operation == "remove" else None
        revised = match["text"].strip() if operation == "add" else None
    else:
        return None
    revised_clause = None
    if revised and (renumber := CLAUSE.match(revised)):
        revised_clause = renumber[1]
        revised = revised[renumber.end():]
    return {"field": field, "previous_wording": previous, "revised_wording": revised, "operation": operation,
            "clause": clause[1] if clause else None, "revised_clause": revised_clause,
            "effective_date": date.isoformat() if date else None}


def identity(field):
    value = label(field)
    for prefix, category in (("exemption for ", "exemptions"), ("submission condition for ", "submission_conditions")):
        if value.startswith(prefix):
            subject = value.removeprefix(prefix)
            if subject in ELIGIBILITY and category == "exemptions":
                return "eligibility", category, ELIGIBILITY[subject][1]
            candidates = canonical_keys(subject)
            return ("documents", category, candidates[0]) if len(candidates) == 1 else ("unsupported", category, subject)
    # A document label may also occur inside an eligibility field. Exact field mappings take priority.
    if value in ELIGIBILITY:
        category, canonical = ELIGIBILITY[value]
        return "eligibility", CATEGORY[category], canonical
    if value.startswith(("exemption", "msme exemption", "startup exemption")):
        return "unsupported", "exemptions", value
    if value in {"submission conditions", "submission condition", "bid submission conditions"}:
        return "unsupported", "submission_conditions", value
    candidates = canonical_keys(field)
    if len(candidates) == 1:
        return "documents", "required_documents", candidates[0]
    return "unsupported", "other", value


def threshold(text):
    wording = clean(text)
    matched = None
    for operator, pattern in OPS:
        if match := re.search(rf"(?:^|\s)(?:{pattern})\s*(.+)$", wording, re.I):
            matched = operator, match[1]
            break
    operator, raw = matched if matched else (None, wording)
    # No trailing qualifier is silently dropped.
    value, unit, currency = normalize_value(raw)
    if value is None or not value.is_finite() or (not unit and not currency):
        return None
    return {"operator": operator, "numeric_value": format(value, "f"), "unit": unit, "currency": currency,
            "original_numeric_value": raw}


def numeric_equal(left, right):
    return left is not None and right is not None and Decimal(left) == Decimal(right)


def structured_threshold(item):
    return {name: item.get(name) for name in ("operator", "numeric_value", "unit", "currency", "measurement_period",
                                             "aggregation_method", "mandatory_status", "subject")}


def belongs(item, kind, field, canonical):
    if kind == "documents":
        return canonical == item["key"] or canonical in item["alternatives"]
    name = label(item["criterion_name"])
    field = label(field).removeprefix("exemption for ")
    if canonical == "certification":
        return item["category"] == "certification" and (name == label(field) or name == "required certification")
    return name in ELIGIBILITY and field in ELIGIBILITY and ELIGIBILITY[name] == ELIGIBILITY[field]


def target_id(item, kind):
    if kind == "documents":
        return item["semantic_key"]
    return key([item.get(field) for field in ("category", "criterion_name", "clause_reference", "subject",
                                             "measurement_period", "aggregation_method", "logical_group")])


def choose(items, proposal, selected=None):
    matches = [item for item in items if belongs(item, proposal["domain"], proposal["field"], proposal["canonical_field"])]
    if proposal["clause"]:
        matches = [item for item in matches if clean_clause(item.get("clause_reference")) == clean_clause(proposal["clause"])]
    if selected:
        matches = [item for item in matches if str(item.get("criterion_id", item.get("id"))) == str(selected)]
    return matches


def revised_criterion(item, proposal):
    if proposal["category"] == "exemptions":
        original = clean(item["original_requirement"]).rstrip(".")
        prior = clean(proposal["previous_wording"]).rstrip(".")
        new = clean(proposal["revised_wording"]).rstrip(".")
        suffix = r"\s*[.;]\s*((?:registered )?(?:MSMEs?|startups?) (?:are )?exempt(?: from this requirement)?)$"
        if original == prior and (match := re.fullmatch(re.escape(original) + suffix, new, re.I)):
            return item | {"exemptions": [match[1]]}, None
        if original == prior and (match := re.search(suffix, original, re.I)) and original[:match.start()] == new:
            return item | {"exemptions": []}, None
        return None, "Only an explicitly added or removed, source-backed MSME or startup exemption is supported."
    if label(proposal["field"]) == "certification validity" and item["category"] == "certification":
        from assessment_rules import DATE
        from amendment_impact import tied_to_submission
        original = clean(item.get("measurement_period"))
        updated = clean(proposal["revised_wording"])
        if clean(proposal["previous_wording"]) == original and (tied_to_submission(updated) or
                any(day(value) for value in re.findall(DATE, updated, re.I))):
            return item | {"measurement_period": updated}, None
        return None, "The certification cutoff has to match the original period and state an unambiguous revised cutoff."
    previous, revised = threshold(proposal["previous_wording"]), threshold(proposal["revised_wording"])
    if not previous or not revised:
        # A financial period change can be processed only with explicit comparable year ranges.
        from document_requirements import financial_years
        original = proposal["previous_wording"]
        updated = proposal["revised_wording"]
        if (item.get("measurement_period") and clean(original) == clean(item["measurement_period"])
                and len(financial_years(updated)) > 0 and item["category"] == "financial"):
            return item | {"measurement_period": updated}, None
        # A certification wording replacement has to carry a full named standard and operative text.
        if item["category"] == "certification" and clean(original) == clean(item["original_requirement"]):
            candidate = make_certification(proposal)
            if candidate:
                return item | {k: candidate[k] for k in ("text_value", "operator", "numeric_value", "unit")}, None
        return None, "The previous or revised structured value could not be verified with a supported rule."
    required = structured_threshold(item)
    if (not numeric_equal(required["numeric_value"], previous["numeric_value"])
            or any(required[name] != previous[name] for name in ("unit", "currency"))
            or (previous["operator"] and required["operator"] != previous["operator"])):
        return None, "The stated previous threshold conflicts with the current effective requirement."
    if any(required[name] != revised[name] for name in ("unit", "currency")):
        return None, "A unit or currency change needs manual review."
    operator = revised["operator"] or required["operator"]
    if not operator or operator not in {op for op, _ in OPS}:
        return None, "The revised comparison boundary is unsupported."
    if numeric_equal(required["numeric_value"], revised["numeric_value"]) and operator == required["operator"]:
        return None, "The revised requirement is already effective."
    return item | revised | {"operator": operator}, None


def make_certification(proposal):
    revised = proposal["revised_wording"] or ""
    cert = re.fullmatch(r"(?:the bidder (?:must|shall) (?:hold|submit|provide) (?:a )?)?(?:valid )?(ISO(?:/IEC)?\s*\d{4,5}(?::\d{4})?)(?: certification| certificate)?", revised, re.I)
    if not cert:
        return None
    return Criterion(
        criterion_id="A-" + str(proposal["amendment_id"]), criterion_name="Required certification", category="certification",
        operator="required", text_value=cert[1], original_requirement=revised, normalized_requirement=revised,
        mandatory_status="mandatory", clause_reference=proposal["revised_clause"] or proposal["clause"],
        source_pages=[proposal["source_page"]], verification_status="verified",
        evidence_quotes=[{"page": proposal["source_page"], "quote": proposal["evidence_quote"]}],
    ).model_dump(mode="json")


def document_draft(proposal):
    text = proposal["revised_wording"] or ""
    if not re.search(r"\b(?:must|shall|to be enclosed|required|mandatory)\b", text, re.I):
        return None
    result = extract_requirements((ExtractedPage(proposal["source_page"], text, False),), ask_model=False)
    rows = [row for row in result["requirements"] if row["verification_status"] == "verified" and row["stage"] != "post_award"]
    if len(rows) != 1:
        return None
    return rows[0] | {"clause_reference": proposal["revised_clause"] or proposal["clause"]}


def literal_candidates(pages):
    """Recover explicit clause operations even if the model omits them."""
    for page in pages:
        for text in page.text.splitlines():
            item = parse(text)
            if not item or identity(item["field"])[0] == "unsupported":
                continue
            yield DocumentChange(
                change_type="required_documents" if identity(item["field"])[0] == "documents" else "eligibility",
                field_name=item["field"], previous_value=item["previous_wording"], revised_value=item["revised_wording"],
                source_page=page.number, evidence_quote=text.strip(), scope="operative",
            )


def validate_literal(change):
    proposal = parse(change.evidence_quote)
    if not proposal or identity(proposal["field"])[0] == "unsupported":
        return False
    return (label(proposal["field"]) == label(change.field_name) and
            clean(proposal["previous_wording"]) == clean(change.previous_value) and
            clean(proposal["revised_wording"]) == clean(change.revised_value))
