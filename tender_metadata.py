"""Conservative extraction of invitation and schedule metadata."""

import re

from amendment_comparison import normalize_deadline
from schemas import DocumentMetadata, MetadataCandidate, MetadataEvidence


FIELDS = tuple(key for key in DocumentMetadata.model_fields if key != "document_type")
IDENTIFIER = re.compile(
    r"\b(?:tender\s+(?:(?:enquiry|reference)\s+)?(?:id|no\.?|number)|tender\s+reference|(?:NIT|RFP|Ref\.)\s*(?:No\.?|Number))"
    r"[ \t]*[:#]?[ \t]*([A-Za-z0-9][A-Za-z0-9_./–-]*\d[A-Za-z0-9_./–-]*|\d+)(?!\w)", re.I,
)
DATE = r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}[./-](?:[A-Za-z]{3,9}|\d{1,2})[./-]\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})"
CLOCK = r"\d{1,2}[:.]\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:[ \t]*(?:AM|PM)\b)?(?:[ \t]*hrs?\.?(?!\w))?(?:[ \t]*(?:UTC|GMT|IST|[ECMP][SD]T|CET|CEST|Z)\b|[ \t]*[+-]\d{2}:?\d{2})?"
STAMP = re.compile(rf"(?P<day>{DATE})(?:(?:T|\s+(?:at\s+)?|\s*\([^)]{{1,16}}\)\s*)?(?P<clock>{CLOCK}))?", re.I)
LABELS = {
    "publication_date": r"(?:publication date|published on|date of publication)",
    "document_date": r"(?:document date|issue date|date of issue|dated)",
    "pre_bid_meeting_date": r"pre[- ]bid (?:meeting|conference)",
    "download_deadline": r"(?:last date (?:for |of )?(?:download(?:ing)?|sale)|download(?:ing)? end date)",
    "bid_submission_deadline": r"(?:bid submission (?:deadline|end date(?:/time)?)|(?:last|closing) date (?:for |of )?(?:bid submission|submission)|(?:sealed )?(?:bids|quotations|tenders) (?:should|must|shall) reach)",
    "technical_bid_opening": r"(?:opening of technical bids?|technical bid opening)",
    "financial_bid_opening": r"(?:opening of (?:financial|price) bids?|(?:financial|price) bid opening)",
}
EVENT = re.compile("|".join(f"(?P<{key}>{value})" for key, value in LABELS.items()), re.I)
DURATION = re.compile(r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+(?:calendar\s+|working\s+)?(?:days?|months?|years?)\b", re.I)
RELATIVE = re.compile(r"\b(?:days?|months?|years?)\s+(?:from|after|before|of)\b", re.I)


def clean(value):
    return " ".join(value.split())


def normalize_stamp(match, *, day_first, india=False):
    clock = re.sub(r"\s*hrs?\.?(?=\s|$)", "", match["clock"] or "", flags=re.I)
    # IST is only unambiguous when the source establishes an Indian context.
    if india:
        clock = re.sub(r"\bIST\b", "+05:30", clock, flags=re.I)
    raw = match["day"] + (" " + clock if clock else "")
    value = normalize_deadline(raw, day_first=day_first)
    return value.isoformat() if value else None


def inspect_metadata(pages):
    found = {key: [] for key in FIELDS}

    def add(field, original, quoted, page, normalized=None, *, invalid=False):
        if original and quoted:
            candidate = MetadataCandidate(original_value=original.strip(), normalized_value=None if invalid else normalized or clean(original),
                                          source_page=page.number, evidence_quote=quoted.strip(), method="deterministic")
            if candidate not in found[field]:
                found[field].append(candidate)

    top = pages[:5]
    # Explicitly Indian invitations or unambiguous schedule dates can establish day-first order.
    india = any(re.search(r"\b(?:India|INR|Indian Rupees)\b|₹", p.text, re.I) for p in top)
    regional = india or any(re.search(r"\b(?:1[3-9]|2\d|3[01])[./-](?:0?[1-9]|1[0-2])[./-]\d{4}\b", p.text) for p in top)
    for page in pages:
        text = page.text
        if page in top:
            for match in IDENTIFIER.finditer(text):
                add("tender_id", match[1].rstrip("."), match[0], page)
        if page in pages[:2]:
            for match in re.finditer(r"(?im)^[ \t]*(?:sub(?:ject)?|(?:tender )?title)[ \t]*:[ \t]*([^\r\n]+(?:\r?\n(?![ \t]*(?:\r?$|\w+\s*:))[^\r\n]+)?)", text):
                title = re.sub(r"\s*[-–�]?\s*\breg\.\s*$", "", clean(match[1]), flags=re.I)
                add("tender_title", match[1], match[0], page, title)
            for match in re.finditer(r"(?im)^\s*(?:(?:issuing organi[sz]ation|procuring entity|issued by)\s*:\s*([^\r\n]+)|([A-Z][A-Za-z &.]{3,95}),\s*(?:(?:India|an? [^\n]{1,90}),\s*)?invites\b)", text):
                add("issuing_organization", match[1] or match[2], match[0], page)
            if page == pages[0]:
                for match in re.finditer(rf"(?m)^[ \t]*({DATE})[ \t]*\r?$", text[:text.lower().find("sir,") if "sir," in text.lower() else 850]):
                    stamp = STAMP.search(match[1])
                    value = normalize_stamp(stamp, day_first=regional, india=india)
                    add("document_date", match[1], match[0], page, value, invalid=value is None)
        # Date schedules can appear after the cover. Require the date in the same event block.
        for match in EVENT.finditer(text):
            key = match.lastgroup
            start = match.start()
            line_start = text.rfind("\n", 0, start) + 1
            before = text[line_start:start]
            if RELATIVE.search(before) or re.search(r"\bvalid(?:ity)?\b", before, re.I):
                continue
            tail = text[match.end():match.end() + 155]
            next_event = EVENT.search(tail)
            if next_event:
                tail = tail[:next_event.start()]
            stop = re.search(r"\.(?=\s+[A-Z])|\n[ \t]*\n", tail)
            if stop:
                tail = tail[:stop.start()]
            stamp = STAMP.search(tail)
            if not stamp or RELATIVE.search(tail[:stamp.start()]):
                continue
            absolute = normalize_stamp(stamp, day_first=regional, india=india)
            add(key, stamp[0], text[start:match.end() + stamp.end()], page, absolute, invalid=absolute is None)
            if key == "bid_submission_deadline" and "should reach" in match[0].casefold() and "financial" not in tail.casefold():
                opening = re.search(rf"\b(?:will be|shall be) opened on (?:the )?same day at\s+(?P<clock>{CLOCK})", tail[stamp.end():], re.I)
                if opening and re.search(r"technical bid", text[:start], re.I):
                    value = normalize_stamp(STAMP.fullmatch(stamp["day"] + " " + opening["clock"]), day_first=regional, india=india)
                    add("technical_bid_opening", opening[0],
                        text[start:match.end() + stamp.end() + opening.end()], page, value,
                        invalid=value is None)
        for field, clause in (
            ("bid_validity_period", r"\b(?:bid(?:s)? (?:validity|.{0,24}remain valid)|validity of (?:the )?(?:bid|offer))\b"),
            ("contract_duration", r"\b(?:initial period of contract|contract (?:period|duration)|period of (?:the )?contract)\b"),
        ):
            for match in re.finditer(clause, text, re.I):
                tail = text[match.end():match.end() + 105]
                duration = DURATION.search(tail)
                if duration:
                    add(field, duration[0], text[match.start():match.end() + duration.end()], page, duration[0].lower())
    return found


def resolve_metadata(found, pages, proposal=None):
    values, evidence = {}, {}
    for field, candidates in found.items():
        if not candidates and proposal is not None and (raw := getattr(proposal, field, None)):
            from evidence_validator import find_quote
            for page in pages[:5]:
                if exact := find_quote(raw, page.text):
                    candidates = [MetadataCandidate(original_value=raw, normalized_value=None, source_page=page.number,
                                                    evidence_quote=exact, method="llm")]
                    break
        normalized = {item.normalized_value.casefold(): item.normalized_value for item in reversed(candidates) if item.normalized_value}
        if len(normalized) == 1 and all(item.normalized_value for item in candidates):
            values[field] = next(iter(normalized.values()))
            evidence[field] = MetadataEvidence(status="verified", candidates=candidates)
        elif len(normalized) > 1:
            evidence[field] = MetadataEvidence(status="conflicting", candidates=candidates, review_reason="The original document gives competing values. Confirm the correct value before registration.")
        elif candidates:
            reason = "The value or its meaning could not be verified from the source context."
            if field in LABELS:
                reason = "Confirm the event and its absolute date. The source date is ambiguous, invalid, or lacks a clear event label."
            if field == "bid_submission_deadline" and any(RELATIVE.search(item.original_value) for item in candidates):
                reason = "The cited duration is relative to another event. Enter an absolute submission deadline from the schedule."
            evidence[field] = MetadataEvidence(status="requires_review", candidates=candidates, review_reason=reason)
        else:
            evidence[field] = MetadataEvidence(status="missing")
    return values, evidence
