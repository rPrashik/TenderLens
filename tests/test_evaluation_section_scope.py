"""Check that the controlled input and reviewed scoring scope stay separate."""

import pytest

from evaluation import annotations, runner
from evaluation.dataset import Dataset
from evaluation.schemas import Evidence, Item, Scope, TaskTruth, Truth
from evaluation.section_scope import bounded_pages, label_candidates
from pdf_ingestion import ExtractedPage


def test_bounded_section_retains_both_sides_of_page_break():
    pages = (ExtractedPage(3, "Prior scope\nEligibility starts\nTwo years of", False),
             ExtractedPage(4, "AMC experience.\nSelection starts\nOther condition", False))
    section = bounded_pages(pages, "3:Eligibility starts", "4:Selection starts")
    assert [page.text for page in section] == ["Eligibility starts\nTwo years of", "AMC experience.\n"]
    candidates = [runner.prediction("AMC", {}, [{"page": 3, "quote": "Two years of"}, {"page": 4, "quote": "AMC experience."}]),
                  runner.prediction("Other", {}, [{"page": 4, "quote": "Other condition"}])]
    assert [row["section"] for row in label_candidates(candidates, section, "eligibility")] == ["eligibility", None]
    with pytest.raises(ValueError, match="once"):
        bounded_pages(pages, "3:missing", "4:Selection starts")


@pytest.mark.parametrize("track", ["controlled", "pipeline"])
def test_section_excludes_other_predictions_without_changing_pipeline_input(tmp_path, track):
    dataset = Dataset(tmp_path / "manifest.json", tmp_path)
    source = tmp_path / "source.txt"
    source.write_text("Unrelated terms\nStart eligibility\nA clause\n===PAGE===\nMore clause\nEnd eligibility\nOther clause",
                      encoding="utf-8")
    entry = dataset.register(source, "demo", tender_family="demo", document_type="tender", source_type="synthetic_fixture")
    draft = annotations.template(entry)
    draft.tasks = {"eligibility": TaskTruth(scope=Scope(kind="sections", pages=[1, 2], sections=["eligibility"], complete=True),
                    items=[Item(id="one", canonical="contract experience", attributes={"operator": Truth(state="expected", values=["required"])},
                                evidence=[Evidence(page=1, quote="A clause"), Evidence(page=2, quote="More clause")])])}
    annotations.publish(dataset, draft)
    annotations.review(dataset, "demo", "Test reviewer", "eligibility")

    class Adapter:
        def predict(self, context):
            assert ("Other clause" in context.pages[-1].text) == (track == "pipeline")
            return {"eligibility": [
                runner.prediction("contract experience", {"operator": "required"},
                                  [{"page": 1, "quote": "A clause"}, {"page": 2, "quote": "More clause"}]),
                runner.prediction("different obligation", {}, [{"page": 2, "quote": "Other clause"}]),
            ]}

    report = runner.run(dataset, tasks=["eligibility"], track=track, cache_mode="cold", adapter=Adapter(),
                        section_start="1:Start eligibility", section_end="2:End eligibility")
    attempt = report["documents"][0]["attempts"][0]
    assert attempt["status"] == "complete", attempt.get("error")
    score = attempt["scores"]["eligibility"]
    assert score["scope_complete"]
    assert score["identification"]["precision"]["value"] == 1
    assert score["identification"]["recall"]["value"] == 1
    assert score["unscored_predictions"] == 1
