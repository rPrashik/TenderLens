"""Versioned, deterministic evaluators for verified eligibility criteria."""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, localcontext
import operator
import re

from amendment_comparison import normalize_deadline
from eligibility import normalize_value


VERSION = "1.0"
NUMERIC = {"greater_than": operator.gt, "greater_than_or_equal": operator.ge, "less_than": operator.lt,
           "less_than_or_equal": operator.le, "equal": operator.eq}
DATE = r"\d{4}-\d{2}-\d{2}|\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{1,2}(?:st|nd|rd|th)?(?:\s+|-)[A-Za-z]{3,9}(?:\s+|-)\d{4}"
COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def label(text):
    return " ".join(re.sub(r"[^\w]+", " ", str(text or "").casefold()).split())


def day(value):
    if not value:
        return None
    parsed = normalize_deadline(re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", value, flags=re.I))
    if parsed is None:
        return None
    # Keep the tender's printed local calendar day for explicit ISO offsets.
    if re.match(r"^\d{4}-\d\d-\d\d", value):
        return date.fromisoformat(value[:10])
    return parsed if type(parsed) is date else parsed.date()


def prior_years(value, count):
    year = value.year - count
    try:
        return value.replace(year=year)
    except ValueError:
        return value.replace(year=year, day=28)


def number(word):
    return int(word) if word.isdecimal() else COUNTS.get(word.casefold())


def compare(criterion, actual):
    """Exact comparisons, including ranges only with explicit boundary wording."""
    target = criterion.numeric_value
    if target is None or not target.is_finite():
        return None
    if criterion.operator in NUMERIC:
        return NUMERIC[criterion.operator](actual, target)
    if criterion.operator == "between":
        end = criterion.numeric_upper_bound
        words = criterion.original_requirement.casefold()
        if end is None or not end.is_finite() or end < target:
            return None
        if re.search(r"\binclusive\b", words) and "exclusive" not in words and not re.search(r"\b(?:not inclusive|(?:lower|upper) (?:bound|endpoint))", words):
            return target <= actual <= end
        if re.search(r"\bexclusive\b", words) and "inclusive" not in words and not re.search(r"\b(?:lower|upper) (?:bound|endpoint)", words):
            return target < actual < end
    return None


@dataclass
class Evaluation:
    outcome: str
    explanation: str
    fact_ids: list[int] = field(default_factory=list)
    calculation: list[dict] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    reference_date: str | None = None
    rule: str = "review"
    company_value: str | None = None
    expiry: bool = False


def review(reason):
    return Evaluation("requires_review", reason)


def missing(reason, detail, *, facts=(), calculation=None):
    return Evaluation("insufficient_information", reason, list(facts), calculation or [], [detail])


def result(passed, explanation, *, ids=(), calculation=None, value=None):
    if passed is None:
        return review("The comparison operator, endpoint semantics, or threshold is unresolved.")
    return Evaluation("met" if passed else "not_met", explanation, list(ids), calculation or [], company_value=value)


@dataclass
class Facts:
    rows: list[dict]
    reference: date | None
    reference_note: str
    amended_reference: date | None = None
    has_amended_deadline: bool = False

    def of(self, kind):
        return [row for row in self.rows if row["kind"] == kind]

    @property
    def identity(self):
        return self.of("identity")[0]


FINANCIAL = {
    "maintenance turnover": "maintenance_turnover", "it services turnover": "it_services_turnover",
    "software development turnover": "software_development_turnover", "net worth": "net_worth",
    "minimum net worth": "net_worth", "annual turnover": "total_turnover", "minimum turnover": "total_turnover",
    "total annual turnover": "total_turnover", "average annual turnover": "total_turnover",
    "cumulative turnover": "total_turnover", "total turnover": "total_turnover",
    "net profit": "net_profit", "profit or loss": "net_profit", "net profit or loss": "net_profit",
}


def cutoff(criterion, context):
    wording = criterion.measurement_period or ""
    explicit = re.findall(DATE, wording, re.I)
    if explicit and not re.search(r"\b(?:from|between)\b", wording, re.I):
        if len(explicit) == 1 and day(explicit[0]):
            return day(explicit[0]), "Explicit qualification date in the requirement."
        return None, "The criterion has an ambiguous or competing explicit date."
    if len(explicit) == 2 and all(day(item) for item in explicit) and day(explicit[0]) <= day(explicit[1]):
        return day(explicit[1]), "Explicit end of the qualification period."
    if not wording:
        stated = re.findall(rf"\b(?:as on|as of|before|cutoff(?: date)?\s*:)\s*({DATE})", criterion.original_requirement, re.I)
        if stated:
            return (day(stated[0]), "Explicit qualification date in the source wording.") if len(set(stated)) == 1 else (None, "Competing explicit dates.")
    if context.has_amended_deadline:
        from amendment_impact import tied_to_submission
        if tied_to_submission(wording) or tied_to_submission(criterion.original_requirement):
            return context.amended_reference, (
                "Explicitly tied to the approved submission deadline." if context.amended_reference
                else "Confirm the qualification cutoff after the submission deadline changed."
            )
    return context.reference, context.reference_note


def financial_periods(criterion, reference):
    period = criterion.measurement_period or ""
    years = re.findall(r"(?<!\d)(\d{4})\s*[-–/]\s*(\d{4}|\d{2})(?!\d)", period)
    if years and all(int(end) in (int(start) + 1, (int(start) + 1) % 100) for start, end in years):
        first = int(years[0][0])
        last = int(years[-1][0]) + 1
        if 0 < last - first <= 30:
            if len(years) > 2 and [int(start) for start, _ in years] != list(range(first, last)):
                return []
            return [(date(y, 4, 1), date(y + 1, 3, 31)) for y in range(first, last)]
    count = re.search(r"\b(?:last|previous|preceding|past)\s+(\d+|\w+)\s+(?:financial\s+)?years?\b", period, re.I)
    basis = criterion.financial_basis
    if reference is None:
        return []
    explicit_end = re.search(rf"\bending\s+({DATE})", period, re.I)
    if explicit_end:
        end = day(explicit_end[1])
        total = number(count[1]) if count else 1
        if not end or not total or total > 30 or end.year <= total:
            return []
        return [(prior_years(end, offset + 1) + timedelta(days=1), prior_years(end, offset))
                for offset in range(total - 1, -1, -1)]
    if count or basis and basis.period_count:
        total = number(count[1]) if count else basis.period_count
        if not total or total > 30 or not re.search(r"\b(?:financial|per annum|annual|31(?:st)?\s+March)\b", period, re.I):
            return []
        end = reference.year - ((reference.month, reference.day) < (3, 31))
        if end <= total:
            return []
        return [(date(y, 4, 1), date(y + 1, 3, 31)) for y in range(end - total, end)]
    if re.search(r"\b(?:as on|as of|ending|latest|most recent)\b", period, re.I) or not period:
        end = reference.year - ((reference.month, reference.day) < (3, 31))
        return [(date(end - 1, 4, 1), date(end, 3, 31))] if end > 1 else []
    return []


def financial(criterion, facts, reference, key):
    basis = criterion.financial_basis
    if basis and (basis.excluded_revenue or basis.method == "unresolved" or
                  basis.revenue_scope and key == "total_turnover"):
        return review("The stated revenue scope or financial aggregation cannot be established from the company facts.")
    periods = financial_periods(criterion, reference)
    if not periods:
        return review("The applicable financial years could not be determined from the requirement.")
    if reference is not None and periods[-1][1] > reference:
        return review("A required financial period ends after the applicable qualification date.")
    wording = label(criterion.original_requirement)
    sign_test = False
    if criterion.numeric_value is None and key in {"net_profit", "net_worth"}:
        field_name = key.replace("_", " ")
        if re.search(rf"\b(?:positive {field_name}|{field_name} (?:must |shall )?(?:be )?positive)\b", wording):
            sign_test = True
            criterion = criterion.model_copy(update={"operator": "greater_than", "numeric_value": Decimal(0)})
        elif key == "net_profit" and re.search(r"\b(?:no net loss|no loss|(?:must|shall) not incur (?:a )?(?:net )?loss)\b", wording):
            sign_test = True
            criterion = criterion.model_copy(update={"operator": "greater_than_or_equal", "numeric_value": Decimal(0)})
    if (not criterion.currency and not sign_test) or criterion.unit:
        return review("Confirm the financial currency and measurement unit.")
    scope = " ".join([criterion.criterion_name, criterion.measurement_period or "", criterion.aggregation_method or ""])
    wording = " ".join([scope, criterion.original_requirement])
    average = bool(re.search(r"\baverage\b", wording, re.I))
    cumulative = bool(re.search(r"\b(?:cumulative|combined turnover|aggregate turnover)\b", wording, re.I))
    each = bool(re.search(r"\b(?:each|per annum|per year|annual)\b", scope, re.I))
    selected_years = basis.qualifying_count if basis and basis.method == "qualifying_years" else None
    if selected_years and (not basis.period_count or selected_years > len(periods) or average or cumulative):
        return review("The window or qualifying-year count is ambiguous.")
    if sum((average, cumulative)) > 1 or (len(periods) > 1 and not (average or cumulative or each or selected_years)):
        return review("Confirm whether the threshold applies to each year, the average, or a cumulative amount.")
    if sign_test and not criterion.currency and (average or cumulative):
        return review("A financial aggregate needs a common explicit currency.")
    selected, calculations, absent, amounts, passes = [], [], [], [], []
    audited_required = bool(re.search(r"\baudited (?:financial statements|accounts|turnover|net worth|financials)\b", wording, re.I))
    for start, end in periods:
        year = str(start.year) if start.year == end.year else f"{start.year}-{end.year}"
        rows = [row for row in facts.of("financials") if row["data"]["period_start"] == start.isoformat()
                and row["data"]["period_end"] == end.isoformat()]
        row = next((row for row in rows if not criterion.currency or row["data"].get("currency") == criterion.currency), None)
        value = row["data"].get(key) if row else None
        audit_status = row["data"].get("audited_status") if row else None
        if rows:
            selected.extend(r["id"] for r in rows)
        entry = {"financial_year": year, "start": start.isoformat(), "end": end.isoformat(), "field": key,
                 "value": value, "currency": row["data"]["currency"] if row else criterion.currency, "fact_id": row["id"] if row else None}
        calculations.append(entry)
        if audited_required and value is not None and audit_status != "audited":
            entry["audit_status"] = audit_status or "unknown"
            absent.append(f"Audited {key.replace('_', ' ')} for {year}")
            continue
        if value is None:
            absent.append(f"{key.replace('_', ' ')} for {year}" + (f" in {criterion.currency}" if criterion.currency else ""))
            continue
        amount = Decimal(value)
        amounts.append(amount)
        if not (average or cumulative):
            passed = compare(criterion, amount)
            if passed is None:
                return review("The financial comparison or boundary semantics are unresolved.")
            passes.append(passed)
            entry["satisfied"] = passed
    target = " ".join(filter(None, [criterion.operator.replace("_", " "), criterion.currency, str(criterion.numeric_value)]))
    if selected_years:
        total = sum(passes)
        if total >= selected_years or total + len(absent) < selected_years:
            return result(total >= selected_years, f"{total} of {len(periods)} periods meet the threshold. "
                          f"{selected_years} are required.", ids=selected, calculation=calculations, value=str(total))
        return Evaluation("insufficient_information", "Missing financial years could change whether the qualifying count is met.",
                          selected, calculations, absent)
    failing = [f"{item['financial_year']} ({item['currency']} {item['value']})" for item in calculations if item.get("satisfied") is False]
    if failing:
        return Evaluation("not_met", f"{key.replace('_', ' ').capitalize()} must be {target} in each applicable year. The recorded values for {', '.join(failing)} fail the threshold.",
                          selected, calculations, absent, company_value="; ".join(failing))
    if absent:
        return Evaluation("insufficient_information", "Required financial values are missing for the applicable period.", selected, calculations, absent)
    if average or cumulative:
        with localcontext() as precision:
            precision.prec = 180
            total = sum(amounts, Decimal(0))
        if average:
            # Compare without division so a repeating mean cannot move a boundary.
            with localcontext() as precision:
                precision.prec = 180
                scaled = criterion.model_copy(update={
                    "numeric_value": criterion.numeric_value * len(amounts) if criterion.numeric_value is not None else None,
                    "numeric_upper_bound": criterion.numeric_upper_bound * len(amounts) if criterion.numeric_upper_bound is not None else None,
                })
            passed = compare(scaled, total)
            display = f"{criterion.currency} {total} ÷ {len(amounts)}"
        else:
            passed = compare(criterion, total)
            display = f"{criterion.currency} {total}"
        calculations.append({"aggregate": "average" if average else "cumulative", "sum": str(total), "count": len(amounts), "satisfied": passed})
        return result(passed, f"Compared {display} with {target}.", ids=selected, calculation=calculations, value=display)
    return result(all(passes), f"Verified the recorded {key.replace('_', ' ')} against {target} independently for every applicable year.",
                  ids=selected, calculation=calculations, value="; ".join(str(item["value"]) for item in calculations))


def age(criterion, facts, reference, key):
    if criterion.unit != "years" or criterion.currency or criterion.numeric_value is None or criterion.numeric_value < 0:
        return review("The age comparison needs a nonnegative threshold in years.")
    if criterion.numeric_value != criterion.numeric_value.to_integral_value() or criterion.numeric_value > 300:
        return review("Fractional or unusually long age thresholds require review.")
    row = facts.identity
    start = day(row["data"].get(key))
    if not start:
        return missing("The relevant start date is missing.", key.replace("_", " "), facts=[row["id"]])
    if start > reference:
        return result(False, f"The recorded {key.replace('_', ' ')} ({start}) is after the cutoff ({reference}).", ids=[row["id"]])
    def reached(years):
        try:
            return start.replace(year=start.year + years)
        except ValueError:
            return start.replace(year=start.year + years, day=28)
    boundary = reached(int(criterion.numeric_value))
    if criterion.operator == "between":
        return review("An age range needs an explicit convention for both anniversaries.")
    op = NUMERIC.get(criterion.operator)
    passed = op(reference, boundary) if op else None
    value = f"{start} to {reference}"
    return result(passed, f"Compared cutoff {reference} against the threshold anniversary {boundary}, calculated from {start}.",
                  ids=[row["id"]], calculation=[{"start_date": str(start), "threshold_anniversary": str(boundary), "cutoff": str(reference)}], value=value)


def complete(facts, name, reference):
    rows = [row for row in facts.of("declarations") if label(row["data"]["declaration_type"]) == name
            and day(row["data"]["effective_date"]) == reference]
    return [row["id"] for row in rows if row["data"]["status"] == "declared_clear" and row["data"]["verification_status"] == "verified"]


def credential(criterion, facts, reference, kind):
    target = label(criterion.text_value)
    name = label(criterion.criterion_name)
    wording = criterion.original_requirement
    constraints = {}
    numeric_level = kind == "certifications" and criterion.unit == "level" and criterion.operator in NUMERIC
    if kind == "certifications":
        standard_pattern = r"\b(ISO\s*(?:/\s*IEC\s*)?\d{4,5}|CMMI|SOC\s*2)\b(?:\s*:\s*(\d{4}))?"
        if len(set(re.findall(standard_pattern, wording, re.I))) > 1 and not criterion.logical_group:
            return review("The source combines certification requirements without a verified logical group.")
        standard = re.search(standard_pattern, criterion.text_value or wording, re.I)
        if not standard:
            return review("Map the required certification to an exact standard.")
        target = label(re.sub(r"/\s*IEC", "", standard[1], flags=re.I))
        version = standard[2] or (re.search(r"\bversion\s+(\d{4})\b", wording, re.I) or [None, None])[1]
        level = re.search(r"\blevel\s+(\d+|[IVX]+)\b", wording, re.I)
        scope = re.search(r'\bscope\s*:\s*["“]?([^;"”]+)', wording, re.I)
        if "scope" in label(wording).split() and not scope:
            return review("The required certification scope needs an exact mapping.")
        if version:
            constraints["version"] = label(version)
        if level and not numeric_level:
            constraints["level"] = label(level[1])
        if scope:
            constraints["scope"] = label(scope[1])
    elif name == "firm or company registration":
        if not re.search(r"\bregistrar of (?:firms|companies)\b", wording, re.I):
            return review("Confirm the registration type and issuing authority.")
        target = "company incorporation"
    else:
        target = (target or name).removeprefix("required ").removesuffix(" registration")
    allowed = {
        "company incorporation": {"company incorporation", "company incorporation registration", "firm registration"},
        "udyam": {"udyam", "udyam msme"}, "gst": {"gst", "gst registration"}, "pan": {"pan"},
        "startup recognition": {"startup recognition", "startup india"}, "epfo": {"epfo"}, "esic": {"esic"},
    }
    if kind == "registrations" and target not in allowed:
        return review("The required registration does not have an exact canonical mapping.")
    if criterion.operator != "required" and not numeric_level:
        return review("Only explicit presence requirements are supported for credentials.")
    matching, active, details = [], [], []
    for row in facts.of(kind):
        data = row["data"]
        names = ({label(re.sub(r"/\s*IEC", "", str(data.get(key) or "").split(":")[0], flags=re.I)) for key in ("name", "standard")}
                 if kind == "certifications" else {label(data["registration_type"])})
        if not names & (allowed.get(target, {target})):
            continue
        if any(label(data.get(key)).removeprefix("level ") != value for key, value in constraints.items()):
            continue
        if numeric_level:
            level_value = label(data.get("level")).removeprefix("level ")
            if not level_value.isdecimal() or compare(criterion, Decimal(level_value)) is not True:
                continue
        issue, end = day(data["issue_date"]), day(data["expiry_date"])
        if kind == "registrations" and name == "firm or company registration" and label(data.get("issuing_authority")) not in {
            "registrar of firms", "registrar of companies", "registrar of firms or companies",
        }:
            continue
        establishment = kind == "registrations" and target == "company incorporation" and "valid" not in label(wording).split()
        state = ("missing_issue_date" if not issue else "issued_after_cutoff" if issue > reference else
                 "expired" if end and end < reference else "valid" if end or establishment else "validity_unknown")
        matching.append(row["id"])
        details.append({"fact_id": row["id"], "issue_date": data["issue_date"], "expiry_date": data["expiry_date"], "status": state})
        if state == "valid":
            active.append(row["id"])
    if active:
        return result(True, f"An exact {target} record satisfies the requirement at {reference}.", ids=active, calculation=details, value=target)
    if matching and all(item["status"] == "expired" for item in details):
        outcome = missing(f"The matching credentials expired before {reference}; no valid record is on file.", f"Valid {target}", facts=matching, calculation=details)
        outcome.expiry = True
        return outcome
    return missing(f"No exact, date-supported {target} record establishes the requirement at {reference}.", f"Matching {target} record and validity dates",
                   facts=matching, calculation=details)


WORKFORCE = {"total employees", "permanent employees", "contract employees", "software developers", "technical engineers",
             "support engineers", "certified professionals", "qualified engineers"}
SERVICES = {"software development", "it infrastructure", "hardware maintenance", "network management", "cloud services",
            "cybersecurity", "ai and machine learning", "data engineering", "technical support"}


def workforce(criterion, facts, reference):
    target = label(criterion.text_value or criterion.criterion_name).removeprefix("minimum ")
    if target not in WORKFORCE or criterion.unit not in {"employees", "people", "engineers", "developers", "professionals", None} or criterion.currency:
        return review("Map the workforce category and measurement unit explicitly.")
    available = [row for row in facts.of("workforce") if label(row["data"]["category"]) == target
                 and day(row["data"]["effective_date"]) <= reference]
    if not available:
        return missing("There is no matching workforce snapshot at the cutoff.", f"{target} snapshot")
    when = max(row["data"]["effective_date"] for row in available)
    latest = [row for row in available if row["data"]["effective_date"] == when]
    totals = {row["data"]["employee_count"] for row in latest}
    if len(totals) != 1:
        return review("Matching workforce snapshots conflict; overlapping categories cannot be added.")
    value = totals.pop()
    return result(compare(criterion, Decimal(value)), f"Compared the recorded {target} snapshot effective {when} with the threshold.",
                  ids=[row["id"] for row in latest], calculation=[{"effective_date": when, "count": value}], value=str(value))


def presence(criterion, facts, reference, kind):
    if criterion.operator not in {"required", "prohibited"}:
        return review("The presence or prohibition comparison is unclear.")
    target = label(criterion.text_value or criterion.criterion_name)
    if kind == "declarations":
        target = {"no blacklisting": "blacklisting", "blacklisting status": "blacklisting",
                  "no litigation": "litigation", "no insolvency": "insolvency"}.get(target, target)
        if target not in {"blacklisting", "litigation", "insolvency"}:
            return review("Map the compliance declaration explicitly.")
        word = label(criterion.original_requirement)
        clear_required = criterion.operator == "prohibited" or bool(re.search(r"\b(?:no|not|never|free from)\b", word))
        if not clear_required:
            return review("Confirm whether the applicable declaration requires a clear status or disclosure.")
        rows = [row for row in facts.of(kind) if label(row["data"]["declaration_type"]) == target
                and day(row["data"]["effective_date"]) == reference]
        if not rows or any(row["data"]["status"] == "unknown" or row["data"]["verification_status"] != "verified" for row in rows):
            return missing(f"No verified, dated {target} declaration covers the reference date.", f"{target} declaration", facts=[r["id"] for r in rows])
        statuses = {row["data"]["status"] for row in rows}
        if len(statuses) != 1:
            return review("The applicable compliance declarations conflict.")
        return result(statuses == {"declared_clear"}, f"Used the verified {target} declaration dated {reference}.", ids=[r["id"] for r in rows], value=next(iter(statuses)))
    if kind == "capabilities":
        if target not in SERVICES:
            return review("The required capability or equipment scope does not have an exact mapping.")
        projects = {row["id"]: row for row in facts.of("projects")}
        rows = [row for row in facts.of(kind) if label(row["data"]["name"]) == target]
        eligible = []
        for row in rows:
            project = projects.get(row["data"].get("project_id"))
            witnessed = day(row["data"].get("effective_date"))
            if project and project["data"]["status"] == "completed":
                witnessed = day(project["data"]["completion_date"])
            if witnessed and witnessed <= reference:
                eligible.append(row)
        if not eligible:
            return missing("No matching capability fact is dated at or before the reference date.", f"Dated {target} capability", facts=[row["id"] for row in rows])
        ids = [row["id"] for row in eligible]
        ids.extend(row["data"]["project_id"] for row in eligible
                   if row["data"].get("project_id") in projects and projects[row["data"]["project_id"]]["data"]["status"] == "completed"
                   and day(projects[row["data"]["project_id"]]["data"]["completion_date"]) <= reference)
    else:
        match = re.fullmatch(r"([\w /-]+)\s+in\s+([\w .-]+)", criterion.text_value or "", re.I)
        if not match or label(match[1]) not in SERVICES:
            return review("Map the required service type and location explicitly, such as Technical support in Chennai.")
        rows = [row for row in facts.of(kind) if label(row["data"]["service_type"]) == label(match[1])
                and label(row["data"]["location"]) == label(match[2]) and row["data"]["status"] == "operational"
                and (start := day(row["data"].get("effective_from"))) and start <= reference
                and (not row["data"].get("effective_until") or day(row["data"]["effective_until"]) >= reference)]
        if not rows:
            return missing("No operational service location matches at the reference date.", criterion.text_value)
        ids = [row["id"] for row in rows]
    return result(criterion.operator == "required", f"An exact {target} fact applies at {reference}.", ids=ids, value=target)


PROJECT_RULES = {
    "completed projects": "count", "completed project count": "count", "similar projects": "count",
    "similar project count": "count", "minimum bidder experience": "count", "government project experience": "count",
    "psu project experience": "count", "minimum project value": "value", "project value": "value",
    "previous maintenance experience": "devices", "equipment maintenance volume": "devices", "devices maintained": "devices",
}


def projects(criterion, facts, reference, mode):
    wording = label(criterion.original_requirement)
    period = criterion.measurement_period or ""
    qualifiers = [label(value) for value in (criterion.text_value or "").split(";") if value.strip()]
    service = next((item for item in qualifiers if item in SERVICES), None)
    source_services = {item for item in SERVICES if re.search(rf"\b{re.escape(item)}\b", wording)}
    if len(source_services) > 1 or (service and source_services and service not in source_services):
        return review("The source names multiple or inconsistent service categories.")
    if not service and len(source_services) == 1:
        service = next(iter(source_services))
    if mode == "devices" and "maintenance" in wording.split():
        service = service or "hardware maintenance"
    if ("similar" in wording.split() or "similar" in label(criterion.criterion_name).split()) and not service:
        return review("Similar projects need an explicitly mapped service category; similarity cannot be inferred from project names.")
    if not service and re.search(r"\b(?:projects?|works?|contracts?) (?:for|involving|covering) "
                                 r"(?:software|hardware|maintenance|infrastructure|cloud|technical|cybersecurity|network)\b", wording):
        return review("The named project service has no exact mapping in the company portfolio.")
    if mode == "count" and criterion.unit not in {"projects", "project", "contracts", "works", None}:
        return review("Confirm the project count unit.")
    if mode == "value" and not criterion.currency:
        return review("An explicit project currency is required.")
    if mode != "value" and criterion.currency:
        return review("A project count or device count cannot be compared as currency.")
    if mode == "devices" and label(criterion.unit) not in {"computers", "devices", "printers", "servers", "laptops"}:
        return review("The equipment unit is unclear.")
    minimum_value = None
    if mode == "count" and re.search(r"\b(?:worth|project value|contract value|crore|lakh|rupees|inr)\b|₹", wording):
        amounts = re.findall(r"\b(at least|not less than|more than|greater than)\s+((?:INR|Rs\.?|USD|EUR|GBP|₹)\s*[\d,.]+(?:\s*(?:lakh|crore))?)", criterion.original_requirement, re.I)
        if len(amounts) != 1 or not re.search(r"\b(?:each|per project|per contract)\b", wording):
            return review("The combined project-count and project-value requirement needs an explicit per-contract threshold.")
        relation, raw_amount = amounts[0]
        amount, unit, currency = normalize_value(raw_amount)
        if amount is None or unit or not currency:
            return review("The per-contract threshold currency is unclear.")
        minimum_value = (amount, currency, relation.casefold() in {"more than", "greater than"})
    per_client = bool(re.search(r"\b(?:each|per)\s+(?:client|department|psu)\b", wording))
    aggregate = bool(re.search(r"\b(?:aggregate|cumulative|combined|in total)\b", wording))
    if per_client and (aggregate or mode != "devices"):
        return review("This per-client aggregation cannot be established safely.")
    if aggregate and mode == "devices":
        return review("Device counts from different contracts cannot establish a combined device threshold.")
    date_window = re.search(r"\b(?:last|previous|preceding|past)\s+(\d+|\w+)\s+years?\b", period, re.I)
    lower = None
    if date_window:
        span = number(date_window[1])
        if not span or span > 50 or reference.year <= span:
            return review("Confirm the experience lookback period.")
        lower = prior_years(reference, span)
    elif re.search(r"\b(?:last|previous|during|between|from|since)\b", period, re.I):
        dates = re.findall(DATE, period, re.I)
        if len(dates) == 2 and all(day(item) for item in dates):
            lower, upper = [day(item) for item in dates]
            if lower > upper or upper > reference:
                return review("The project time window is inconsistent with the reference date.")
            reference = upper
        else:
            return review("Confirm the project time window.")
    department = bool(re.search(r"\bgovernment(?: department)?\b", wording))
    psu = bool(re.search(r"\b(?:public sector undertaking|psu)\b", wording))
    government = department or psu
    public_types = set()
    if department:
        public_types.update({"government", "government department", "state government", "central government"})
    if psu:
        public_types.update({"psu", "public sector undertaking"})
    if department and psu and re.search(r"\bgovernment(?: department)? and (?:public sector undertaking|psu)\b", wording):
        return review("Separate government-department and PSU requirements need explicit logical members.")
    if government and re.search(r"\b(?:educational|research institute|private)\b", wording):
        return review("The permitted client alternatives require an explicit rule mapping.")
    cities = re.findall(r"\b(?:in|at)\s+([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?)\b", criterion.original_requirement)
    location = next((item.removeprefix("location ") for item in qualifiers if item.startswith("location ")), None)
    if cities:
        locations = {label(city) for city in cities}
        if len(locations) != 1 or (location and location not in locations):
            return review("The geographic scope is ambiguous.")
        location = locations.pop()
    elif not location:
        places = re.findall(r"\b(?:in|at)\s+([a-z][a-z-]*(?:\s+[a-z][a-z-]*){0,2})(?=[.;,]|$)", criterion.original_requirement)
        if places and not all(re.match(r"^(?:each|least|most|the|any|one)\b", place) for place in places):
            return review("A possible geographic restriction could not be distinguished from the surrounding wording.")
    if not location and re.search(r"\b(?:geographic|within|locations?)\b", wording):
        return review("The geographic restriction requires a mapped location.")
    role = next((item.removeprefix("role ") for item in qualifiers if item.startswith("role ")), None)
    if not role and re.search(r"\b(?:prime contractor|subcontractor|lead bidder|consortium)\b", wording):
        return review("Confirm the required company role.")
    client_type = next((item.removeprefix("client type ") for item in qualifiers if item.startswith("client type ")), None)
    if not client_type and not government and re.search(r"\b(?:educational|research institute|private sector|client type)\b", wording):
        return review("Confirm the exact client classification.")
    allow_ongoing = bool(re.search(r"\bongoing projects (?:are allowed|are eligible|may be counted)\b", wording))
    strict_cutoff = bool(re.search(r"\bcompleted before\b", wording))
    included, details, contracts = [], [], {}
    uncertain = False
    duplicate_ambiguity = False
    for row in sorted(facts.of("projects"), key=lambda item: item["id"]):
        data = row["data"]
        start, end = day(data["start_date"]), day(data.get("completion_date"))
        completed_at_cutoff = data["status"] == "completed" and end is not None and end <= reference
        ongoing_at_cutoff = data["status"] == "ongoing" or (data["status"] == "completed" and end is not None and end > reference)
        reason, incomplete = None, False
        client = label(data["client"])
        key = (client, label(data.get("work_order"))) if data.get("work_order") else (client, "unspecified contract")
        value = Decimal(1)
        if start is None or start > reference:
            reason = "The recorded project had not started by the cutoff."
        elif strict_cutoff and completed_at_cutoff and end == reference:
            reason = "The project completed on the cutoff date, after the strict boundary."
        elif not completed_at_cutoff and not (allow_ongoing and ongoing_at_cutoff):
            reason = "The project had not been completed by the cutoff."
        elif lower and completed_at_cutoff and end < lower:
            reason = "Outside the applicable lookback."
        elif service and service not in {label(item) for item in data["service_categories"]}:
            reason, incomplete = "Required service category is absent.", not data["service_categories"]
        elif government and data["government_or_psu"] != "yes":
            reason, incomplete = "Government or PSU client status is not established.", data["government_or_psu"] == "unknown"
        elif government and label(data.get("client_type")) not in public_types:
            known_public = {"government", "government department", "state government", "central government", "psu", "public sector undertaking"}
            reason, incomplete = "The recorded public client type does not establish the required client category.", label(data.get("client_type")) not in known_public
        elif client_type and label(data.get("client_type")) != client_type:
            reason, incomplete = "Required client type is not established.", not data.get("client_type")
        elif location and label(data.get("location")) != location:
            reason, incomplete = "Project location does not establish the geographic requirement.", not data.get("location")
        elif role and label(data.get("company_role")) != role:
            reason, incomplete = "Project role does not satisfy the required role.", not data.get("company_role")
        elif minimum_value:
            threshold, currency, strict = minimum_value
            if data["currency"] != currency or data.get("contract_value") is None:
                reason, incomplete = "Comparable per-contract value is missing.", True
            else:
                amount = Decimal(data["contract_value"])
                if amount < threshold or (strict and amount == threshold):
                    reason = "The recorded value is below the per-contract threshold."
        elif mode == "value":
            if data["currency"] != criterion.currency or data.get("contract_value") is None:
                reason, incomplete = "Comparable contract value is missing.", True
            else:
                value = Decimal(data["contract_value"])
        elif mode == "devices":
            if ongoing_at_cutoff and (not (service_end := day(data.get("service_end"))) or service_end > reference):
                reason, incomplete = "An ongoing project has no completed measurement period by the cutoff.", True
            elif (data.get("devices_maintained") is None or label(data.get("device_type")) != label(criterion.unit)
                    or (criterion.frequency == "annual" and data.get("device_measurement") != "annual")):
                reason, incomplete = "The device type, count, or annual measurement basis is not established.", True
            else:
                value = Decimal(data["devices_maintained"])
        if reason is None and key in contracts:
            reason = "Same contract, or missing contract references for multiple records at this client."
            duplicate_ambiguity |= not data.get("work_order") or contracts[key] != value
        if reason is None:
            contracts[key] = value
            included.append((row["id"], value))
        uncertain |= incomplete
        details.append({"fact_id": row["id"], "project": data["name"], "included": reason is None,
                        "reason": reason or "Recorded dates and mapped constraints match.", "value": str(value) if reason is None else None})
    completeness = complete(facts, "project portfolio complete", reference)
    complete_records = bool(completeness) and not uncertain and not duplicate_ambiguity
    ids = [item[0] for item in included] + completeness
    # A threshold cannot use records with unresolved duplicate identities or values.
    if duplicate_ambiguity:
        return Evaluation("requires_review", "Multiple records may represent the same contract. Confirm distinct work order references.",
                          ids, details, ["Distinct contract references"])
    if mode == "count" or (mode == "value" and aggregate):
        with localcontext() as precision:
            precision.prec = 180
            actual = sum((item[1] for item in included), Decimal(0))
        passed = compare(criterion, actual)
        lower_bound_pass = criterion.operator in {"greater_than", "greater_than_or_equal"} and passed
        upper_bound_fail = criterion.operator in {"less_than", "less_than_or_equal"} and passed is False
        if passed is None:
            return review("Confirm the project threshold or its boundary semantics.")
        if complete_records or lower_bound_pass or upper_bound_fail:
            return result(passed, f"Compared the recorded eligible {'project count' if mode == 'count' else 'aggregate contract value'} ({actual}) at {reference}.",
                          ids=ids, calculation=details, value=str(actual))
    elif included:
        tests = [compare(criterion, value) for _, value in included]
        if None in tests:
            return review("Confirm the project threshold or its boundary semantics.")
        passed = all(tests) if per_client else any(tests)
        if complete_records or (passed and not per_client) or (not passed and per_client):
            selected = ids if per_client or not passed else [identifier for (identifier, _), ok in zip(included, tests) if ok]
            return result(passed, f"Compared each recorded {'client equipment count' if mode == 'devices' else 'contract value'} at {reference}.",
                          ids=selected, calculation=details, value=", ".join(str(value) for _, value in included))
    return missing("The qualifying project records available at the cutoff do not establish the result. An incomplete portfolio cannot prove failure.",
                   "Relevant project records or a verified Project portfolio complete declaration at the reference date", facts=ids, calculation=details)
