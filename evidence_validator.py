"""Check change citations and conservatively verify explicit before/after pairs."""

import re
from time import perf_counter

from amendment_comparison import normalize_deadline
from corrigendum_sources import matching_publication_date, portal_sections, reference_context, snapshot_references
from field_normalization import SUBMISSION_DEADLINE, canonical_field, label_key
from pdf_ingestion import ExtractedPage
from schemas import (
    DocumentChange, DocumentExtraction, DocumentMetadata, EvidenceReference, ReviewChange,
    ValidatedExtraction,
)


DEADLINE_TRANSITION = re.compile(
    r"(?P<field>.+?) (?:has been |is )?(?:extended|revised|changed|reduced|shortened|brought forward) "
    r"from (?P<previous>.+?) to (?P<revised>.+)",
    re.IGNORECASE,
)
LABELLED_TRANSITION = re.compile(
    r"(?P<field>[^:;]+): (?:previous|original|existing|old)\s*:?\s+"
    r"(?P<previous>.+?)[;,] (?:revised|new)\s*:?\s+(?P<revised>.+)",
    re.IGNORECASE,
)
def _normalize_space(text: str) -> str:
    return " ".join(text.split())


def find_quote(quotation: str, text: str) -> str | None:
    tokens = quotation.replace(r"\n", "\n").replace(r"\r", "\r").split()
    if not tokens:
        return None
    pattern = r"\s+".join(re.escape(token) for token in tokens)
    if tokens[0][0].isalnum():
        pattern = r"(?<!\w)" + pattern
    if tokens[-1][-1].isalnum():
        pattern += r"(?!\w)"
    occurrence = re.search(pattern, text)
    return occurrence.group() if occurrence else None


def _check_values(change: DocumentChange) -> str | None:
    if change.change_type != "deadline":
        from requirement_amendments import validate_literal
        if validate_literal(change):
            return None
    if not all((change.change_type, change.field_name, change.previous_value, change.revised_value)):
        return "The change category, field, and both values are required to verify a change."

    quote = _normalize_space(change.evidence_quote).rstrip(".")
    match = DEADLINE_TRANSITION.fullmatch(quote) or LABELLED_TRANSITION.fullmatch(quote)
    if match is None:
        return "The quote matches the page, but its wording does not independently establish both values."

    expected = canonical_field(change.field_name)
    quoted = canonical_field(match["field"])
    if quoted == SUBMISSION_DEADLINE and expected != quoted:
        return "The extracted field does not match the bid submission deadline in the quote."
    if not (expected and expected == quoted) and label_key(change.field_name) != label_key(match["field"]):
        return "The extracted field does not match the field in the quote."

    previous = _normalize_space(change.previous_value)
    revised = _normalize_space(change.revised_value)
    quoted_previous = match["previous"]
    quoted_revised = match["revised"]
    if change.change_type == "deadline":
        extracted = (normalize_deadline(previous), normalize_deadline(revised))
        quoted = (normalize_deadline(quoted_previous), normalize_deadline(quoted_revised))
        if None in quoted:
            return "The quotation contains an ambiguous or invalid deadline. Confirm it against the PDF."
        if extracted != quoted:
            return "The previous or revised value does not match its role in the quote."
        if extracted[0] == extracted[1]:
            return "The previous and revised values are identical."
        return None
    if (previous, revised) != (quoted_previous, quoted_revised):
        return "The previous or revised value does not match its role in the quote."
    if previous == revised:
        return "The previous and revised values are identical."
    return None


def _normalized_model_change(change: DocumentChange) -> DocumentChange:
    field = canonical_field(change.field_name)
    source_page = change.source_page
    if source_page is None and change.evidence_quote and change.source_references:
        refs = change.source_references
        # A nested citation can locate an identical top-level quote. It does not bypass
        # the page, historical-context or explicit before/after checks below.
        if all(ref.method == "text" and _normalize_space(ref.quote) == _normalize_space(change.evidence_quote)
               for ref in refs) and len({ref.page for ref in refs}) == 1:
            source_page = refs[0].page
    return change.model_copy(update={
        "canonical_field": field,
        "change_type": "deadline" if field else change.change_type,
        "source_references": [],
        "source_page": source_page,
    })


def _identity(change: DocumentChange) -> tuple[str, str, str] | None:
    field = change.canonical_field
    previous = normalize_deadline(change.previous_value)
    revised = normalize_deadline(change.revised_value)
    if field and previous is not None and revised is not None:
        return field, previous.isoformat(), revised.isoformat()
    return None


def _matches_table(change: DocumentChange, row, page: int) -> bool:
    if change.source_page not in (None, page) or change.canonical_field != canonical_field(row.field):
        return False
    values = (change.previous_value, change.revised_value)
    source = (row.previous, row.revised)
    return tuple(normalize_deadline(value, day_first=row.day_first) for value in values) == tuple(
        normalize_deadline(value, day_first=row.day_first) for value in source
    )


def _merge_verified(changes: list[DocumentChange]) -> list[DocumentChange]:
    merged = []
    seen = {}
    for change in changes:
        key = _identity(change)
        if key is None:
            merged.append(change)
        elif key in seen:
            original = seen[key]
            for reference in change.source_references:
                if reference not in original.source_references:
                    original.source_references.append(reference)
        else:
            seen[key] = change
            merged.append(change)
    return merged


