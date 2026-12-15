"""Deterministic context and literal qualification clause recovery."""

from dataclasses import replace
import re


FORM = re.compile(r"\b(?:bid\s+proforma|application\s+form|declaration\s+form|guarantee\s+format|form of performance security)\b", re.I)
QUALIFICATION = re.compile(r"(?im)^\s*(?:(?:[IVXLCDM]+\s*[-–�]|\d+[.)])\s*)?(?:the\s+)?(?:eligibility(?: criteria| requirements)?|pre[- ]qualification(?: conditions| criteria)?|qualification (?:criteria|requirements)|bidder experience|financial qualification|minimum technical qualifications|mandatory (?:bidder )?requirements|technical and financial terms and conditions)\b")
ACTOR = re.compile(r"\b(?:bidder|firm/company|firm|company|consortium lead member)\s+(?:must|shall|should)\b", re.I)
FIT = re.compile(r"\b(?:have|hold|be registered|be in existence|be incorporated|not be blacklisted|carried out)\b", re.I)
BOUNDARY = re.compile(r"(?m)^[ \t]*(?:(?:[a-z]|\d{1,2})[.)]|[IVXLCDM]+\s*[-–�])\s+")
FINANCIAL = re.compile(r"\b(?:financial bid|price schedule|commercial bid|quoted rates|earnest money deposit|EMD|tender document fee|demand draft)\b", re.I)
SUPPORT = re.compile(r"\b(?:enclos\w*|furnish\w*|submit\w*|produc\w*|accompany|attach\w*)\b.{0,130}\b(?:proof|certificat\w*|statement|documents?|copies|orders?|photocopies)\b|\b(?:certificat\w*|statement|proof|papers|documents?|copies|photocopies)\b.{0,100}\b(?:enclos\w*|accompany|attach\w*)\b", re.I)
EXECUTION = re.compile(r"\b(?:successful bidder|after award|during (?:the )?contract|replacement of any part|shall maintain the equipment|vendor will provide|contractor shall)\b", re.I)
SCORING = re.compile(r"\b(?:scoring|marks|points|preferred)\b", re.I)
NUMBER_WORDS = dict(zip("one two three four five six seven eight nine ten eleven twelve".split(), range(1, 13)))
THRESHOLD = re.compile(r"(?P<op>not less than|not more than|no less than|no more than|more than|greater than|over|at least|at most|minimum(?: of)?|maximum(?: of)?)\s+(?P<value>(?:(?:Rs\.?|INR|₹|USD)\s*)?(?:\d[\d,]*(?:\.\d+)?|" +
                       "|".join(NUMBER_WORDS) + r")\s*(?:crores?|lakhs?|lacs?|years?|months?|computers?|(?:similar\s+)?(?:completed\s+)?(?:projects?|works?)|employees?|%|percent))(?!\w)", re.I)
PERIOD = re.compile(r"\b(?:per annum during the last \d+ years ending \d+(?:st|nd|rd|th)?\s+[A-Za-z]+\s+\d{4}|per year in each [^.;]+|(?:as on|as of)\s+\d{1,2}[./-]\d{1,2}[./-]\d{4}|(?:during|over|for|in) the (?:last|preceding) [^.;]+|per annum|per year)\b", re.I)


def clean(value):
    return " ".join(value.split())


def classify(text, *, form=False):
    if form:
        return "financial_submission" if FINANCIAL.search(text) and "proforma" in text.lower() else "application_form_field"
    if EXECUTION.search(text):
        return "contractual_obligation"
    if SCORING.search(text):
        return "evaluation_scoring"
    if SUPPORT.search(text) and not (ACTOR.search(text) and FIT.search(text)):
        return "supporting_document"
    if FINANCIAL.search(text) and not re.search(r"\b(?:turnover|net worth|solvency)\b", text, re.I):
        return "financial_submission"
    if ACTOR.search(text) and FIT.search(text):
        return "eligibility_criterion"
    if FINANCIAL.search(text):
        return "financial_submission"
    if re.search(r"\b(?:technical specification|equipment inventory|model number)\b", text, re.I):
        return "technical_specification"
    return "unknown"


