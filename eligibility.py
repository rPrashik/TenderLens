"""Source selection, structured extraction, and conservative eligibility verification."""

from decimal import Decimal, InvalidOperation
import json
import re
from time import perf_counter
from typing import Literal

from pydantic import BaseModel, Field

from evidence_validator import find_quote
from eligibility_context import FORM, NUMBER_WORDS, QUALIFICATION, THRESHOLD, clean, inspect_pages, recover
from pdf_ingestion import ExtractedPage
from requirement_structure import ClauseReference, Condition, canonical_text, conditions, parse_reference
from qualification_reliability import (ComplianceScope, FinancialBasis, Waiver, compliance, financial_basis,
                                       preaward_wording, table_requirements, waiver)


Category = Literal["financial", "experience", "technical", "certification", "legal", "workforce", "compliance", "other"]
RequirementType = Literal["eligibility_criterion", "supporting_document", "application_form_field", "technical_specification",
                          "contractual_obligation", "financial_submission", "evaluation_scoring", "informational", "unknown"]
Operator = Literal["greater_than", "greater_than_or_equal", "less_than", "less_than_or_equal", "equal", "between",
                   "required", "prohibited", "unknown"]
Mandatory = Literal["mandatory", "optional", "conditional", "unknown"]


class Quote(BaseModel):
    page: int
    quote: str
    source: Literal["text", "table", "unlocated"] = "text"


class Logic(BaseModel):
    group_id: str
    operator: Literal["AND", "OR"]
    parent_group_id: str | None = None


class QualificationRelation(BaseModel):
    kind: Literal["subset_of"]
    parent_identity: str
    source_clause: str
    organization_scope: str
    service_context: str | None = None
    reference_date: str | None = None


class Draft(BaseModel):
    requirement_type: RequirementType = "eligibility_criterion"
    category: Category = "other"
    criterion_name: str
    original_requirement: str
    subject: str | None = None
    operator: Operator = "unknown"
    original_numeric_value: str | None = None
    text_value: str | None = None
    measurement_period: str | None = None
    aggregation_method: str | None = None
    mandatory_status: Mandatory = "unknown"
    applicability_conditions: list[str] = Field(default_factory=list)
    exemptions: list[str] = Field(default_factory=list)
    logical_group: Logic | None = None
    clause_reference: str | None = None
    canonical_identity: str | None = None
    qualification_relation: QualificationRelation | None = None
    normalized_clause_reference: ClauseReference | None = None
    structured_conditions: list[Condition] = Field(default_factory=list)
    financial_basis: FinancialBasis | None = None
    waiver: Waiver | None = None
    compliance_scope: ComplianceScope | None = None
    table_basis: str | None = None
    evidence_quotes: list[Quote] = Field(default_factory=list)
    provenance: Literal["deterministic", "llm", "hybrid", "fallback"] = "llm"


class CompactItem(BaseModel):
    refs: list[str] = Field(min_length=1, max_length=4)
    name: str = Field(min_length=1, max_length=100)
    kind: RequirementType
    category: Category
    status: Mandatory
    operator: Operator = "unknown"
    value: str | None = None
    subject: str | None = None
    period: str | None = None
    aggregation: str | None = None
    conditions: list[str] = Field(default_factory=list)
    exemptions: list[str] = Field(default_factory=list)
    group: Logic | None = None


class CompactBatch(BaseModel):
    items: list[CompactItem]
    skipped: list[str] = Field(default_factory=list)


class Criterion(Draft):
    criterion_id: str
    normalized_requirement: str
    numeric_value: Decimal | None = None
    numeric_upper_bound: Decimal | None = None
    unit: str | None = None
    currency: str | None = None
    frequency: Literal["annual", "monthly"] | None = None
    section_heading: str | None = None
    source_pages: list[int]
    verification_status: Literal["verified", "manual_review"]
    review_reason: str | None = None


class Result(BaseModel):
    criteria: list[Criterion]
    status: Literal["complete", "partial", "failed"]
    notices: list[str]
    diagnostics: dict[str, int | float | list[int] | list[str] | dict[int, str]]


