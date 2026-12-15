"""Source-only dataset preparation and review workflow checks."""

import pymupdf
import pytest

from evaluation import annotations, preparation
from evaluation.dataset import Dataset
from evaluation.schemas import Evidence, Item, Scope, TaskTruth, Truth


def test_source_inspection_and_html_rejection(tmp_path):
    source = tmp_path / "source.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((50, 50), "Tender notice")
        blank = pdf.new_page()
        image = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 10, 10), False)
        image.clear_with(200)
        blank.insert_image(pymupdf.Rect(10, 10, 20, 20), pixmap=image)
        pdf.new_page()
        pdf.save(source)
    report = preparation.inspect_pdf(source)
    assert report["pages"] == 3
    assert report["text_pages"] == [1]
    assert report["image_only_pages"] == [2]
    assert report["no_text_or_images_pages"] == [3]
    invalid = tmp_path / "error.pdf"
    invalid.write_text("<html>404</html>", encoding="utf-8")
    with pytest.raises(ValueError, match="HTML"):
        preparation.inspect_pdf(invalid)


def test_draft_worksheet_and_coverage_then_item_review(tmp_path):
    dataset = Dataset(tmp_path / "datasets" / "manifest.json", tmp_path)
    source = tmp_path / "source.txt"
    source.write_text("At least two years of experience.", encoding="utf-8")
    entry = dataset.register(source, "fixture", document_type="tender", source_type="synthetic_fixture",
                             tender_family="fixture", dataset_split="validation")
    draft = annotations.template(entry)
    blank = preparation.worksheet(entry, draft, ["p. 1 Eligibility heading"])
    assert "| eligibility | |" in blank and "Ambiguous" in blank
    item = Item(id="experience", canonical="Experience", evidence=[Evidence(page=1, quote="At least two years of experience.")],
                attributes={"operator": Truth(state="expected", values=["greater_than_or_equal"])})
    draft.tasks["eligibility"] = TaskTruth(scope=Scope(kind="pages", pages=[1]), items=[item])
    first = annotations.publish(dataset, draft)
    worksheet = preparation.worksheet(entry, draft, ["p. 1 Eligibility heading"], {"experience": "Clause A|1"})
    assert "greater_than_or_equal" in worksheet and "Clause A\\|1" in worksheet
    assert preparation.coverage(dataset)["tasks"]["eligibility"]["draft_expected_items"] == 1
    second = annotations.review(dataset, "fixture", "Reviewer", "eligibility", ["experience"])
    assert first.name == "v1.json" and first.exists() and second.name == "v2.json"
    report = preparation.coverage(dataset)
    assert report["tasks"]["eligibility"]["reviewed_expected_items"] == 1
    assert report["tasks"]["eligibility"]["unreviewed_scopes"] == 1
    assert report["tasks"]["eligibility"]["complete_reviewed_scopes"] == 0
