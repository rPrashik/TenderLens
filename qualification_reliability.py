"""Conservative, source-backed qualification details for the release freeze."""

import re
from typing import Literal

from pydantic import BaseModel


class FinancialBasis(BaseModel):
    method: Literal["average", "cumulative", "each", "qualifying_years", "unresolved"]
    period_count: int | None = None
    qualifying_count: int | None = None
    source: str
    revenue_scope: str | None = None
    excluded_revenue: str | None = None


class Waiver(BaseModel):
    action: Literal["full", "partial", "alternative", "none", "unresolved"]
    entity: str | None = None
    scope: str
    original: str
    proof_required: bool = False
    revised_threshold: str | None = None
    effective_period: str | None = None


class ComplianceScope(BaseModel):
    prohibited: str
    wording: str
    subject: str | None = None
    authority: str | None = None
    jurisdiction: str | None = None
    period: str | None = None
    exception: str | None = None
    declaration_required: bool = False


NUMWORDS = dict(zip("one two three four five six seven eight nine ten eleven twelve".split(), range(1, 13)))
COUNT = r"(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)"
AWARD = re.compile(r"\b(?:successful (?:bidder|tenderer|supplier)|(?:within .{0,40} )?(?:after|of|from|upon) (?:the )?(?:date of )?(?:contract )?award|post[- ]award|during (?:the )?(?:contract|service) execution)\b", re.I)
QUALIFIED_HEADING = re.compile(r"\b(?:eligibility (?:criteria|conditions|parameters)|pre[- ]qualification|minimum (?:bidder )?qualifications)\b", re.I)
WAIVER_TEXT = re.compile(r"\b(?:unless|except (?:where|for)|provided that|(?:no )?exemption|(?:are|is|will be|may be) exempt|relaxation|(?:may|can) submit .{0,55} instead)\b", re.I)
PROHIBITION = re.compile(
    r"\b(?:must|shall|should)\s+(?:not\s+(?:(?:have been|be|have)\s+)?|have no\s+)"
    r"(blacklist\w*|debar\w*|insolven\w*|(?:applicable |pending )?legal proceedings|(?:disqualifying )?conflicts? of interest)\b"
    r"|\bno\s+(applicable legal proceedings|disqualifying conflicts? of interest)\b", re.I)


def quantity(text):
    return int(text) if text.isdecimal() else NUMWORDS[text.casefold()]


def financial_basis(text):
    if not re.search(r"\b(?:turnover|net worth|net profit|net loss|profitability)\b", text, re.I):
        return None
    selected = re.search(rf"\b(?:any|at least)\s+(?P<count>{COUNT})\s+(?:of|out of)\s+(?:the )?"
                         rf"(?:(?:last|preceding|previous)\s+)?(?P<periods>{COUNT})\s+(?:financial\s+)?years?\b", text, re.I)
    year_text = re.search(rf"\b(?:(?:last|preceding|previous|over|each of|during)\s+)+(?:the\s+)?"
                          rf"(?P<years>{COUNT})\s+(?:(?:preceding|previous)\s+)?financial years?\b", text, re.I)
    if not year_text:
        year_text = re.search(rf"\b(?P<years>{COUNT})\s+(?:preceding |previous )?financial years?\b", text, re.I)
    periods = quantity(year_text["years"]) if year_text else None
    average = bool(re.search(r"\baverage\b", text, re.I))
    cumulative = bool(re.search(r"\b(?:cumulative|combined|aggregate)\b", text, re.I))
    each = bool(re.search(r"\b(?:each (?:of|financial year)|per annum|per financial year|every financial year)\b", text, re.I))
    any_year = re.search(r"\bany (?:one|1) (?:applicable )?financial year\b", text, re.I)
    minimum_count = None
    if selected and not (average or cumulative or each):
        minimum_count, periods = quantity(selected["count"]), quantity(selected["periods"])
        method = "qualifying_years" if 0 < minimum_count <= periods else "unresolved"
    elif any_year and not (average or cumulative or each):
        method, minimum_count = "qualifying_years", 1
    elif sum((average, cumulative, each)) > 1 or selected:
        method = "unresolved"
    else:
        method = "average" if average else "cumulative" if cumulative else "each" if each else "unresolved"
    if method == "unresolved" and not (year_text or selected or any_year):
        return None
    scope = re.search(r"\bturnover\s+(?:from|attributable to|relating to|in respect of)\s+(.+?)(?=\s+(?:excluding|of at least|of more than|must|shall)|[.;]|$)", text, re.I)
    excluded = re.search(r"\bexcluding\s+([^.;]+)", text, re.I)
    source = (selected or year_text or any_year)
    return FinancialBasis(method=method, period_count=periods, qualifying_count=minimum_count,
                          source=source[0] if source else text, revenue_scope=scope[1] if scope else None,
                          excluded_revenue=excluded[1] if excluded else None)