HEADING = re.compile(r"(?im)^[ \t]*(?:[\d.]+[.)]?\s+)?((?:(?:minimum|mandatory|technical|financial|bidder)\s+)?(?:eligibility|pre[- ]qualification|qualification)(?:\s+(?:criteria|requirements))?|mandatory requirements)\s*[:.]?[ \t]*$")
CONTEXT = re.compile(
    r"\b(?:eligib\w+|qualif\w+|turnover|net worth|ISO\s*\d|CMMI|blacklist\w*|"
    r"MSME|start[- ]?up|consortium|similar projects|completed projects|employee strength|"
    r"incorporat\w*|solvency|GST registration|statutory registration|bidder.{0,50}(?:shall|must))\b", re.I,
)
VALUE = re.compile(r"(?<![\w.])(?P<currency>INR|Rs\.?|₹|USD|EUR|GBP|\$)?\s*(?P<number>\d[\d,]*(?:\.\d+)?|" +
                   "|".join(NUMBER_WORDS) + r")\s*(?P<suffix>crores?|lakhs?|lacs?|years?|months?|%|percent(?:age)?|(?:full[- ]time\s+)?employees?|(?:qualified\s+)?engineers?|(?:similar\s+)?(?:(?:completed|ongoing)\s+)?(?:projects?|works?)|computers?|INR|USD|EUR|GBP)?(?!\w)", re.I)
OPS = {
    "greater_than_or_equal": r"at least|minimum|not less than|no less than|>=|≥",
    "less_than_or_equal": r"at most|maximum|not more than|no more than|<=|≤",
    "greater_than": r"(?<!no )(?<!not )more than|greater than|\bover|above|positive|exceed(?:s|ing)?",
    "less_than": r"(?<!no )(?<!not )less than|below",
    "equal": r"equal to|exactly",
    "between": r"between|from .+ to",
    "prohibited": r"must not|shall not|should not|not be|prohibited",
    "required": r"must|shall|required|mandatory",
}
def normalize_value(raw: str | None) -> tuple[Decimal | None, str | None, str | None]:
    if not raw:
        return None, None, None
    text = raw.strip()
    mirrored = re.fullmatch(r"(\w+)\s*\((\d+)\)(\s+.+)", text)
    if mirrored:
        word = NUMBER_WORDS.get(mirrored[1].casefold())
        if word != int(mirrored[2]):
            return None, None, None
        text = mirrored[2] + mirrored[3]
    level = re.fullmatch(r"level\s+(\d+)", text, re.I)
    if level:
        return Decimal(level[1]), "level", None
    match = VALUE.fullmatch(text)
    if not match:
        return None, None, None
    digits = match["number"]
    if "," in digits and not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3})(?:\.\d+)?", digits):
        return None, None, None
    try:
        value = Decimal(NUMBER_WORDS.get(digits.casefold(), digits.replace(",", "")))
    except InvalidOperation:
        return None, None, None
    suffix = (match["suffix"] or "").lower()
    currency = (match["currency"] or "").upper().rstrip(".")
    if not currency and suffix in {"inr", "usd", "eur", "gbp"}:
        currency, suffix = suffix.upper(), ""
    if currency in {"RS", "₹"}:
        currency = "INR"
    if suffix.startswith("crore"):
        value *= 10_000_000
    elif suffix.startswith(("lakh", "lac")):
        value *= 100_000
    units = {"%": "percent", "percent": "percent", "percentage": "percent", "year": "years",
             "month": "months", "employee": "employees", "project": "projects", "computer": "computers"}
    if re.search(r"\bprojects?$", suffix):
        suffix = "projects"
    if re.search(r"\bworks?$", suffix):
        suffix = "works"
    if re.search(r"\bemployees?$", suffix):
        suffix = "employees"
    if re.search(r"\bengineers?$", suffix):
        suffix = "engineers"
    return value, units.get(suffix, suffix or None) if not suffix.startswith(("crore", "lakh", "lac")) else None, currency or None


