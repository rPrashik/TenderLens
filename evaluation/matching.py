"""Deterministic, domain-aware comparison and one-to-one matching."""

from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
import re
import unicodedata

from amendment_comparison import normalize_deadline
from evidence_validator import find_quote
from field_normalization import canonical_field
from document_requirements import canonical_keys


ALIASES = {
    "annual turnover": "total turnover", "minimum turnover": "total turnover", "total annual turnover": "total turnover",
    "previous maintenance experience": "equipment maintenance volume", "on site technical capability": "on site maintenance expertise",
    "relevant trade experience": "trade experience",
}
QUALIFICATION_ALIASES = {
    "business experience": "trade experience",
    "firm registration": "firm or company registration",
    "company registration": "firm or company registration",
    "firm company registration": "firm or company registration",
    "amc turnover": "maintenance turnover",
    "annual maintenance contract turnover": "maintenance turnover",
    "equipment maintenance experience": "equipment maintenance volume",
    "prior maintenance experience": "equipment maintenance volume",
    "prior equipment maintenance experience": "equipment maintenance volume",
    "on site maintenance technical capability": "on site maintenance expertise",
    "on site technical expertise": "on site maintenance expertise",
}
DATE_FIELDS = {"document_date", "publication_date", "bid_submission_deadline", "download_deadline",
               "technical_bid_opening", "financial_bid_opening", "pre_bid_meeting_date", "submission_deadline",
               "bid_opening_datetime", "reference_date", "effective_date"}


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", str(value)).casefold().split())


def canonical(value, task):
    if task == "amendments" and (resolved := canonical_field(str(value))):
        return resolved
    if task == "documents":
        keys = canonical_keys(str(value).replace("_", " "))
        if len(keys) == 1:
            return keys[0].replace("_", " ")
    text = " ".join(re.findall(r"\w+", normalized(value).replace("_", " ")))
    if task == "eligibility" and text in QUALIFICATION_ALIASES:
        return QUALIFICATION_ALIASES[text]
    return ALIASES.get(text, text)


def decimal_value(value):
    raw = normalized(value)
    match = re.fullmatch(r"(?:inr\s*|rs\.?\s*|₹\s*)?([+-]?\d[\d,]*(?:\.\d+)?)\s*(lakh|lac|crore)?", raw)
    if not match:
        return None
    number = match[1]
    integral = number.split(".")[0].lstrip("+-")
    if "," in integral and not re.fullmatch(r"\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3}", integral):
        return None
    try:
        with localcontext() as context:
            context.prec = len(number) + 15
            return Decimal(number.replace(",", "")) * {None: 1, "lakh": 100000, "lac": 100000, "crore": 10000000}[match[2]]
    except InvalidOperation:
        return None


def date_key(value):
    if not isinstance(value, str):
        return None
    parsed = normalize_deadline(value)
    if not parsed:
        return None
    # Keep date-only, local time, and offset time separate. Seconds of zero are equivalent to minute precision.
    return ("offset" if isinstance(parsed, datetime) and parsed.tzinfo else "local" if isinstance(parsed, datetime) else "date", parsed)


def equivalent(expected, actual, field="", identity="", *, exact=False):
    if expected is None or actual is None or exact:
        return type(expected) is type(actual) and expected == actual
    if isinstance(expected, bool) or isinstance(actual, bool):
        return expected is actual
    identity = str(identity).replace(" ", "_")
    if field in {"numeric_value", "numeric_upper_bound"}:
        a, b = decimal_value(expected), decimal_value(actual)
        return a is not None and a == b
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return False
        remaining = list(actual)
        for value in expected:
            index = next((i for i, entry in enumerate(remaining) if equivalent(value, entry, field, identity)), None)
            if index is None:
                return False
            remaining.pop(index)
        return True
    if isinstance(expected, dict) and isinstance(actual, dict):
        return expected.keys() == actual.keys() and all(equivalent(expected[key], actual[key], key, identity) for key in expected)
    if field in DATE_FIELDS or (field in {"value", "previous_value", "revised_value"} and identity in DATE_FIELDS):
        a, b = date_key(expected), date_key(actual)
        return a is not None and a == b
    if field == "unit":
        units = {"year": "years", "computer": "computers", "employee": "employees", "project": "projects",
                 "yearly": "annual", "annually": "annual", "rupee": "inr", "rupees": "inr", "rs.": "inr", "₹": "inr"}
        return units.get(normalized(expected), normalized(expected)) == units.get(normalized(actual), normalized(actual))
    if field == "currency":
        units = {"rupees": "inr", "rs.": "inr", "₹": "inr"}
        return units.get(normalized(expected), normalized(expected)) == units.get(normalized(actual), normalized(actual))
    if field == "operator":
        operators = {"at least": "greater_than_or_equal", "at_least": "greater_than_or_equal", ">=": "greater_than_or_equal",
                     ">": "greater_than", "at most": "less_than_or_equal", "<=": "less_than_or_equal", "<": "less_than"}
        return operators.get(normalized(expected), normalized(expected)) == operators.get(normalized(actual), normalized(actual))
    return normalized(expected) == normalized(actual)


