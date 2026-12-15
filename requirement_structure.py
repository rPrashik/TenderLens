"""Source-bound clause references and conservative qualification conditions."""

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, Field


VERSION = "structure-v1"


class ClauseReference(BaseModel):
    original: str
    section: str | None = None
    path: tuple[str, ...] = ()
    role: Literal["clause", "subset", "container"] = "clause"
    pages: tuple[int, ...] = ()


def parse_reference(value, *, heading=None, pages=()):
    if not value or not value.strip():
        return None
    text = " ".join(unicodedata.normalize("NFKC", value).split()).casefold()
    role = "subset" if re.search(r"\s+(?:subset|\(subset\))$", text) else "clause"
    text = re.sub(r"\s+(?:subset|\(subset\))$", "", text)
    if heading:
        match = re.match(r"^\s*([A-Z]|[IVXLCDM]+)[.)]\s+", heading)
        parent = f"section:{match[1].casefold()}" if match else None
    else:
        parent = None
    explicit = re.fullmatch(r"(section|annexure|schedule)\s+([a-z0-9]+)(?:\s*,?\s*(?:clause|item)\s+(.+))?", text)
    dotted = re.fullmatch(r"([a-z]+)\s*\.\s*(\d.*)", text)
    if explicit:
        parent, text = f"{explicit[1]}:{explicit[2]}", explicit[3] or ""
        if not text:
            role = "container"
    elif dotted:
        parent, text = f"section:{dotted[1]}", dotted[2]
    elif re.fullmatch(r"[ivxlcdm]+[.)]?", text):
        parent, text, role = f"section:{text.rstrip('.)')}", "", "container"
    else:
        text = re.sub(r"^clause\s+", "", text)
    path = ()
    if text:
        if not re.fullmatch(r"\d+(?:\s*\.\s*\d+)*(?:\s*\([a-z0-9]+\))*[.)]?", text):
            return None
        path = tuple(re.findall(r"\d+|[a-z]+", text))
    return ClauseReference(original=value, section=parent, path=path, role=role, pages=tuple(sorted(set(pages))))


def equivalent_reference(expected, actual):
    if expected is None or actual is None:
        return False
    return (expected.section, expected.path, expected.role) == (actual.section, actual.path, actual.role)


class Condition(BaseModel):
    kind: str
    original: str
    canonical: str
    pages: tuple[int, ...] = ()
    connective: Literal["AND", "OR", "unspecified"] = "unspecified"
    requires_review: bool = False


def canonical_text(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    for pattern, replacement in (
        (r"\bgovt\.?\b", "government"), (r"\bcomprehensive annual maintenance contract\b|\bannual maintenance contract\b", "amc"),
        (r"\brepute organization\b", "reputable organization"), (r"&", " and "),
        (r"\bcompleted (?:assignments|projects)\b", "completed work"),
    ):
        text = re.sub(pattern, replacement, text)
    return " ".join(re.findall(r"[^\W_]+", text))


PATTERNS = (
    ("experience_after_registration", r"\bafter (?:the )?(?:firm(?:'s)? |company(?:'s)? )?registration\b", False),
    ("client_restriction", r"\b(?:work|experience|projects?)\s+(?:with|for|in)\s+(?:qualifying\s+)?(?:the\s+)?(?:government|govt\.?|public sector|private sector|universit(?:y|ies)|hospitals?|institutions?)\b[^.;]*", True),
    ("client_restriction", r"\b(?:procurement|awarded|performed|delivered)\s+(?:for|to)\s+(?:the\s+)?(?:government|govt\.?|public sector|private sector|universit(?:y|ies)|hospitals?)\b[^.;]*", True),
    ("office_location", r"\b(?:(?:proper|registered|local|branch)\s+)?office\s+(?:located\s+)?(?:in|within|at)\s+[^.;]+", True),
    ("service_center_location", r"\bservice cent(?:re|er)\s+(?:located\s+)?(?:in|within|at)\s+[^.;]+", True),
    ("project_location", r"\b(?:projects?|work|services)\s+(?:completed|performed|delivered|executed)\s+(?:in|within|at)\s+[^.;]+", True),
    ("historical_cutoff", r"\b(?:as on|as of|by|ending)\s+(?:\d{4}-\d{2}-\d{2}|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+\s+\d{4})\b", False),
    ("completion_status", r"\b(?:completed|ongoing)\s+(?:projects?|assignments?|contracts?|works?)\b", False),
    ("financial_period", r"\b(?:each|last|preceding|previous)\s+(?:(?:\d+|two|three|four|five)\s+)?financial years?\b", False),
    ("certification_scope", r"\b(?:certification|certificate)\s+(?:covering|for|scoped to)\s+[^.;]+", True),
    ("service_type", r"\bproviding\s+(?:amc|annual maintenance contract|managed services|cloud migration|application support)\b[^.;]*", False),
    ("subperiod", r"\b(?:out of|within|including)\s+(?:the\s+)?(?:required\s+)?[^.;]{0,90}\byears?\b", True),
    ("negative_compliance", r"\b(?:not|never)\s+(?:have been\s+|be\s+|been\s+)?(?:blacklisted|debarred)\b[^.;]*", False),
    ("exemption", r"\b(?:unless|exempt(?:ed|ion)?|except where|subject to|provided that|only if)\b[^.;]*", True),
    ("similar_service", r"\b(?:same kind of work|comparable (?:work|services)|similar (?:work|services))\b[^.;]*", False),
)


def conditions(text, pages=()):
    output = []
    for kind, pattern, review in PATTERNS:
        for match in re.finditer(pattern, text, re.I):
            value = match.group().strip()
            canonical = canonical_text(value)
            connectors = set(re.findall(r"\b(?:and|or)\b", canonical))
            connective = next(iter(connectors)).upper() if len(connectors) == 1 else "unspecified"
            output.append(Condition(kind=kind, original=value, canonical=canonical, pages=tuple(sorted(set(pages))),
                                    connective=connective, requires_review=review))
    return output


def condition_key(value):
    key = canonical_text(value)
    # Obligation wrappers do not change the location or completion restriction.
    key = re.sub(r"^(?:must|shall|should)\s+(?:have|hold|possess)\s+(?:a\s+)?", "", key)
    return key