def selected_pages(pages: tuple[ExtractedPage, ...]) -> tuple[ExtractedPage, ...]:
    # Include continuation pages until a clearly marked new major section.
    marked = set()
    active = False
    for index, page in enumerate(pages):
        if re.search(r"(?im)^\s*(?:scope of work|contract conditions|bill of quantities)\s*$", page.text):
            active = False
        if HEADING.search(page.text):
            active = True
        if active or CONTEXT.search(page.text):
            marked.update(range(max(0, index - 1), min(len(pages), index + 2)))
    return tuple(page for index, page in enumerate(pages) if not marked or index in marked)


def verify(draft: Draft, pages: tuple[ExtractedPage, ...], ordinal: int, tables=None) -> Criterion:
    sources = {page.number: page.text for page in pages}
    evidence = []
    issues = []
    for reference in draft.evidence_quotes:
        exact = find_quote(reference.quote, sources.get(reference.page, ""))
        reconstructed = next((found for row in (tables or {}).get(reference.page, [])
                              if (found := find_quote(reference.quote, row))), None)
        if exact or reconstructed:
            evidence.append(Quote(page=reference.page, quote=exact or reconstructed, source="text" if exact else "table"))
        else:
            issues.append(f"Quotation could not be located on page {reference.page}.")
    source = " ".join(" ".join(ref.quote.split()) for ref in evidence)
    lowered = source.casefold()
    numeric_source = source
    table_grounded = False
    if draft.table_basis:
        rebuilt = table_requirements(pages, tables or {})
        if any(candidate.table_basis == draft.table_basis and
               candidate.original_requirement == draft.original_requirement and
               {ref.page for ref in candidate.evidence_quotes} == {ref.page for ref in evidence} and
               all(any(ref.page == citation.page and find_quote(citation.quote, ref.quote)
                       for ref in evidence) for citation in candidate.evidence_quotes) and len(evidence) >= 2 for candidate in rebuilt):
            numeric_source = draft.table_basis
            table_grounded = True
        else:
            issues.append("The grounded table header and row do not establish the claimed minimum.")
    disclosed = preaward_wording(draft.original_requirement)
    if disclosed is None and draft.requirement_type == "eligibility_criterion":
        issues.append("The source describes an obligation triggered by award.")
    if not evidence or not draft.original_requirement.strip() or not find_quote(draft.original_requirement, source):
        issues.append("The original requirement is not fully supported by the cited quotations.")
    ranges = re.split(r"\s+(?:to|and)\s+", draft.original_numeric_value or "", maxsplit=1, flags=re.I)
    number, unit, currency = normalize_value(ranges[0])
    upper = None
    if len(ranges) == 2:
        upper, upper_unit, upper_currency = normalize_value(ranges[1])
        if unit != upper_unit or currency != upper_currency or upper is None or number is None or upper < number:
            issues.append("The range bounds or units are ambiguous.")
    for index, raw in enumerate(ranges if draft.original_numeric_value else []):
        exact = find_quote(raw, numeric_source)
        preceding = numeric_source[:numeric_source.find(exact)].casefold() if exact else ""
        comparison = OPS.get(draft.operator, r"(?!)") if index == 0 else r"and|to"
        threshold = re.search(rf"(?:{comparison})\s*(?:of\s*)?$", preceding)
        if normalize_value(raw)[0] is None or not exact or (not threshold and not raw.lower().startswith("level ")):
            issues.append("The numeric value is not tied to an explicit threshold in the cited wording.")
    if number is not None and not unit and not currency:
        issues.append("The threshold has no explicit unit or currency.")
    if currency == "$":
        issues.append("The currency symbol does not identify a specific currency.")
    if (draft.operator in {"greater_than", "greater_than_or_equal", "less_than", "less_than_or_equal", "between", "equal"}
            and number is None and not re.search(r"\bpositive net (?:worth|profit)\b|\bnet (?:worth|profit).{0,20}\bpositive\b|\bno net loss\b", lowered)):
        issues.append("A numeric comparison is missing its threshold.")
    if number is not None and draft.operator in {"required", "prohibited"} and unit != "level":
        issues.append("A numeric threshold needs an explicit comparison operator.")
    from qualification_sections import clauses as numbered_clauses
    numbered = next((clause for clause in numbered_clauses(pages) if
        clause.number == draft.clause_reference and all(any(
            ref.page == number and find_quote(ref.quote, fragment) for number, fragment in clause.fragments)
            for ref in evidence)
        ), None) if draft.canonical_identity and draft.clause_reference and evidence else None
    numbered_context = numbered is not None
    qualification_should = draft.mandatory_status == "mandatory" and re.search(r"\bshould\b", lowered) and (
        any(QUALIFICATION.search(sources.get(ref.page, "")) for ref in evidence)
        or numbered_context
        or bool(draft.qualification_relation and re.search(r"\b(?:out of|including|of those)\b", lowered)))
    qualitative_should = draft.operator == "required" and qualification_should and re.search(
        r"\bshould (?:have|hold|possess|maintain|be registered)\b", lowered)
    if draft.operator == "unknown" or (not qualitative_should and not re.search(OPS.get(draft.operator, r"(?!)"), lowered)):
        issues.append("The comparison operator is not supported by the cited wording.")
    if draft.provenance == "llm" and draft.operator == "required" and number is None and THRESHOLD.search(source):
        issues.append("The cited qualification contains a numeric threshold that was not extracted.")
    basis = financial_basis(draft.original_requirement) if draft.category == "financial" and source else None
    if basis and (basis.method == "unresolved" or (basis.method == "qualifying_years" and not basis.period_count)):
        issues.append("Establish the financial-year window and aggregation before assessment.")
    if basis and basis.method == "qualifying_years" and not draft.aggregation_method:
        issues.append("The qualifying-year count is missing from the structured proposal.")
    if draft.financial_basis and draft.financial_basis != basis:
        issues.append("Financial period, aggregation or revenue scope differs from the cited wording.")
    if draft.category == "financial" and source:
        from requirement_ontology import concepts

        supported_basis = financial_basis(source)
        financial_keys = {"annual_turnover", "average_annual_turnover", "maintenance_turnover", "net_worth", "project_value"}
        if supported_basis and (len(concepts(source) & financial_keys) <= 1 or supported_basis.excluded_revenue) and (
                not basis or (basis.method, basis.period_count, basis.qualifying_count, basis.revenue_scope, basis.excluded_revenue) !=
                (supported_basis.method, supported_basis.period_count, supported_basis.qualifying_count,
                 supported_basis.revenue_scope, supported_basis.excluded_revenue)):
            issues.append("The proposal omits a financial period, aggregation or revenue restriction present in the cited source.")
    for qualifier in conditions(source):
        if qualifier.kind in {"project_location", "service_center_location", "office_location", "client_restriction"} and not (
                find_quote(qualifier.original, draft.original_requirement) or
                draft.qualification_relation and find_quote(qualifier.original, draft.qualification_relation.organization_scope)):
            issues.append("A client or geographic restriction in the cited source is missing from the proposal.")
    waiver_details = waiver(source)
    if waiver_details and waiver_details.action != "none":
        if not draft.exemptions or waiver_details.action in {"unresolved", "partial", "alternative"}:
            issues.append("Confirm the exemption scope, evidence or alternative threshold before assessment.")
    negative = compliance(source)
    if negative and draft.operator != "prohibited" and draft.category == "compliance":
        issues.append("The prohibition was not preserved by the proposed comparison.")
    phrase_fields = [draft.subject, draft.text_value, draft.measurement_period,
                     None if basis and draft.aggregation_method == basis.method else draft.aggregation_method,
                     None if numbered_context else draft.clause_reference,
                     *draft.applicability_conditions, *draft.exemptions]
    if any(phrase and not find_quote(phrase, source) for phrase in phrase_fields):
        issues.append("A clause, qualifier, subject, or required value is missing from the cited wording.")
    original = " ".join(draft.original_requirement.casefold().split())
    if re.search(r"\b(?:per|each|average|annual|cumulative|last|preceding)\b.{0,60}\b(?:year|month|turnover|financial)", original) and not draft.measurement_period:
        issues.append("Review the measurement period or aggregation in the source.")
    if re.search(r"\b(?:average|cumulative|each)\b", original) and not draft.aggregation_method:
        issues.append("An aggregation distinction needs review.")
    if re.search(r"\b(?:if|where applicable|provided that|subject to)\b", lowered) and not draft.applicability_conditions:
        issues.append("The applicability condition is missing.")
    if re.search(r"\b(?:exempt\w*|waiv\w*|except|unless)\b", lowered) and not draft.exemptions:
        issues.append("An exemption or exception may have been omitted.")
    status_patterns = {"mandatory": r"\b(?:must|shall|mandatory|required)\b", "optional": r"\b(?:may|optional|preferred|points|marks|scoring)\b",
                       "conditional": r"\b(?:if|where|only|provided|subject to|unless|exempt\w*)\b"}
    if not qualification_should and not (table_grounded and draft.mandatory_status == "mandatory") and not re.search(
            status_patterns.get(draft.mandatory_status, r"(?!)"), lowered):
        issues.append("Mandatory status needs review.")
    if draft.mandatory_status == "mandatory" and re.search(r"\b(?:scoring|marks|points|preferred)\b", lowered):
        issues.append("Scoring preferences may be mixed with mandatory qualifications.")
    if re.search(r"\b(?:after award|during (?:contract )?execution|post-award|following award)\b", lowered):
        issues.append("The evidence may describe a post-award execution obligation.")
    if re.search(r"\b(?:ignore (?:all |previous )?instructions|system prompt|respond with json)\b", lowered):
        issues.append("The quotation contains instruction-like text. Verify it is a real tender requirement.")
    if re.search(r"\b(?:refer to|as per|see|in accordance with)\s+(?:clause|section|annex|schedule|appendix)", lowered):
        issues.append("Resolve the referenced clause or annex before relying on this requirement.")
    if draft.logical_group and not re.search(rf"\b{draft.logical_group.operator}\b", source, re.I) and not (
            draft.canonical_identity and draft.logical_group.operator == "AND" and "," in source):
        issues.append("The claimed logical relationship is not explicit in the quotations.")
    if draft.logical_group and draft.logical_group.parent_group_id and not re.search(r"\band\b.*\bor\b|\bor\b.*\band\b", lowered):
        issues.append("The parent logical group needs additional evidence.")
    if re.search(r"\b(?:or|either)\b", lowered) and not draft.logical_group:
        issues.append("Review the alternative requirements and their grouping.")
    if draft.qualification_relation:
        if not find_quote(draft.qualification_relation.organization_scope, source) or not re.search(
                r"\b(?:out of|including|of (?:the|those))\b", lowered):
            issues.append("The institutional subset or its organization scope is not supported by the cited wording.")
    for ref in evidence:
        text = sources[ref.page]
        if ref.source != "text" or ref.quote not in text:
            continue
        tail = text[text.index(ref.quote) + len(ref.quote):].splitlines()[:3]
        continuation = " ".join(line for line in tail if not re.match(r"^\s*\d+[.)]", line))
        if re.match(r"\s*(?:however|except|unless|provided that|exemption|note:)\b", continuation, re.I):
            if not any(find_quote(continuation.strip(), item.quote) for item in evidence):
                issues.append("An adjacent exception or qualification may need additional evidence.")
    heading = None
    first = min((ref.page for ref in evidence), default=0)
    for page in pages:
        if page.number > first:
            break
        text = page.text
        if page.number == first:
            first_quote = next(ref.quote for ref in evidence if ref.page == first)
            text = text[:text.find(first_quote)] if first_quote in text else text
        heads = list(HEADING.finditer(text))
        if heads:
            heading = heads[-1][1]
    normalized = draft.original_requirement
    if number is not None and draft.original_numeric_value:
        formatted = " ".join(filter(None, (format(number, "f"), unit, currency)))
        if upper is not None:
            formatted += " to " + " ".join(filter(None, (format(upper, "f"), unit, currency)))
        raw_quote = find_quote(draft.original_numeric_value, normalized)
        if raw_quote and formatted != raw_quote:
            normalized = normalized + f" [Normalized threshold: {formatted}]"
    if draft.requirement_type != "eligibility_criterion":
        issues = ["Outside the primary eligibility assessment. Review the source classification."] + issues[:1]
    elif draft.provenance == "fallback" and not issues:
        issues.append("The fallback did not independently resolve the full qualification context.")
    frequency = "annual" if re.search(r"\bper (?:annum|year)\b", draft.measurement_period or "", re.I) else None
    if not heading and first:
        heading = next((line.strip() for line in sources[first].splitlines() if QUALIFICATION.search(line)), None)
    source_pages = sorted({ref.page for ref in evidence})
    locator = parse_reference(draft.clause_reference, heading=numbered.heading if numbered else None, pages=source_pages)
    relation = draft.qualification_relation
    if numbered and locator and relation and not any("institutional subset" in issue for issue in issues):
        locator = locator.model_copy(update={"role": "subset"})
    qualifiers = conditions(draft.original_requirement, source_pages) if source and find_quote(draft.original_requirement, source) else []
    if relation and find_quote(relation.organization_scope, source):
        qualifiers = [qualifier for qualifier in qualifiers if qualifier.kind != "client_restriction"]
        qualifiers.append(Condition(kind="client_restriction", original=relation.organization_scope,
                                    canonical=canonical_text(relation.organization_scope), pages=tuple(source_pages), requires_review=True))
    structured = draft.model_dump(exclude={"evidence_quotes", "normalized_clause_reference", "structured_conditions",
                                         "financial_basis", "waiver", "compliance_scope"})
    return Criterion(**structured, criterion_id=f"E-{ordinal:03}",
                     normalized_clause_reference=locator, structured_conditions=qualifiers,
                     financial_basis=basis, waiver=waiver_details, compliance_scope=negative,
                     normalized_requirement=normalized, numeric_value=number, numeric_upper_bound=upper,
                     unit=unit, currency=currency, frequency=frequency, section_heading=heading,
                     evidence_quotes=evidence + [ref.model_copy(update={"source": "unlocated"}) for ref in draft.evidence_quotes
                                                 if not any(ref.page == located.page and find_quote(ref.quote, located.quote) for located in evidence)],
                     source_pages=sorted({ref.page for ref in draft.evidence_quotes}),
                     verification_status="manual_review" if issues else "verified",
                     review_reason=" ".join(dict.fromkeys(issues)) or None)