def check(truth, actual, field, identity):
    if truth.state in {"unannotated", "unresolved"}:
        return None
    if truth.state == "absent":
        return actual is None
    if truth.state == "conflicting":
        return isinstance(actual, dict) and actual.get("status") == "conflicting" and equivalent(
            truth.values, actual.get("values"), field, identity)
    if isinstance(actual, dict) and actual.get("status") == "conflicting":
        return False
    return any(equivalent(value, actual, field, identity) for value in truth.values)


def score_pair(item, prediction, task):
    if canonical(item.canonical, task) != canonical(prediction["canonical"], task):
        return None
    pages = {cite.page for cite in item.evidence}
    citations = prediction.get("citations", [])
    matching_page = any(ref["page"] in pages for ref in citations)
    matching_quote = any(ref["page"] == cite.page and (find_quote(cite.quote, ref["quote"]) or find_quote(ref["quote"], cite.quote))
                         for ref in citations for cite in item.evidence if ref.get("quote"))
    # Identification uses source identity, never label similarity or the attributes being evaluated.
    return 2 * bool(matching_quote) + bool(matching_page)


MATCHER_VERSIONS = ("strict-v1", "semantic-v2", "semantic-v2.1")


def semantic_score(item, prediction, task, pages):
    if task != "eligibility":
        return score_pair(item, prediction, task)
    from requirement_ontology import concepts, identity

    attributes = prediction.get("attributes", {})
    if attributes.get("requirement_type", "eligibility_criterion") != "eligibility_criterion":
        return None
    expected = identity(item.canonical)
    label = prediction["canonical"]
    named = concepts(label)
    if {"pan_registration", "gst_registration"} <= named:
        return None
    citations = [ref for ref in prediction.get("citations", []) if ref.get("quote") and
                 find_quote(ref["quote"], pages.get(ref["page"], ""))]
    overlapping = [ref for ref in citations if any(ref["page"] == quote.page and (
        find_quote(ref["quote"], quote.quote) or find_quote(quote.quote, ref["quote"])) for quote in item.evidence)]
    supported_context = " ".join(ref["quote"] for ref in overlapping)
    neutral = canonical(label, task) in {"experience", "minimum bidder experience", "bidder experience", "work experience"}
    observed = identity(label, supported_context if neutral else "")
    if expected and observed:
        if expected != observed:
            return None
        return 4 + bool(overlapping)
    return score_pair(item, prediction, task)


def certificate_names(text):
    return {normalized(value) for value in re.findall(
        r"\b(?:ISO(?:/IEC)?\s+\d+(?::\d{4})?|CMMI\s+Level\s+\d+)\b", text, re.I)}


def prediction_key(prediction, task):
    attrs = prediction.get("attributes", {})
    fields = ("category", "operator", "unit", "currency", "subject", "mandatory_status",
              "measurement_period", "aggregation_method", "text_value", "clause_reference",
              "applicability_conditions", "exemptions", "logical_group", "qualification_relation")
    from json import dumps
    from requirement_ontology import identity
    label = identity(prediction["canonical"]) or normalized(prediction["canonical"])
    labels = (label, *(dumps(attrs.get(field), sort_keys=True) for field in fields))
    amounts = tuple(decimal_value(attrs.get(field)) for field in ("numeric_value", "numeric_upper_bound"))
    citations = tuple(sorted({(ref["page"], normalized(ref["quote"])) for ref in prediction.get("citations", [])}))
    return labels + amounts + (citations,)


def semantic_score_v21(item, prediction, task, pages):
    from requirement_ontology import identity

    scored = semantic_score(item, prediction, task, pages)
    if task != "eligibility" or scored is None or identity(item.canonical) != "certification":
        return scored
    gold_text = item.attributes.get("text_value")
    expected = certificate_names(" ".join([item.canonical, *(str(value) for value in gold_text.values if value is not None)])) if gold_text else certificate_names(item.canonical)
    observed = certificate_names(prediction["canonical"] + " " + str(prediction["attributes"].get("text_value") or ""))
    return scored if not expected or len(observed) == 1 and observed <= expected else None


def match(items, predictions, task, *, matcher="strict-v1", pages=None):
    if matcher not in MATCHER_VERSIONS:
        raise ValueError(f"Unknown matcher version: {matcher}")
    links = {}
    candidates = {}
    choices = list(enumerate(predictions))
    if matcher == "semantic-v2.1" and task == "eligibility":
        unique = {}
        for position, prediction in choices:
            unique.setdefault(prediction_key(prediction, task), (position, prediction))
        choices = list(unique.values())
    for index, item in enumerate(items):
        ranked = []
        for position, prediction in choices:
            if matcher == "strict-v1":
                score = score_pair(item, prediction, task)
            else:
                scorer = semantic_score_v21 if matcher == "semantic-v2.1" else semantic_score
                score = scorer(item, prediction, task, pages or {})
            if score is not None:
                ranked.append((score, position))
        candidates[index] = sorted(ranked, key=lambda pair: (-pair[0], pair[1]))

    def assign(index, seen):
        for _, target in candidates[index]:
            if target not in links and target not in seen:
                links[target] = index
                return True
        for _, target in candidates[index]:
            if target in seen:
                continue
            seen.add(target)
            if assign(links[target], seen):
                links[target] = index
                return True
        return False

    for index in sorted(candidates, key=lambda i: (len(candidates[i]), -max((score for score, _ in candidates[i]), default=-1), i)):
        assign(index, set())
    return {index: target for target, index in links.items()}
