"""Tuning-side regressions, separate from the frozen fictional challenge."""

import pytest

from evaluation import metrics
from evaluation.runner import prediction
from evaluation.schemas import Evidence, Item, Scope, TaskTruth, Truth
from evaluation.structured_accuracy import material_score, supports_conditions
from requirement_structure import conditions, equivalent_reference, parse_reference


@pytest.mark.parametrize(("text", "section", "path", "role"), [
    ("A.1", "section:a", ("1",), "clause"), ("A. 1", "section:a", ("1",), "clause"),
    ("Section A, Clause 1", "section:a", ("1",), "clause"), ("1.", None, ("1",), "clause"),
    ("1(a)", None, ("1", "a"), "clause"), ("3.2.1", None, ("3", "2", "1"), "clause"),
    ("Annexure II, Item 7", "annexure:ii", ("7",), "clause"), ("Schedule A", "schedule:a", (), "container"),
    ("Section IV", "section:iv", (), "container"), ("A.4 subset", "section:a", ("4",), "subset"),
])
def test_clause_reference_grammar(text, section, path, role):
    result = parse_reference(text, pages=(4, 3))
    assert (result.original, result.section, result.path, result.role, result.pages) == (text, section, path, role, (3, 4))


def test_repeated_labels_require_governing_scope():
    first = parse_reference("1.", heading="A. Eligibility Criteria")
    second = parse_reference("1.", heading="B. Eligibility Criteria")
    assert equivalent_reference(first, parse_reference("Section A, Clause 1"))
    assert not equivalent_reference(first, second)
    assert not equivalent_reference(first, parse_reference("1"))
    assert not equivalent_reference(first, parse_reference("A.1 subset"))


def test_conditions_preserve_alternatives_and_location_role():
    assert supports_conditions(["proper office in Nova & Grove"], ["proper office in Nova and Grove"])
    assert not supports_conditions(["proper office in Nova & Grove"], ["proper office in Nova or Grove"])
    assert not supports_conditions(["office in Groveton"], ["service center in Groveton"])
    assert {result.kind for result in conditions("Experience after registration. Projects completed in Fern County. "
                                                "ISO certification covering network support. Unless exempted by rule.")} >= {
        "experience_after_registration", "project_location", "certification_scope", "exemption"}


def test_material_scoring_preserves_strict_and_requires_grounded_source():
    quote = "The supplier must have a proper office in Willow & Lake."
    expected = Item(id="office", canonical="Registered office location", reviewed=True, evidence=[Evidence(page=1, quote=quote)],
                    attributes={"clause_reference": Truth(state="expected", values=["A.1"]),
                                "applicability_conditions": Truth(state="expected", values=[["proper office in Willow and Lake"]]),
                                "numeric_value": Truth(state="unannotated")})
    task = TaskTruth(scope=Scope(kind="document", complete=True), reviewed=True, items=[expected])
    values = {"clause_reference": "1", "normalized_clause_reference": parse_reference("1", heading="A. Eligibility Criteria").model_dump(),
              "structured_conditions": [item.model_dump() for item in conditions(quote)]}
    candidate = prediction(expected.canonical, values, [{"page": 1, "quote": quote}])
    assessed = material_score(task, metrics.evaluate("eligibility", task, [candidate], {1: quote}), {1: quote})
    assert assessed["strict_fully_correct"]["value"] == 0
    assert assessed["corrected_fully_correct"]["value"] == 1
    assert assessed["corrected_fields"]["denominator"] == 2
    bogus = candidate | {"citations": [{"page": 2, "quote": quote}]}
    evaluated = material_score(task, metrics.evaluate("eligibility", task, [bogus], {1: quote}), {1: quote})
    assert evaluated["identification"]["value"] == 1
    assert evaluated["corrected_fully_correct"]["value"] == 0
    assert evaluated["decision_correctness"]["value"] is None


def test_source_anchored_locator_spans_pages():
    from eligibility import extract_eligibility
    from pdf_ingestion import ExtractedPage

    pages = (ExtractedPage(3, "A. Eligibility Criteria:\n4. The supplier must have at least two years of experience in", False),
             ExtractedPage(4, "equipment AMC after registration, only if a local authorization applies.", False))
    result = extract_eligibility(pages, rules_only=True)
    criterion = next(row for row in result.criteria if row.canonical_identity == "maintenance_experience")
    assert criterion.normalized_clause_reference.section == "section:a"
    assert criterion.normalized_clause_reference.pages == (3, 4)
    assert any(qualifier.kind == "exemption" and qualifier.requires_review for qualifier in criterion.structured_conditions)


def test_freeze_preflight_reports_source_and_dataset_changes(monkeypatch):
    from evaluation import freeze

    before = {"source_fingerprints": {"code.py": "a"}, "dataset_manifest_hash": "old", "model": {}}
    after = {"source_fingerprints": {"code.py": "b"}, "dataset_manifest_hash": "new", "model": {}}
    monkeypatch.setattr(freeze, "snapshot", lambda dataset, model: after)
    assert set(freeze.verify(before, None)) == {"source_fingerprints", "dataset_manifest_hash", "code.py"}