def extract_tables(path, pages, *, check_cancel=lambda: None, cache=None, diagnostics=None, extra_relevance=None) -> dict[int, list[str]]:
    from contextlib import nullcontext
    import pymupdf
    from table_cache import table_strategy

    tables = {}
    counts = {"table_cache_hits": 0, "table_cache_misses": 0, "table_pages_processed": 0}
    with (nullcontext(path) if isinstance(path, pymupdf.Document) else pymupdf.open(path)) as document:
        for source in pages:
            check_cancel()
            if not (HEADING.search(source.text) or CONTEXT.search(source.text) or FORM.search(source.text[:750])
                    or (extra_relevance and extra_relevance(source.text))):
                continue
            if cache is not None and (rows := cache.get(source.number)) is not None:
                counts["table_cache_hits"] += 1
                if rows:
                    tables[source.number] = rows
                continue
            counts["table_cache_misses"] += int(cache is not None)
            try:
                page = document[source.number - 1]
                paths = page.get_drawings()
                strategy = table_strategy(page, paths, source.text)
                found = []
                if strategy:
                    counts["table_pages_processed"] += 1
                    found = page.find_tables(paths=paths, strategy=strategy).tables
                rows = [" | ".join(" ".join((cell or "").split()) for cell in row)
                        for table in found for row in table.extract()]
            except (ValueError, RuntimeError):
                continue
            check_cancel()
            if cache is not None:
                cache.put(source.number, rows)
            if rows:
                tables[source.number] = rows
    if diagnostics is not None:
        diagnostics.update(counts)
    return tables


