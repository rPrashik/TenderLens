"""Source-only PDF inspection, reviewer worksheets and dataset coverage."""

from collections import Counter, defaultdict
from pathlib import Path

import pymupdf

from . import annotations
from .dataset import digest


def inspect_pdf(path):
    """Inspect PDF structure without running document extraction pipelines."""
    path = Path(path)
    source = path.read_bytes()
    if b"%PDF-" not in source[:1024]:
        raise ValueError(f"{path.name} is not a PDF. Check whether the download contains an HTML error page.")
    try:
        with pymupdf.open(stream=source, filetype="pdf") as pdf:
            if pdf.needs_pass or not len(pdf):
                raise ValueError(f"{path.name} is encrypted or has no pages.")
            text_pages, images, blank, tables, table_errors = [], [], [], [], []
            for page in pdf:
                number = page.number + 1
                if page.get_text().strip():
                    text_pages.append(number)
                elif page.get_image_info():
                    images.append(number)
                else:
                    blank.append(number)
                try:
                    found = page.find_tables().tables
                    if len(found) >= 2 or any(table.row_count >= 3 and table.col_count >= 3 for table in found):
                        tables.append(number)
                except (ValueError, RuntimeError):
                    table_errors.append(number)
            return {"filename": path.name, "sha256": digest(source), "pages": len(pdf),
                    "text_pages": text_pages, "image_only_pages": images, "no_text_or_images_pages": blank,
                    "table_heavy_pages": tables, "table_detection_errors": table_errors}
    except RuntimeError as error:
        raise ValueError(f"{path.name} could not be opened as a PDF.") from error


def _cell(value):
    return " ".join(str(value).split()).replace("|", "\\|")


def worksheet(entry, annotation, navigation, reviewer_notes=None):
    notes = reviewer_notes or {}
    lines = [f"# {entry.filename} review worksheet", "",
             f"**{entry.dataset_split}** · {annotation.status} v{annotation.version} · PDF pages are one-based.",
             "", "## Source navigation", ""]
    lines.extend(f"- {location}" for location in navigation)
    lines.extend([
        "", "## Review instructions", "",
        "Use **Accepted** for an accurate row, **Corrected** when editing the interpretation or citation, "
        "**Rejected** when the proposed row should be removed, and **Ambiguous** when the source does not support a clean decision.",
        "Record corrections with exact source wording and page numbers. Create a new draft revision for edits, keeping prior versions intact.",
        "Use an individual item review or a bounded page/section review. Claim complete coverage only after checking every item within those bounds.",
        "Use unannotated for unknown or unchecked fields. Use absent only for confirmed missing information. Record a "
        "not-applicable explanation with an unannotated field so it stays outside scoring. Use unresolved for ambiguities "
        "and conflicting for competing values backed by the source. Review status is independent of those values.",
        "", "## Annotation worksheet", "",
        "| Task | Requirement ID | Page | Original clause | Proposed interpretation | Operator | Threshold | Conditions | Evidence | Decision | Corrections | Notes |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ])
    for name, task in annotation.tasks.items():
        for item in task.items or [None]:
            if item is None:
                lines.append(f"| {name} | | | | | | | | | | | |")
                continue
            def field(key):
                answer = item.attributes.get(key)
                return " / ".join(map(str, answer.values)) if answer and answer.values else ""

            source = "; ".join(f"p. {ref.page} {ref.quote}" for ref in item.evidence)
            interpretation = item.canonical
            details = ", ".join(value for value in (field("category"), field("value"), field("document_type"),
                                                    field("measurement_period"), field("mandatory_status"),
                                                    field("mandatory")) if value)
            if details:
                interpretation += f" ({details})"
            cells = (name, item.id, ", ".join(map(str, sorted({ref.page for ref in item.evidence}))), source,
                     interpretation, field("operator"), " ".join(filter(None, (field("numeric_value"), field("unit")))),
                     field("applicability_conditions"), ", ".join(f"PDF p. {ref.page}" for ref in item.evidence),
                     "", "", notes.get(item.id, ""))
            lines.append("| " + " | ".join(_cell(value) for value in cells) + " |")
    return "\n".join(lines) + "\n"


def coverage(dataset):
    documents = dataset.load().documents
    scopes = defaultdict(Counter)
    empty_records = 0
    for entry in documents:
        annotation = annotations.load(dataset, entry)
        empty_records += not annotation or not any(task.items for task in annotation.tasks.values())
        for name, task in (annotation.tasks.items() if annotation else ()):
            scopes[name]["unreviewed_scopes"] += not task.reviewed
            scopes[name]["draft_expected_items"] += sum(item.state == "expected" and not item.reviewed for item in task.items)
            scopes[name]["reviewed_expected_items"] += sum(item.state == "expected" and item.reviewed for item in task.items)
            scopes[name]["complete_reviewed_scopes"] += task.reviewed and task.scope.complete
    return {"records": len(documents), "unique_original_pdfs": len({
                entry.sha256 for entry in documents if entry.source_type == "real_public_document"
                and Path(entry.path).suffix.lower() == ".pdf"}),
            "distinct_source_families": len({" ".join(entry.tender_family.casefold().split()) for entry in documents}),
            "by_source": dict(Counter(entry.source_type for entry in documents)),
            "by_split": dict(Counter(entry.dataset_split for entry in documents)),
            "by_annotation_status": dict(Counter(entry.annotation_status for entry in documents)),
            "records_without_semantic_items": empty_records,
            "unreviewed_scopes": sum(counts["unreviewed_scopes"] for counts in scopes.values()),
            "tasks_with_reviewed_gold": sorted(name for name, counts in scopes.items()
                                                if counts["reviewed_expected_items"] or counts["complete_reviewed_scopes"]),
            "tasks": {name: dict(counts) for name, counts in sorted(scopes.items())}}
