"""Identify portal snapshots and retain their source context for review."""

from dataclasses import replace
import re

from amendment_comparison import normalize_deadline
from field_normalization import canonical_field
from pdf_ingestion import ExtractedPage
from schemas import DocumentChange, EvidenceReference


PORTAL_HEADING = re.compile(r"(?im)^\s*Published Corrigendum Details\s*$")
PORTAL_SECTION = re.compile(r"(?im)^\s*(?:Corrigendum\s*:\s*\d+|Details Before Corrigendum)\s*$")
CRITICAL_DATES = re.compile(r"(?im)^\s*Critical Dates\s*$")
REFERENCE_HEADING = re.compile(
    r"(?im)^\s*(?:Amendment History|Historical Amendments|Previous Corrigenda|Earlier Amendments|"
    r"Historical Schedule|Illustrative Example|For Reference Only)\s*[:.]?\s*$"
)
OPERATIVE_HEADING = re.compile(
    r"(?im)^\s*(?:Current Amendments?|Operative Amendments?|Revised Schedule|"
    r"This Corrigendum is being published to modify the dates as follows)\s*[:.]?\s*$"
)
SNAPSHOT_ROW = re.compile(
    r"(?im)^(?P<field>[^\n]+)(?:\n[ \t]*|[ \t]{2,})(?P<value>\d{1,2}-[A-Za-z]+-\d{4}[^\n]*)$"
)


def portal_sections(pages: tuple[ExtractedPage, ...]) -> dict[int, int]:
    """Return the offsets of identified portal snapshots, including continuations."""
    sections = {}
    continuing = False
    for page in pages:
        named_section = PORTAL_SECTION.search(page.text)
        has_dates = CRITICAL_DATES.search(page.text)
        if PORTAL_HEADING.search(page.text) and named_section and has_dates:
            sections[page.number] = named_section.start()
            continuing = True
        elif continuing and has_dates and not page.transitions:
            sections[page.number] = 0
        else:
            continuing = False
    return sections


def operative_input(pages: tuple[ExtractedPage, ...]) -> tuple[ExtractedPage, ...]:
    sections = portal_sections(pages)
    return tuple(
        replace(page, text=page.text[:sections[page.number]]) if page.number in sections and not page.transitions else page
        for page in pages
    )


def reference_context(text: str, offset: int) -> bool:
    """Check explicit section headings on a mixed page before trusting a transition."""
    before = text[:offset]
    history = max((match.start() for match in REFERENCE_HEADING.finditer(before)), default=-1)
    operative = max((match.start() for match in OPERATIVE_HEADING.finditer(before)), default=-1)
    return history > operative


def matching_publication_date(
    pages: tuple[ExtractedPage, ...], sections: dict[int, int], operative: list[DocumentChange],
) -> tuple[str, int] | None:
    expected = {(change.canonical_field, change.revised_value) for change in operative if change.canonical_field}
    if not expected:
        return None
    matches = set()
    for page in pages:
        if page.number not in sections:
            continue
        source = page.text[sections[page.number]:]
        headings = list(PORTAL_SECTION.finditer(source))
        for index, heading in enumerate(headings):
            if not heading.group().strip().casefold().startswith("corrigendum"):
                continue
            end = headings[index + 1].start() if index + 1 < len(headings) else len(source)
            block = source[heading.end():end]
            critical = CRITICAL_DATES.search(block)
            if critical is None or not re.search(r"(?im)^\s*Published Date\s*$", block[:critical.start()]):
                continue
            snapshot = set()
            for row in SNAPSHOT_ROW.finditer(block[critical.end():]):
                field = canonical_field(row["field"])
                value = normalize_deadline(row["value"])
                if field and value:
                    snapshot.add((field, value.isoformat()))
            if not expected.issubset(snapshot):
                continue
            candidates = re.findall(
                r"(?im)^\s*(\d{1,2}-[A-Za-z]+-\d{4}\s+\d{1,2}:\d{2}\s+(?:AM|PM))\s*$",
                block[:critical.start()],
            )
            if len(candidates) == 1 and (publication := normalize_deadline(candidates[0])):
                matches.add((publication.isoformat().split("T")[0], page.number))
    return next(iter(matches)) if len(matches) == 1 else None


def snapshot_references(pages: tuple[ExtractedPage, ...], sections: dict[int, int]) -> list[DocumentChange]:
    changes = []
    section_label = "Published corrigendum details"
    for page in pages:
        if page.number not in sections:
            continue
        text = page.text[sections[page.number]:]
        headings = list(PORTAL_SECTION.finditer(text))
        heading_index = 0
        for row in SNAPSHOT_ROW.finditer(text):
            while heading_index < len(headings) and headings[heading_index].start() <= row.start():
                section_label = headings[heading_index].group().strip()
                heading_index += 1
            field = canonical_field(row["field"])
            timestamp = normalize_deadline(row["value"])
            if field and timestamp is not None:
                reference = EvidenceReference(
                    page=page.number, quote=row.group().strip(), method="snapshot", field_label=row["field"].strip(),
                    headers=(section_label, "Critical Dates"),
                )
                changes.append(DocumentChange(
                    change_type="deadline", field_name=row["field"].strip(), canonical_field=field,
                    revised_value=timestamp.isoformat(), scope="historical", source_page=page.number,
                    evidence_quote=reference.quote, source_references=[reference],
                ))
        if headings:
            section_label = headings[-1].group().strip()
    return changes
