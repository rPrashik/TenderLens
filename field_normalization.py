"""Conservative names for procurement fields with known semantics."""

import re


SUBMISSION_DEADLINE = "submission_deadline"
BID_OPENING = "bid_opening_datetime"

_SUBMISSION_LABELS = {
    "submission deadline", "bid submission deadline", "bid submission date",
    "bid submission end date", "bid submission end date time", "bid submission end datetime",
    "bid submission closing date", "bid submission closing date time",
    "last date for submission of bids", "last date for bid submission",
    "closing date for bid submission", "closing date time for bid submission",
}
_OPENING_LABELS = {
    "bid opening", "bid opening date", "bid opening time", "bid opening date time",
    "bid opening datetime", "date of bid opening", "date time of bid opening",
    "technical bid opening date", "technical bid opening date time",
}


def label_key(value: str | None) -> str:
    words = re.findall(r"[^\W_]+", (value or "").casefold())
    return " ".join(word for word in words if word != "and")


def canonical_field(value: str | None) -> str | None:
    label = label_key(value)
    if label in _SUBMISSION_LABELS:
        return SUBMISSION_DEADLINE
    if label in _OPENING_LABELS:
        return BID_OPENING
    return None