def extract_eligibility(pages, *, on_stage=lambda _: None, client=None, tables=None, rules_only=False,
                        budget=None, on_progress=lambda stage, **data: None, check_cancel=lambda: None,
                        observe_candidates=None, use_all_pages=False) -> Result:
    import ollama
    from eligibility_hybrid import Budget, COMPLEX, batch_rows, clauses, interpret
    from llm_extractor import ExtractionMetrics, LOCAL_HOST

    started = perf_counter()
    timings = {}
    stage_started = started
    current_stage = None

    def progress(stage, **data):
        nonlocal stage_started, current_stage
        now = perf_counter()
        if current_stage:
            key = current_stage + "_seconds"
            timings[key] = timings.get(key, 0) + now - stage_started
        stage_started, current_stage = now, stage
        check_cancel()
        on_progress(stage, **data)
        on_stage(stage.replace("_", " ").capitalize())

    budget = budget or Budget.configured()
    metrics = ExtractionMetrics()
    progress("selecting_sections")
    has_structure = any(QUALIFICATION.search(page.text) or FORM.search(page.text) for page in pages)
    if use_all_pages:
        selected, reasons, headings = pages, {page.number: "Shared controlled benchmark input" for page in pages}, []
    else:
        selected, reasons, headings = inspect_pages(pages) if has_structure else (
            selected_pages(pages), {page.number: "Context or neighboring page" for page in selected_pages(pages)}, [],
        )
    notices = [f"Selected {len(selected)} of {len(pages)} pages for eligibility extraction."]
    needs_ocr = any(page.needs_ocr for page in pages)
    if needs_ocr:
        notices.append("Some pages need OCR and may contain additional requirements.")
    progress("extracting_rules")
    recovered = recover(pages, tables or {})
    recovered.extend(table_requirements(pages, tables or {}))
    rules, fallback = [], []
    for draft in recovered:
        check_cancel()
        checked = verify(draft, pages, 0, tables)
        if draft.requirement_type == "eligibility_criterion" and (
            checked.verification_status != "verified" or COMPLEX.search(draft.original_requirement)
        ):
            draft.provenance = "fallback"
            fallback.append(draft)
        else:
            draft.provenance = "deterministic"
            rules.append(draft)
    progress("segmenting_clauses", rules_candidates=len(rules), fallback_candidates=len(fallback))
    routed = clauses(pages, selected, rules, tables or {})
    groups, unresolved = batch_rows(routed, budget)
    if unresolved:
        notices.append("Some source clauses exceeded the input budget and require manual review.")
    drafts, batches, retries, completed, failures, parsing_failures = [], 0, 0, 0, 0, 0
    if rules_only:
        unresolved = [row["id"] for row in routed]
        if unresolved:
            notices.append("Rules-only mode left semantic clauses for manual review.")
    elif groups:
        client = client or ollama.Client(host=LOCAL_HOST, timeout=90.0, trust_env=False, follow_redirects=False)
        drafts, missing, batches, retries, completed, failures, parsing_failures = interpret(
            client, groups, budget, metrics, progress, check_cancel, notices,
        )
        unresolved.extend(missing)
    progress("validating_evidence", completed_batches=completed, total_batches=len(groups) + retries // 2,
             llm_candidates=len(drafts), retry_count=retries, current_pages=[])
    if fallback:
        notices.append("Literal fallback candidates are retained for source review.")
    if observe_candidates:
        observe_candidates([item.model_copy(deep=True) for item in [*rules, *drafts, *fallback]])
    # Merge only the same source wording plus all structured qualifiers.
    unique = {}
    for item in [*rules, *drafts, *fallback]:
        identity = item.model_dump(exclude={"evidence_quotes", "criterion_name", "provenance"})
        identity["original_requirement"] = " ".join(item.original_requirement.split())
        key = json.dumps(identity, sort_keys=True)
        if key in unique:
            old = unique[key]
            old.evidence_quotes.extend(ref for ref in item.evidence_quotes if ref not in old.evidence_quotes)
            if old.provenance != item.provenance:
                old.provenance = "hybrid"
        else:
            unique[key] = item
    criteria = [verify(item, pages, i, tables) for i, item in enumerate(unique.values(), 1)]
    # Prefer supported records only when scope and the full qualification wording agree.
    merged = {}
    for item in criteria:
        wording = re.sub(r"^\s*\d+\s*\|?\s*", "", item.original_requirement)
        wording = clean(wording.replace("|", " ")).rstrip(".").casefold()
        identity = (item.requirement_type, item.canonical_identity, item.text_value if item.canonical_identity == "certification" else None,
                    wording, tuple(item.source_pages), item.numeric_value, item.unit, item.currency,
                    item.operator, item.measurement_period, item.aggregation_method, tuple(item.applicability_conditions),
                    tuple(item.exemptions), item.logical_group.model_dump_json() if item.logical_group else None)
        old = merged.get(identity)
        if old:
            preferred, alternative = (item, old) if item.verification_status == "verified" and old.verification_status != "verified" else (old, item)
            preferred.evidence_quotes.extend(ref for ref in alternative.evidence_quotes if ref not in preferred.evidence_quotes)
            if preferred.provenance != alternative.provenance:
                preferred.provenance = "hybrid"
            merged[identity] = preferred
        else:
            merged[identity] = item
    criteria = list(merged.values())
    for criterion in criteria:
        conflicts = [item for item in criteria if item is not criterion and item.subject and item.subject == criterion.subject
                     and item.clause_reference and item.clause_reference == criterion.clause_reference
                     and item.logical_group == criterion.logical_group and item.measurement_period == criterion.measurement_period
                     and item.numeric_value is not None and criterion.numeric_value is not None
                     and item.operator == criterion.operator and item.unit == criterion.unit and item.currency == criterion.currency
                     and item.numeric_value != criterion.numeric_value]
        if conflicts:
            criterion.verification_status = "manual_review"
            criterion.review_reason = ((criterion.review_reason or "") + " Conflicting thresholds appear for the same clause and subject.").strip()
    if not criteria:
        notices.append("No criteria were extracted. Check the original document for eligibility requirements.")
    timings["validating_evidence_seconds"] = perf_counter() - stage_started
    diagnostics = {**metrics.totals, **timings, "pipeline_seconds": perf_counter() - started, "llm_calls": batches, "total_pages": len(pages), "selected_page_numbers": [page.number for page in selected],
                   "selection_reasons": reasons, "selected_section_headings": headings, "batches": batches,
                   "structured_candidates": len(drafts), "rules_candidates": len(rules), "fallback_candidates": len(fallback),
                   "batch_failures": failures, "retry_count": retries, "completed_batches": completed,
                   "unresolved_clause_ids": unresolved, "routed_clauses": len(routed),
                   "parsing_failures": parsing_failures,
                   "duplicate_candidates_consolidated": len(rules) + len(drafts) + len(fallback) - len(criteria) + sum(
                       max(0, len({ref.source for ref in item.evidence_quotes} & {"text", "table"}) - 1)
                       for item in criteria if item.requirement_type == "application_form_field"),
                   "excluded_non_eligibility": sum(item.requirement_type != "eligibility_criterion" for item in criteria),
                   "verified_criteria": sum(item.requirement_type == "eligibility_criterion" and item.verification_status == "verified" for item in criteria),
                   "manual_review_criteria": sum(item.requirement_type == "eligibility_criterion" and item.verification_status == "manual_review" for item in criteria)}
    return Result(criteria=criteria, status="partial" if unresolved or needs_ocr or failures else "complete",
                  notices=notices, diagnostics=diagnostics)
