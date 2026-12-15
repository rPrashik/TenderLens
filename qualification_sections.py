"""Conservative reconstruction and extraction of numbered qualification clauses."""

from collections import Counter
from dataclasses import dataclass
import re

from evidence_validator import find_quote
from requirement_ontology import DISPLAY, concepts


HEADING = re.compile(r"^\s*(?:[A-Z0-9]+[.)]\s*)?(?:eligibility (?:criteria|requirements|conditions)|pre[- ]qualification (?:criteria|requirements|conditions))\s*:?\s*$", re.I)
END = re.compile(r"^\s*[A-Z][.)]\s+[A-Z][A-Z &/-]+\s*:|-{0,2}\s*(?:selection process|general terms|contract conditions)\s*:", re.I)
NUMBER = re.compile(r"^\s*(\d{1,2})[.)]\s*(.*)$")
FOLIO = re.compile(r"^\s*(?:page\s+\d+(?:\s+of\s+\d+)?|\d+\s*\|\s*page)\s*$", re.I)
NESTED = re.compile(r"(?i)\s+(?=(?:out of|of (?:the|those)|including)\s+(?:a\s+)?(?:at least|minimum|not less than|(?:one|two|\d+)\s+years?)\b)")
NUMBER_VALUE = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)(?:\s*\(\d+\))?\s+(?:years?|months?)"
MINIMUM = re.compile(rf"\b(?:at least|minimum(?: of)?|not less than|more than|greater than)\s+({NUMBER_VALUE})\b", re.I)
PROOF = re.compile(r"(?i)\b(?:please attach|undertaking in this regard|proof in this regard|submit documentary proof)\b")
QUALIFICATION = re.compile(r"\b(?:must|shall|should|required|prohibited)\b", re.I)
CORE = {"registered_office_location", "service_center_location", "pan_registration", "gst_registration",
        "non_blacklisting", "company_incorporation", "similar_work_experience", "relevant_trade_experience",
        "maintenance_experience", "institutional_experience", "government_experience", "certification",
        "relevant_experience", "private_sector_experience"}
FINANCIAL = {"annual_turnover", "average_annual_turnover", "maintenance_turnover", "net_worth", "project_value",
             "project_count", "employee_count"}
FINANCIAL_THRESHOLD = re.compile(
    r"\b(?P<operator>at least|minimum(?: of)?|not less than|more than|greater than|exceed(?:s|ing)?|at most|not more than)\s+"
    r"(?P<value>(?:(?:INR|Rs\.?|USD|EUR|GBP|₹)\s*)?\d[\d,]*(?:\.\d+)?"
    r"(?:\s+(?:lakh|crore|million|employees?|projects?))?)\b", re.I)


@dataclass
class Clause:
    number: str
    fragments: list[tuple[int, str]]
    heading: str

    @property
    def text(self):
        return " ".join(text for _, text in self.fragments)


def clauses(pages):
    result, active, current = [], None, None
    prior = None
    leading = Counter(line for page in pages for line in {
        value.strip() for value in page.text.splitlines()[:5] if value.strip()})
    for page in pages:
        if prior is not None and page.number != prior + 1:
            current, active = None, None
        prior = page.number
        for line in page.text.splitlines():
            line = line.strip()
            if not line or FOLIO.fullmatch(line) or (leading[line] > 1 and 5 < len(line) < 90 and
                    not (QUALIFICATION.search(line) or HEADING.fullmatch(line) or NUMBER.fullmatch(line))):
                continue
            if HEADING.fullmatch(line):
                active, current = line, None
            elif active and END.match(line):
                active, current = None, None
            elif active and (marker := NUMBER.fullmatch(line)):
                current = Clause(marker[1], [], active)
                result.append(current)
                if marker[2]:
                    current.fragments.append((page.number, marker[2]))
            elif active and current:
                if not current.fragments or current.fragments[-1][0] != page.number:
                    # A new page continues only a syntactically unfinished clause or explicit subset.
                    last = current.fragments[-1][1] if current.fragments else ""
                    if last.endswith((".", "!", "?")) and not re.match(r"(?i)^(?:out of|including|of (?:the|those)|and|or)\b", line):
                        current = None
                        continue
                    current.fragments.append((page.number, line))
                else:
                    number, text = current.fragments[-1]
                    current.fragments[-1] = (number, f"{text} {line}")
    return [clause for clause in result if clause.fragments]


def supported_spans(clause, pages):
    """Resolve qualification text into ordered literal fragments, excluding proof only."""
    by_number = {page.number: page.text for page in pages}
    spans = []
    for number, text in clause.fragments:
        cut = PROOF.search(text)
        content = text[:cut.start()] if cut else text
        sections = NESTED.split(content.rstrip())
        for index, section in enumerate(sections):
            # Use original page slices to preserve exact punctuation and whitespace.
            if section and (quote := find_quote(section.strip(), by_number[number])):
                spans.append((number, quote, bool(index or re.match(r"(?i)^(?:out of|including|of (?:the|those))\b", section))))
    return spans