def validate_evidence(
    extraction: DocumentExtraction,
    pages: tuple[ExtractedPage, ...],
    notices: list[str] | None = None,
) -> ValidatedExtraction:
    """Separate confirmed field/value pairs from changes that need review."""
    started = perf_counter()
    page_text = {page.number: page.text for page in pages}
    verified = []
    unverified = []
    document_type = extraction.document_type or "unknown"
    classification = extraction.classification
    if classification is not None:
        if classification.document_type == "unrelated":
            document_type = "unrelated"
        elif document_type != (extraction.manual_type or classification.document_type):
            document_type = "unknown"
    changes = [_normalized_model_change(change) for change in extraction.changes or []] if document_type == "corrigendum" else []
    if document_type == "corrigendum":
        from requirement_amendments import literal_candidates
        for literal in literal_candidates(pages):
            if not any((prior.source_page, _normalize_space(prior.evidence_quote or "")) ==
                       (literal.source_page, _normalize_space(literal.evidence_quote or "")) and prior.scope not in {"historical", "duplicate", "ambiguous"}
                       and (prior.field_name, prior.previous_value, prior.revised_value) ==
                       (literal.field_name, literal.previous_value, literal.revised_value) for prior in changes):
                changes.append(literal)
    sections = portal_sections(pages) if document_type == "corrigendum" else {}
    history = snapshot_references(pages, sections)
    used = set()
    if document_type == "corrigendum":
        for page in pages:
            for row in page.transitions:
                if page.number in sections and not find_quote(row.quote, page.text[:sections[page.number]]):
                    continue
                field = canonical_field(row.field)
                previous = normalize_deadline(row.previous, day_first=row.day_first)
                revised = normalize_deadline(row.revised, day_first=row.day_first)
                if not field or previous is None or revised is None or previous == revised:
                    continue
                matching = [(index, item) for index, item in enumerate(changes) if _matches_table(item, row, page.number)]
                references = [EvidenceReference(page=page.number, quote=row.quote, method="table",
                                                field_label=row.field, bbox=row.bbox, headers=row.headers)]
                for index, item in matching:
                    used.add(index)
                    exact = find_quote(item.evidence_quote or "", page.text) if item.source_page == page.number else None
                    if exact:
                        references.append(EvidenceReference(
                            page=page.number, quote=exact, method="text", field_label=item.field_name,
                        ))
                original = matching[0][1] if matching else DocumentChange(field_name=row.field)
                offset = page.text.find(find_quote(row.quote, page.text) or row.quote)
                historical = offset >= 0 and reference_context(page.text, offset)
                change = original.model_copy(update={
                    "canonical_field": field, "change_type": "deadline", "previous_value": previous.isoformat(),
                    "revised_value": revised.isoformat(), "source_page": page.number, "evidence_quote": row.quote,
                    "scope": "historical" if historical else "operative", "source_references": references,
                })
                (history if historical else verified).append(change)

    for index, change in enumerate(changes):
        if index in used:
            continue
        quotation = change.evidence_quote or ""
        if change.source_page not in page_text:
            issue = "The cited page is missing or does not exist in the PDF."
        elif not quotation.strip():
            issue = "The change has no supporting quotation."
        else:
            exact_quote = find_quote(quotation, page_text[change.source_page])
            if exact_quote is None:
                issue = "The quotation was not found on the cited page."
            else:
                historical_start = sections.get(change.source_page)
                if historical_start is not None and find_quote(quotation, page_text[change.source_page][historical_start:]):
                    # Keep actual snapshot rows, not model-created before/after pairs drawn across snapshots.
                    continue
                change = change.model_copy(update={
                    "evidence_quote": exact_quote, "source_references": [
                        EvidenceReference(page=change.source_page, quote=exact_quote, method="text", field_label=change.field_name),
                    ],
                })
                if reference_context(page_text[change.source_page], page_text[change.source_page].find(exact_quote)):
                    history.append(change.model_copy(update={"scope": "historical"}))
                    continue
                issue = _check_values(change)
                if issue is None and change.scope in {"historical", "duplicate", "ambiguous"}:
                    issue = "The extraction flagged this reference as historical or ambiguous. Confirm its operative scope."
        if issue:
            unverified.append(ReviewChange(change=change.model_copy(update={"scope": "ambiguous"}), issues=[issue]))
        else:
            if change.canonical_field:
                change = change.model_copy(update={
                    "scope": "operative",
                    "previous_value": normalize_deadline(change.previous_value).isoformat(),
                    "revised_value": normalize_deadline(change.revised_value).isoformat(),
                })
            verified.append(change)

    verified = _merge_verified(verified)
    verified_values = {(change.canonical_field, change.revised_value) for change in verified}
    for reference in history:
        if (reference.canonical_field, reference.revised_value) in verified_values:
            reference.scope = "duplicate"
    verified_keys = {_identity(change) for change in verified} - {None}
    unverified = [item for item in unverified if _identity(item.change) not in verified_keys]

    metadata = DocumentMetadata(document_type=document_type)
    if document_type in {"tender", "corrigendum"}:
        metadata = DocumentMetadata.model_validate(
            extraction.model_dump(include=set(DocumentMetadata.model_fields))
        )
    recorded_notices = list(notices or [])
    if document_type == "corrigendum" and not metadata.document_date:
        publication = matching_publication_date(pages, sections, verified)
        if publication:
            metadata.document_date, page = publication
            recorded_notices.append(f"Document date comes from the matching corrigendum's Published Date on page {page}.")
    return ValidatedExtraction(
        metadata=metadata,
        verified_changes=verified,
        unverified_changes=unverified,
        notices=recorded_notices,
        classification=extraction.classification,
        manual_type=extraction.manual_type,
        historical_references=history,
        diagnostics={**extraction.diagnostics, "evidence_validation_seconds": perf_counter() - started},
        metadata_evidence=extraction.metadata_evidence if document_type == "tender" else {},
    )