def inspect_pages(pages):
    """Return relevant source slices and reasons, leaving original pages unchanged."""
    usable = []
    reasons = {}
    headings = []
    for page in pages:
        text = page.text
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        lead = "\n".join(lines[:8])
        form = FORM.search(lead)
        heading = next((line for line in lines if QUALIFICATION.search(line)), None)
        if heading:
            headings.append(heading)
        if form and not heading:
            continue
        fragments = []
        for part in BOUNDARY.split(text):
            item = clean(part)
            if ACTOR.search(item) and (FIT.search(item) or SUPPORT.search(item)) and not EXECUTION.search(item):
                fragments.append(item)
        if heading or fragments:
            reasons[page.number] = "Qualification heading" if heading else "Bidder-focused qualification wording"
            # Keep the heading and complete selected clauses instead of unrelated inventory/contract terms.
            usable.append(replace(page, text="\n".join(filter(None, [heading, *fragments])) if fragments and len(text) > 2000 else text))
    if not usable:
        usable = [page for page in pages if not FORM.search("\n".join(page.text.splitlines()[:12]))]
        reasons = {page.number: "Broad fallback: no reliable qualification heading or wording" for page in usable}
    return tuple(usable), reasons, list(dict.fromkeys(headings))


def recover(pages, tables):
    from eligibility import Draft, Logic, Quote, normalize_value
    from qualification_sections import explicit_requirements

    records = []
    def record(page, text, kind, **fields):
        from evidence_validator import find_quote
        exact = find_quote(text, page.text)
        marker = None
        if exact:
            offset = page.text.find(exact)
            last = list(BOUNDARY.finditer(page.text[:offset]))
            if last and offset - last[-1].end() <= 6:
                marker = last[-1].group().strip()
                exact = page.text[last[-1].start():offset + len(exact)].strip()
        records.append(Draft(requirement_type=kind, original_requirement=text,
                             clause_reference=marker, evidence_quotes=[Quote(page=page.number, quote=exact or text)], **fields))

    for page in pages:
        text = page.text
        form = FORM.search("\n".join([line for line in text.splitlines() if line.strip()][:8]))
        if form:
            seen_turnover = False
            for row in tables.get(page.number, []):
                if re.search(r"\b(?:turnover|registration no|authorized signatory)\b", row, re.I):
                    name = "Turnover declaration" if "turnover" in row.casefold() else "Bidder application field"
                    if name == "Turnover declaration":
                        seen_turnover = True
                    record(page, row, "application_form_field", criterion_name=name)
                    # Preserve the same field's text provenance when the table row is also in the text layer.
                    payload = re.sub(r"^\s*\d+\s*\|\s*", "", row).replace("|", " ")
                    from evidence_validator import find_quote
                    if (quote := find_quote(clean(payload), text)):
                        records[-1].evidence_quotes.append(Quote(page=page.number, quote=quote))
                    proof = next((cell for cell in row.split("|") if SUPPORT.search(cell)), None)
                    if proof:
                        record(page, proof.strip(), "supporting_document", criterion_name="Supporting financial evidence")
            if not seen_turnover:
                field = re.search(r"(?im)^\s*(?:annual )?turnover\b[^\n]*(?:\n(?!\s*\d+\s*$)[^\n]+){0,6}", text)
                if field:
                    record(page, field.group().strip(), "application_form_field", criterion_name="Turnover declaration")
            continue
        for part in BOUNDARY.split(text):
            original = clean(part)
            actor = ACTOR.search(original)
            if not actor or EXECUTION.search(original):
                continue
            original = original[actor.start():]
            # Separate proof instructions from the actual bidder qualification sentence.
            sentences = re.split(r"(?<!Rs\.)(?<!Govt\.)\.\s+(?=[A-Z])", original)
            for sentence in sentences[1:]:
                if SUPPORT.search(sentence):
                    record(page, sentence.rstrip("."), "supporting_document", criterion_name="Supporting bid documentation")
            trailing = []
            for sentence in sentences[1:]:
                if not re.match(r"(?i)^(?:however|except|unless|provided that|subject to|only if)\b", sentence):
                    break
                trailing.append(sentence)
            clause = ". ".join([sentences[0], *trailing]).rstrip(".")
            if not FIT.search(clause):
                if SUPPORT.search(clause):
                    record(page, clause, "supporting_document", criterion_name="Supporting bid documentation")
                continue
            subject = re.split(r"\s+(?:must|shall|should)\b", actor.group(), flags=re.I)[0]
            soft = bool(re.search(r"\bshould\b", actor.group(), re.I))
            explicit_context = QUALIFICATION.search(text)
            mandatory = "mandatory" if not soft or explicit_context else "unknown"
            numbers = list(THRESHOLD.finditer(clause))
            for index, number in enumerate(numbers):
                raw = number["value"]
                lead = clause[max(0, number.start()-85):number.start()].casefold()
                financial = bool(re.search(r"\bturnover\b", lead.rsplit("with", 1)[-1])) or bool(re.match(r"(?:Rs\.?|INR|₹|USD)", raw, re.I))
                period = PERIOD.search(clause, number.end())
                if period and index + 1 < len(numbers) and period.start() > numbers[index + 1].start():
                    period = None
                comparator = number["op"].casefold()
                operator = ("less_than_or_equal" if comparator in {"not more than", "no more than", "at most", "maximum", "maximum of"}
                            else "greater_than" if comparator in {"more than", "over", "greater than"} else "greater_than_or_equal")
                name = ("Maintenance turnover" if financial and "maintenance turnover" in lead else "Turnover" if financial
                        else "Trade experience" if "existence" in lead else "Previous maintenance experience" if "computers" in raw.lower()
                        else "Minimum bidder experience")
                aggregation = re.search(r"\beach [^.;]+|\baverage annual\b|\bcumulative\b", clause, re.I)
                category = "financial" if financial else "workforce" if re.search(r"employees?\b", raw, re.I) else "experience"
                record(page, clause, "eligibility_criterion", criterion_name=name, category=category,
                       subject=subject, operator=operator, original_numeric_value=raw, mandatory_status=mandatory,
                       measurement_period=period.group() if period else None,
                       aggregation_method=aggregation.group() if aggregation else None)
            if numbers:
                continue
            if re.search(r"\bbe registered\b", clause, re.I):
                record(page, clause, "eligibility_criterion", criterion_name="Firm or company registration", category="legal",
                       subject=subject, operator="required", mandatory_status=mandatory,
                       logical_group=Logic(group_id=f"registration-p{page.number}", operator="OR") if re.search(r"\bor\b", clause, re.I) else None)
            elif re.search(r"\bexpertise in\b", clause, re.I):
                record(page, clause, "eligibility_criterion", criterion_name="On-site maintenance expertise", category="technical",
                       subject=subject, operator="required", mandatory_status=mandatory)
            elif (certificate := re.search(r"\b(?:ISO\s+\d+(?::\d{4})?|CMMI\s+Level\s+\d+)\b", clause, re.I)) and not re.search(
                r"\bor\b|\band\b", clause, re.I,
            ):
                record(page, clause, "eligibility_criterion", criterion_name="Required certification", category="certification",
                       subject=subject, operator="required", text_value=certificate.group(), mandatory_status=mandatory)
    explicit = explicit_requirements(pages)
    superseded = {quote.page for item in explicit for quote in item.evidence_quotes}
    from evidence_validator import find_quote
    def covered(record):
        if record.criterion_name not in {"Minimum bidder experience", "Turnover", "Maintenance turnover"}:
            return False
        return any(ref.page in superseded and ref.page == constituent.page and (
            find_quote(ref.quote, constituent.quote) or find_quote(constituent.quote, ref.quote))
            for item in explicit if item.category == record.category and item.operator == record.operator and
            normalize_value(item.original_numeric_value) == normalize_value(record.original_numeric_value)
            for constituent in item.evidence_quotes for ref in record.evidence_quotes)
    return [record for record in records if not covered(record)] + explicit