def explicit_requirements(pages):
    from eligibility import Draft, Logic, Quote, QualificationRelation
    from qualification_reliability import compliance, preaward_wording

    output = []
    for clause in clauses(pages):
        spans = supported_spans(clause, pages)
        parent = [(page, text) for page, text, nested in spans if not nested]
        children = [(page, text) for page, text, nested in spans if nested]
        if not parent or not QUALIFICATION.search(clause.text):
            continue
        wording = " ".join(" ".join(text.split()) for _, text in parent)
        wording = preaward_wording(wording)
        if not wording:
            continue
        if re.search(r"\b(?:must|shall|should)\s+(?:submit|attach|furnish|enclose|provide)\b", wording, re.I) and not re.search(
                r"\b(?:must|shall|should)\s+(?:already\s+)?(?:have|hold|possess|be registered)\b", wording, re.I):
            continue
        anchor = f"p{parent[0][0]}-clause-{clause.number}"
        financial = financial_requirements(wording, parent, clause.number, anchor)
        if financial:
            output.extend(financial)
        workforce = re.search(rf"\b(?:currently |already )?(?:employ|have on staff)\s+(?P<minimum>at least\s+)?"
                              rf"(?P<value>{NUMBER_VALUE.replace('(?:years?|months?)', '(?:qualified engineers?|engineers?|employees?)')})",
                              wording, re.I)
        if workforce:
            output.append(Draft(criterion_name="Employee count", canonical_identity="employee_count", category="workforce",
                                original_requirement=wording, mandatory_status="mandatory", clause_reference=clause.number,
                                operator="greater_than_or_equal" if workforce["minimum"] else "unknown",
                                original_numeric_value=workforce["value"],
                                evidence_quotes=[Quote(page=page, quote=text) for page, text in parent]))
        found = concepts(wording) & CORE
        negative = compliance(wording)
        if negative:
            found.add("non_blacklisting")
        if {"government_experience", "institutional_experience"} <= found:
            found.discard("institutional_experience")
        if "non_blacklisting" in found and not negative and not re.search(
                r"\b(?:must|shall|should)\s+not\b|\bnever (?:been |be )?(?:blacklisted|debarred)\b", wording, re.I):
            found.discard("non_blacklisting")
        members = [(key, None) for key in sorted(found)]
        if "certification" in found:
            certificates = re.findall(r"\b(?:ISO(?:/IEC)?\s+\d+(?::\d{4})?|CMMI\s+Level\s+\d+)\b", wording, re.I)
            if certificates:
                members = [member for member in members if member[0] != "certification"]
                members.extend(("certification", certificate) for certificate in dict.fromkeys(certificates))
        relation = None
        if len(members) > 1:
            if re.search(r"\band\b", wording, re.I) and re.search(r"\bor\b", wording, re.I):
                # A mixed expression needs its own grouping and is left to review.
                continue
            if re.search(r"\bor\b", wording, re.I):
                relation = "OR"
            elif re.search(r"\band\b|,", wording, re.I):
                relation = "AND"
            else:
                continue
        for key, certificate in members:
            threshold = MINIMUM.search(wording)
            experience = key.endswith("_experience")
            if experience and not threshold:
                continue
            period = re.search(r"\bafter registration\b", wording, re.I)
            refs = [Quote(page=page, quote=text) for page, text in parent]
            if key == "non_blacklisting":
                from evidence_validator import find_quote

                by_number = {page.number: page.text for page in pages}
                for page, fragment in clause.fragments:
                    proof = PROOF.search(fragment)
                    if proof and (verbatim := find_quote(fragment[proof.start():].strip(), by_number[page])):
                        refs.append(Quote(page=page, quote=verbatim))
            output.append(Draft(
                criterion_name=(f"Required certification {certificate}" if certificate else
                                (f"No {negative.prohibited}" if key == "non_blacklisting" and negative
                                 and not re.search(r"blacklist|debar", negative.prohibited) else DISPLAY[key])),
                canonical_identity=key, category="experience" if experience else "certification" if certificate else
                "compliance" if key == "non_blacklisting" else "legal" if key in {"pan_registration", "gst_registration", "company_incorporation"} else "technical",
                original_requirement=wording, mandatory_status="mandatory", clause_reference=clause.number,
                operator=("greater_than" if experience and threshold[0].casefold().startswith(("greater", "more")) else
                          "greater_than_or_equal" if experience else "prohibited" if key == "non_blacklisting" and (negative or re.search(
                              r"\b(?:must|shall|should)\s+not\b", wording, re.I)) else "required"),
                original_numeric_value=threshold[1] if experience else None,
                measurement_period=period[0] if experience and period else None,
                text_value=certificate, logical_group=Logic(group_id=anchor, operator=relation) if relation else None,
                evidence_quotes=refs))
            if experience and children:
                child = " ".join(" ".join(text.split()) for _, text in children)
                child_value = list(MINIMUM.finditer(child))
                if not child_value:
                    direct = re.match(rf"(?i)including\s+({NUMBER_VALUE})", child)
                    child_value = [direct] if direct else []
                org = re.search(r"\b(?:experience|work)\s+(?:in|with|for)\s+(.+?)(?:\s*\(|$)", child, re.I)
                child_key = "government_experience" if re.search(r"\b(?:government|govt\.?|public sector|PSUs?)\b", child, re.I) else (
                    "institutional_experience" if re.search(r"\b(?:institutions?|universities)\b", child, re.I) else
                    "private_sector_experience" if re.search(r"\bprivate[- ]sector\b", child, re.I) else None)
                if child_key and len(child_value) >= 1 and org:
                    service = re.search(r"\b(?:providing\s+)?(?:AMC|maintenance)\s+(?:for|of|in)\s+(.+?)(?=\s+after registration|[.,;]|$)", wording, re.I)
                    from amendment_comparison import normalize_deadline
                    dated = re.search(r"\b(?:as (?:on|of)|by)\s+(\d{4}-\d{2}-\d{2}|\d{1,2}\s+[A-Za-z]+\s+\d{4})\b",
                                      child, re.I)
                    reference = normalize_deadline(dated[1]) if dated else None
                    output.append(Draft(criterion_name=DISPLAY[child_key], canonical_identity=child_key, category="experience",
                                        original_requirement=child, operator="greater_than_or_equal", mandatory_status="mandatory",
                                        original_numeric_value=child_value[-1][1], clause_reference=clause.number,
                                        qualification_relation=QualificationRelation(kind="subset_of", parent_identity=key,
                                            source_clause=anchor, organization_scope=org[1].rstrip(". "),
                                            service_context=service[0] if service else None,
                                            reference_date=reference.isoformat() if reference else None),
                                        evidence_quotes=[Quote(page=page, quote=text) for page, text in children]))
    return output