def waiver(text):
    marker = WAIVER_TEXT.search(text)
    if not marker:
        return None
    original = text[marker.start():].strip()
    entity = re.search(r"\b(?:registered\s+)?(?:MSMEs?|startups?|government (?:organisations?|organizations?|entities|departments))\b", text, re.I)
    scope = "emd" if re.search(r"\b(?:EMD|earnest money)\b", original, re.I) else "turnover" if re.search(r"\bturnover\b", original, re.I) else (
        "experience" if re.search(r"\bexperience\b", original, re.I) else "unspecified")
    if scope == "unspecified" and re.search(r"\b(?:EMD|earnest money)\s+(?:exemption|waiver)\b", text, re.I):
        scope = "emd"
    threshold = re.search(r"\b(?:reduced to|relaxed to|instead meet)\s+([^.;]+?)(?=\s+(?:if|upon|subject to|during|for (?:turnover|experience))\b|[.;]|$)", original, re.I)
    proof = bool(re.search(r"\b(?:proof|documentary evidence|certificate|registration evidence)\b", original, re.I))
    effective = re.search(r"\b(?:during|until|effective from)\s+([^.;]+)", original, re.I)
    action = ("none" if re.search(r"\b(?:no exemption|not exempt)\b", original, re.I) else
              "partial" if threshold else "alternative" if re.search(r"\binstead\b", original, re.I) else
              "full" if re.search(r"\b(?:exempt|waived)\b", original, re.I) and entity and scope != "unspecified" else "unresolved")
    return Waiver(action=action, entity=entity[0] if entity else None, scope=scope, original=original,
                  proof_required=proof, revised_threshold=threshold[1] if threshold else None,
                  effective_period=effective[1] if effective else None)


def compliance(text):
    match = PROHIBITION.search(text)
    if not match:
        return None
    condition = (match[1] or match[2]).casefold()
    authority = re.search(r"\bby\s+([^.;]+?)(?=\s+(?:within|during|in the last|unless|except)\b|[.;]|$)", text, re.I)
    period = re.search(rf"\b(?:within|during|in)\s+(?:the\s+)?(?:(?:previous|last|preceding)\s+)?{COUNT}\s+years?\b", text, re.I)
    exception = re.search(r"\b(?:unless|except)\s+([^.;]+)", text, re.I)
    subject = re.search(r"\b(?:bidder|firm(?:/agency)?|supplier|company|tenderer)\b", text, re.I)
    jurisdiction = re.search(r"\b(?:jurisdiction of|courts? of|courts? in)\s+([^.;]+?)(?=\s+(?:within|during|unless|except)\b|[.;]|$)", text, re.I)
    return ComplianceScope(prohibited=condition, wording=text, subject=subject[0] if subject else None,
                           authority=authority[1] if authority else None, jurisdiction=jurisdiction[1] if jurisdiction else None,
                           period=period[0] if period else None, exception=exception[1] if exception else None,
                           declaration_required=bool(re.search(r"\b(?:declaration|undertaking)\b", text, re.I)))


def preaward_wording(text):
    """Return a standalone existing qualification when an award duty follows it."""
    first, *rest = re.split(r"(?<=\.)\s+(?=The\s+(?:successful|selected|awarded)\b)", text, maxsplit=1, flags=re.I)
    if AWARD.search(first):
        return None
    return first if rest and AWARD.search(rest[0]) else text


def table_requirements(pages, tables):
    """Read only explicit qualification columns and keep reconstructed evidence."""
    from eligibility import Draft, Quote
    from qualification_sections import financial_requirements

    output = []
    for page in pages:
        if re.search(r"(?im)^\s*(?:application form|bidder response form|price schedule|financial quotation)\s*[:.]?\s*$", page.text):
            continue
        header = None
        for index, row in enumerate(tables.get(page.number, []), 1):
            cells = [cell.strip() for cell in row.split("|")]
            labels = [cell.casefold() for cell in cells]
            criterion = next((i for i, label in enumerate(labels) if re.fullmatch(r"(?:eligibility criteria|qualification parameter|qualification criterion|parameter)", label)), None)
            minimum = next((i for i, label in enumerate(labels) if label in {"minimum requirement", "minimum threshold", "minimum"}), None)
            if criterion is not None and minimum is not None and (labels[criterion] != "parameter" or QUALIFIED_HEADING.search(page.text)):
                header = (row, criterion, minimum, len(cells))
                continue
            if not header or len(cells) != header[3]:
                continue
            heading, left, right, _ = header
            if not cells[left] or not cells[right] or AWARD.search(row):
                continue
            basis = f"{cells[left]} minimum {cells[right]}"
            candidates = financial_requirements(basis, [], None, f"p{page.number}table{index}")
            for candidate in candidates:
                candidate.original_requirement = row
                candidate.table_basis = basis
                period = re.search(r"\b(?:latest|most recent|last) (?:completed )?financial year\b", cells[right], re.I)
                if candidate.measurement_period is None and period:
                    candidate.measurement_period = period[0]
                candidate.evidence_quotes = [Quote(page=page.number, quote=heading, source="table"),
                                             Quote(page=page.number, quote=row, source="table")]
                # Include only explicitly keyed, unique footnotes on the cited page.
                marker = re.search(r"(\*{1,3})\s*$", cells[right])
                if marker:
                    literal = re.escape(marker[1])
                    notes = re.findall(rf"(?m)^[ \t]*{literal}(?!\*)[ \t]+[^\r\n]+", page.text)
                    if len(notes) == 1:
                        candidate.evidence_quotes.append(Quote(page=page.number, quote=notes[0].strip()))
                output.append(candidate)
    return output
