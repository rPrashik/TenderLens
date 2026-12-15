"""Compare submission deadline amendments without guessing dates or time zones."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
import re
from typing import Literal

from schemas import normalize_date
from field_normalization import SUBMISSION_DEADLINE, canonical_field


Outcome = Literal[
    "ready_to_apply", "already_reflected", "conflict", "missing_current_value",
    "insufficient_evidence", "unsupported_field", "unmatched_tender",
]

TIMESTAMP = re.compile(
    r"(?P<day>.+?)(?:T|\s*/\s*|\s+(?:at\s+)?)(?P<clock>\d{1,2}[:.]\d{2}(?::\d{2}(?:\.\d{1,6})?)?)"
    r"(?:\s*(?P<meridiem>AM|PM))?\s*(?P<zone>UTC|GMT|Z|[+-]\d{2}:?\d{2})?",
    re.IGNORECASE,
)


def is_submission_deadline(field_name: str | None) -> bool:
    return canonical_field(field_name) == SUBMISSION_DEADLINE


def _parse_date(value: str) -> date | None:
    value = re.sub(r"^(\d{1,2})-([A-Za-z]+)-(\d{4})$", r"\1 \2 \3", value)
    normalized = normalize_date(value)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", normalized):
        return None
    try:
        return date.fromisoformat(normalized)
    except ValueError:
        return None


def normalize_deadline(value: str | None, *, day_first: bool = False) -> date | datetime | None:
    """Keep date-only, local-clock, and explicit-offset values distinct."""
    text = " ".join((value or "").split())
    if day_first:
        # A source table can establish day/month order with another unambiguous cell.
        numeric = re.match(r"^(\d{1,2})([-./])(\d{1,2})\2(\d{4})(?=\s|T|/|$)", text)
        if numeric:
            try:
                text = date(int(numeric[4]), int(numeric[3]), int(numeric[1])).isoformat() + text[numeric.end():]
            except ValueError:
                return None
    stamp = TIMESTAMP.fullmatch(text)
    if stamp is None:
        return _parse_date(text)
    day = _parse_date(stamp["day"])
    if day is None or stamp["zone"] in {"-00:00", "-0000"}:
        return None
    hour, remainder = re.split(r"[:.]", stamp["clock"], maxsplit=1)
    hour = int(hour)
    if stamp["meridiem"]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if stamp["meridiem"].upper() == "PM" else 0)
    zone = (stamp["zone"] or "").upper()
    if zone in {"UTC", "GMT"}:
        zone = "Z"
    try:
        clock = datetime.fromisoformat(f"{day}T{hour:02d}:{remainder}{zone}")
        return clock.astimezone(timezone.utc) if clock.tzinfo is not None else clock
    except (ValueError, OverflowError):
        return None


def _precision(value: date | datetime) -> str:
    if isinstance(value, datetime):
        return "offset" if value.tzinfo is not None else "local"
    return "date"


@dataclass(frozen=True)
class Comparison:
    outcome: Outcome
    reason: str


def compare_amendment(
    *,
    linked: bool,
    corrigendum: bool,
    change_type: str | None,
    field_name: str | None,
    verified: bool,
    current_value: str | None,
    previous_value: str | None,
    revised_value: str | None,
) -> Comparison:
    if not linked:
        return Comparison("unmatched_tender", "Link the corrigendum to a registered tender first.")
    if change_type != "deadline" or not is_submission_deadline(field_name):
        return Comparison("unsupported_field", "This phase supports submission deadline changes only.")
    if not corrigendum or not verified:
        return Comparison("insufficient_evidence", "A classified corrigendum with verified evidence is required.")
    if not current_value or not current_value.strip():
        return Comparison("missing_current_value", "The registered tender has no submission deadline to compare.")
    current = normalize_deadline(current_value)
    previous = normalize_deadline(previous_value)
    revised = normalize_deadline(revised_value)
    if current is None or previous is None or revised is None:
        return Comparison("insufficient_evidence", "All three deadlines must be valid and unambiguous.")
    if current == revised:
        return Comparison("already_reflected", "The registered deadline already equals the proposed deadline.")
    if len({_precision(current), _precision(previous), _precision(revised)}) != 1:
        return Comparison("insufficient_evidence", "Deadline precision or time-zone information differs.")
    if current != previous:
        return Comparison("conflict", "The registered deadline differs from both extracted values.")
    return Comparison("ready_to_apply", "Verified previous value matches the registered deadline.")
