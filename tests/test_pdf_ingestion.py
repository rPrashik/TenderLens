from hashlib import sha256

import pymupdf
import pytest

from pdf_ingestion import ExtractedPage, InvalidPDF, extract_pages, ingest_pdf


def make_pdf(*page_texts, **save_options):
    with pymupdf.open() as document:
        for text in page_texts:
            page = document.new_page()
            if text:
                page.insert_text((72, 72), text)
        return document.tobytes(**save_options)


def test_extracts_original_text_and_one_based_page_numbers():
    content = make_pdf("Tender  requirements", "", "Corrigendum")

    assert extract_pages(content) == (
        ExtractedPage(1, "Tender  requirements\n", False),
        ExtractedPage(2, "", False),
        ExtractedPage(3, "Corrigendum\n", False),
    )


def test_flags_image_only_page_for_ocr():
    with pymupdf.open() as document:
        original = document.new_page()
        original.insert_text((72, 72), "Scanned tender")
        scan = original.get_pixmap()
        page = document.new_page()
        page.insert_image(page.rect, pixmap=scan)
        content = document.tobytes()

    assert extract_pages(content)[1] == ExtractedPage(2, "", True)


@pytest.mark.parametrize(
    ("content", "message"),
    [(b"", "empty"), (b"not a PDF", "could not be read")],
)
def test_invalid_uploads_are_not_saved(tmp_path, content, message):
    with pytest.raises(InvalidPDF, match=message):
        ingest_pdf(content, tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("password", ["secret", ""])
def test_rejects_encrypted_pdf(password):
    content = make_pdf(
        "Confidential",
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        owner_pw="owner-secret",
        user_pw=password,
    )

    with pytest.raises(InvalidPDF, match="encrypted"):
        extract_pages(content)


def test_duplicate_upload_reuses_existing_file(tmp_path):
    content = make_pdf("Tender")

    first = ingest_pdf(content, tmp_path)
    second = ingest_pdf(content, tmp_path)

    digest = sha256(content).hexdigest()
    assert first.sha256 == second.sha256 == digest
    assert first.path == second.path == tmp_path / f"{digest}.pdf"
    assert first.duplicate is False
    assert second.duplicate is True
    assert list(tmp_path.iterdir()) == [first.path]
    assert first.path.read_bytes() == content


def test_distinct_uploads_keep_both_original_files(tmp_path):
    tender = make_pdf("Tender")
    corrigendum = make_pdf("Updated tender")

    first = ingest_pdf(tender, tmp_path)
    second = ingest_pdf(corrigendum, tmp_path)

    assert first.path != second.path
    assert second.duplicate is False
    assert first.path.read_bytes() == tender
    assert second.path.read_bytes() == corrigendum