def financial_requirements(wording, evidence, number, anchor):
    """Keep explicit subjects and comparisons separate without splitting a range."""
    from eligibility import Draft, Logic, Quote
    from qualification_reliability import financial_basis, waiver

    pieces = re.split(r"\s+(and|or)\s+(?=(?:the\s+)?(?:average annual turnover|annual turnover|maintenance turnover|net worth|project value|project count|employee count)\b)",
                      wording, flags=re.I)
    connectors = {word.casefold() for word in pieces[1::2]}
    if len(connectors) > 1:
        return []
    group = Logic(group_id=anchor, operator=next(iter(connectors)).upper()) if connectors else None
    rows = []
    for part in pieces[::2]:
        fields = concepts(part) & FINANCIAL
        threshold = FINANCIAL_THRESHOLD.search(part)
        if not threshold:
            sign = re.search(r"\bpositive net (worth|profit)\b|\bnet (worth|profit)\s+(?:must |shall )?(?:be )?positive\b|\bno net loss\b", part, re.I)
            if sign:
                key = "net_worth" if "worth" in sign[0].casefold() else "net_profit"
                rows.append(Draft(criterion_name=key.replace("_", " ").capitalize(), canonical_identity=key,
                                  category="financial", original_requirement=part, mandatory_status="mandatory",
                                  clause_reference=number, operator="greater_than_or_equal" if "loss" in sign[0].casefold() else "greater_than",
                                  evidence_quotes=[Quote(page=page, quote=text) for page, text in evidence]))
            continue
        if len(fields) != 1 or not threshold:
            continue
        key = next(iter(fields))
        operator = threshold["operator"].casefold()
        basis = financial_basis(part)
        exemption = waiver(part) if key in {"annual_turnover", "average_annual_turnover", "maintenance_turnover", "net_worth"} else None
        rows.append(Draft(criterion_name=DISPLAY[key], canonical_identity=key,
                          category="workforce" if key == "employee_count" else "experience" if key == "project_count" else "financial",
                          original_requirement=part, mandatory_status="mandatory", clause_reference=number,
                          operator="greater_than" if operator in {"more than", "greater than"} or operator.startswith("exceed") else
                          "less_than_or_equal" if operator in {"at most", "not more than"} else "greater_than_or_equal",
                          original_numeric_value=threshold["value"], logical_group=group,
                          financial_basis=basis, measurement_period=basis.source if basis else None,
                          aggregation_method=basis.method if basis else None,
                          exemptions=[exemption.original] if exemption and exemption.action != "none" else [],
                          evidence_quotes=[Quote(page=page, quote=text) for page, text in evidence]))
    return rows


def continued_table_rows(pages, tables):
    """Offer explicitly marked, aligned carry-over rows without inventing cell values."""
    by_page = {page.number: page.text for page in pages}
    for number, rows in sorted(tables.items()):
        following = tables.get(number + 1, [])
        if not rows or not following or not re.search(r"(?im)^.{0,50}\bcontinued\b.{0,35}$", by_page.get(number + 1, "")):
            continue
        left = rows[-1].split("|")
        right = following[0].split("|")
        if 3 <= len(left) == len(right) and left[0].strip() and not right[0].strip() and right[-1].strip():
            yield ((number, rows[-1]), (number + 1, following[0]))
