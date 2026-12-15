"""Extract PDF pages and store validated uploads by their content hash."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
import re

import pymupdf


class InvalidPDF(ValueError):
    """An upload could not be processed as a readable PDF."""


@dataclass(frozen=True)
class ExtractedPage:
    number: int
    text: str
    needs_ocr: bool
    transitions: tuple["TableTransition", ...] = ()


@dataclass(frozen=True)
class TableTransition:
    field: str
    previous: str
    revised: str
    headers: tuple[str, ...]
    bbox: tuple[float, float, float, float]
    quote: str
    day_first: bool


@dataclass(frozen=True)
class IngestedPDF:
    sha256: str
    pages: tuple[ExtractedPage, ...]
    path: Path
    duplicate: bool
    extraction_seconds: float = 0.0


def _table_transitions(page: pymupdf.Page, text: str) -> tuple[TableTransition, ...]:
    from field_normalization import label_key

    if not re.search(r"\b(?:existing|previous|original|old)\b", text, re.I) or not re.search(
        r"\b(?:revised|new|amended)\b", text, re.I,
    ):
        return ()
    records = []
    try:
        tables = page.find_tables().tables
    except (ValueError, RuntimeError):
        return ()
    for table in tables:
        rows = table.extract()
        columns = None
        for index, row in enumerate(rows):
            cells = [" ".join((cell or "").split()) for cell in row]
            if len(cells) != 3:
                columns = None
                continue
            roles = [label_key(cell) for cell in cells]
            previous = [i for i, role in enumerate(roles) if re.fullmatch(r"(?:existing|old|previous|original)(?: date(?: time)?| value)?", role)]
            revised = [i for i, role in enumerate(roles) if re.fullmatch(r"(?:revised|new|amended)(?: date(?: time)?| value)?", role)]
            if len(previous) == len(revised) == 1:
                field = next(i for i in range(3) if i not in (previous[0], revised[0]))
                columns = (field, previous[0], revised[0], tuple(cells)) if roles[field] in {
                    "description", "field", "event", "activity", "particulars", "milestone", "schedule",
                } else None
                continue
            if columns is None or not all(cells):
                continue
            field, old, new, headers = columns
            # Infer DMY only from the two dates in this same row, never from a tender ID or locale.
            numeric = [re.match(r"^(\d{1,2})[-./](\d{1,2})[-./]\d{4}\b", cells[i]) for i in (old, new)]
            day_first = any(match and int(match[1]) > 12 for match in numeric) and not any(
                match and int(match[2]) > 12 for match in numeric
            )
            bbox = tuple(table.rows[index].bbox)
            quote = page.get_textbox(bbox).strip()
            if quote:
                records.append(TableTransition(cells[field], cells[old], cells[new], headers, bbox, quote, day_first))
    return tuple(records)


def extract_pages(content: bytes, *, transitions: bool = True) -> tuple[ExtractedPage, ...]:
    """Return one record per page, preserving PyMuPDF's text verbatim."""
    if not content:
        raise InvalidPDF("The uploaded file is empty.")

    try:
        with pymupdf.open(stream=content, filetype="pdf") as document:
            return read_open_pdf(document, transitions=transitions)
    except (pymupdf.FileDataError, RuntimeError) as error:
        raise InvalidPDF("The PDF could not be read. It may be invalid or damaged.") from error


def read_open_pdf(document: pymupdf.Document, *, transitions: bool = True) -> tuple[ExtractedPage, ...]:
    if not document.is_pdf:
        raise InvalidPDF("The uploaded file is not a PDF.")
    if document.needs_pass or (document.metadata or {}).get("encryption"):
        raise InvalidPDF("This PDF is encrypted. Upload an unencrypted copy.")
    if document.page_count == 0:
        raise InvalidPDF("The PDF contains no pages.")
    pages = []
    for number, page in enumerate(document, start=1):
        text = page.get_text("text")
        needs_ocr = not text.strip() and bool(page.get_image_info())
        pages.append(ExtractedPage(number, text, needs_ocr, _table_transitions(page, text) if transitions else ()))
    return tuple(pages)


def ingest_pdf(content: bytes, storage_dir: Path, *, transitions: bool = True) -> IngestedPDF:
    """Validate an upload and save one local copy per SHA-256 hash."""
    digest = sha256(content).hexdigest()
    started = perf_counter()
    pages = extract_pages(content, transitions=transitions)
    extraction_seconds = perf_counter() - started
    storage_dir.mkdir(parents=True, exist_ok=True)
    path = storage_dir / f"{digest}.pdf"

    if path.exists():
        return IngestedPDF(digest, pages, path, duplicate=True, extraction_seconds=extraction_seconds)

    # Publish the completed file atomically. A concurrent upload can win
    # the race, but creating the hard link can never overwrite its file.
    temporary_path = None
    try:
        with NamedTemporaryFile(dir=storage_dir, suffix=".tmp", delete=False) as upload:
            temporary_path = Path(upload.name)
            upload.write(content)
        try:
            path.hardlink_to(temporary_path)
        except FileExistsError:
            return IngestedPDF(digest, pages, path, duplicate=True, extraction_seconds=extraction_seconds)
        return IngestedPDF(digest, pages, path, duplicate=False, extraction_seconds=extraction_seconds)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
