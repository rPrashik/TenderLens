"""Hand-checked scoring examples and offline evaluation integration tests."""

import json

import pytest
from pydantic import ValidationError

from evaluation import annotations, matching, metrics, reporting, runner
from evaluation.cli import main
from evaluation.dataset import Dataset
from evaluation.schemas import Annotation, Evidence, Item, Manifest, Scope, TaskTruth, Truth


def expected(*values):
    return Truth(state="expected", values=list(values))


def item(name, *, identifier=None, attrs=None, page=1, quote="Submission clause"):
    return Item(id=identifier or name, canonical=name, attributes=attrs or {},
                evidence=[Evidence(page=page, quote=quote)], reviewed=True)


def pred(name, attrs=None, page=1, quote="Submission clause"):
    return runner.prediction(name, attrs or {}, [{"page": page, "quote": quote}], verified=True)


def register(dataset, path, key, family="sample", split="development"):
    return dataset.register(path, key, document_type="tender", source_type="synthetic_fixture",
                            tender_family=family, dataset_split=split)


@pytest.fixture
def corpus(tmp_path):
    dataset = Dataset(tmp_path / "manifest.json", tmp_path)
    path = tmp_path / "source.txt"
    path.write_text("Tender enquiry\nSubmission clause\n=== PAGE ===\nAnother clause", encoding="utf-8")
    entry = register(dataset, path, "sample")
    return dataset, entry


def test_manifest_rejects_renamed_bytes_cross_split_family_and_unknown_schema(corpus):
    dataset, entry = corpus
    renamed = dataset.root / "renamed.txt"
    renamed.write_bytes(dataset.resolve(entry.path).read_bytes())
    with pytest.raises(ValidationError, match="Duplicate"):
        register(dataset, renamed, "renamed", "different", "held_out_test")
    renamed.write_text("Changed source", encoding="utf-8")
    with pytest.raises(ValidationError, match="crosses splits"):
        register(dataset, renamed, "renamed", " SAMPLE ", "held_out_test")
    with pytest.raises(ValidationError):
        Manifest(schema_version=99)
    assert dataset.document("sample").page_count == 2


def test_annotation_validation_and_individual_review_keep_history(corpus):
    dataset, entry = corpus
    with pytest.raises(ValidationError):
        Truth(state="conflicting", values=["only one"])
    with pytest.raises(ValidationError):
        Truth(state="absent", values=["invented"])
    with pytest.raises(ValidationError):
        Scope(kind="pages", pages=[0])
    annotated = Annotation(document_id=entry.document_id, document_sha256=entry.sha256, version=1,
                           tasks={"eligibility": TaskTruth(scope=Scope(kind="pages", pages=[1], complete=True),
                                  items=[item("turnover", quote="False citation").model_copy(update={"reviewed": False})])})
    with pytest.raises(ValueError, match="quotation"):
        annotations.publish(dataset, annotated)
    annotated.tasks["eligibility"].items[0].evidence[0].quote = "Submission clause"
    annotations.publish(dataset, annotated)
    annotations.review(dataset, "sample", "Reviewer", "eligibility", ["turnover"])
    saved = annotations.load(dataset, dataset.document("sample"))
    assert saved.status == "partially_reviewed"
    assert saved.tasks["eligibility"].items[0].reviewed and not saved.tasks["eligibility"].reviewed
    assert dataset.annotation_path("sample", 1).exists()
    annotations.review(dataset, "sample", "Reviewer", "eligibility")
    assert dataset.document("sample").annotation_status == "reviewed"


@pytest.mark.parametrize(("left", "right", "field", "identity", "result"), [
    (" ABC  Corp ", "abc corp", "value", "issuing_organization", True),
    ("INR 30 lakh", "INR 30,00,000", "numeric_value", "", True),
    ("₹ 0.0000001 lakh", "0.01", "numeric_value", "", True),
    ("9007199254740993", "9007199254740992", "numeric_value", "", False),
    ("greater_than", "at_least", "operator", "", False),
    ("average", "each year", "aggregation_method", "", False),
    ("3 years", "5 years", "measurement_period", "", False),
    ("year", "years", "unit", "", True),
    ("2026-12-09T15:30:00", "9 December 2026 at 15:30", "value", "submission_deadline", True),
    ("2026-12-09T15:30:00", "2026-12-09", "value", "submission_deadline", False),
    ("2026-12-09T15:30:00", "2026-12-09T15:30:00+05:30", "value", "submission_deadline", False),
])
def test_domain_comparison(left, right, field, identity, result):
    assert matching.equivalent(left, right, field, identity) is result


def test_exact_normalized_conflict_multiple_answers_and_absence():
    assert matching.equivalent("A", "a") and not matching.equivalent("A", "a", exact=True)
    assert matching.canonical("bid validity", "metadata") != matching.canonical("bid submission deadline", "metadata")
    truth = Truth(state="conflicting", values=["2026-12-09T15:30:00", "2026-12-09T16:30:00"])
    assert not matching.check(truth, truth.values[0], "value", "submission_deadline")
    assert matching.check(truth, {"status": "conflicting", "values": truth.values[::-1]}, "value", "submission_deadline")
    assert matching.check(expected("A", "B"), "b", "value", "title")
    assert matching.check(Truth(state="absent"), None, "value", "title")
    assert matching.check(Truth(state="unannotated"), None, "value", "title") is None


def test_reviewed_complete_one_to_one_metrics_and_separate_errors():
    truth = TaskTruth(scope=Scope(kind="document", complete=True), reviewed=True,
                      items=[item("turnover", attrs={"operator": expected("greater_than")}), item("certification")])
    candidate = pred("turnover", {"operator": "at_least"}, quote="fabricated")
    score = metrics.evaluate("eligibility", truth, [candidate, candidate, pred("unmatched")], {1: "Submission clause"})
    assert [score["identification"][key] for key in ("tp", "fp", "fn")] == [1, 2, 1]
    assert [score["identification"][key]["value"] for key in ("precision", "recall", "f1")] == pytest.approx([1/3, 1/2, 2/5])
    assert {row["kind"] for row in score["errors"]} == {
        "duplicate prediction", "missing requirement", "unsupported evidence", "incorrect comparison operator"
    }
    assert score["evidence"]["unsupported_verification_rate"]["value"] == pytest.approx(2/3)
    assert score["duplicates"]["numerator"] == 1
    two = [item("turnover", identifier="a"), item("turnover", identifier="b")]
    assert len(matching.match(two, [candidate], "eligibility")) == 1


def test_partial_scope_filters_page_and_unannotated_records():
    truth = TaskTruth(scope=Scope(kind="pages", pages=[9]),
                      items=[item("turnover", page=9), item("unresolved", page=9).model_copy(update={"state": "unresolved"})])
    score = metrics.evaluate("eligibility", truth, [pred("turnover", page=9), pred("valid elsewhere", page=6),
                                                  pred("new on page", page=9)], {9: "Submission clause"})
    assert score["identification"]["recall"]["value"] == 1
    assert score["identification"]["precision"]["value"] is None
    assert score["unscored_predictions"] == 2
    assert score["unresolved_annotations"] == 1
    no_truth = metrics.evaluate("eligibility", TaskTruth(), [pred("extra")], {})
    assert no_truth["identification"]["recall"]["value"] is None


def test_aggregation_confusion_and_assessment_metrics():
    summary = metrics.aggregate([metrics.ratio(1, 2, "a"), metrics.ratio(9, 10, "b"), metrics.ratio(0, 0, "c")], "all")
    assert summary["micro"]["value"] == pytest.approx(10/12)
    assert summary["macro"]["value"] == pytest.approx(.7)
    classes = metrics.classification([("tender", "tender"), ("unrelated", "tender"), ("unknown", None)])
    assert classes["accuracy"]["value"] == pytest.approx(1/3)
    assert classes["confusion_matrix"]["unknown"]["missing"] == 1
    assert classes["per_class"]["corrigendum"]["recall"]["value"] is None
    truth = TaskTruth(items=[item(name, attrs={"outcome": expected(value)}) for name, value in
                            [("a", "not_met"), ("b", "met"), ("c", "requires_review")]])
    score = metrics.evaluate("assessment", truth, [pred(name, {"outcome": value}) for name, value in
                             [("a", "met"), ("b", "not_met"), ("c", "insufficient_information")]], {})
    assert score["assessment"]["false_qualification"]["value"] == .5
    assert score["assessment"]["false_rejection"]["value"] == .5
    assert score["assessment"]["correct_abstention"]["value"] == 1


def test_cli_reports_reproducibility_and_database_isolation(corpus, capsys):
    dataset, entry = corpus
    db = dataset.root / "data" / "tenderlens.db"
    db.parent.mkdir()
    db.write_bytes(b"untouched")
    args = ["--root", str(dataset.root), "--manifest", str(dataset.path)]
    draft = dataset.root / "draft.json"
    assert main(args + ["template", entry.document_id, str(draft)]) == 0
    assert main(args + ["publish", str(draft)]) == 0
    assert main(args + ["validate"]) == 0
    capsys.readouterr()
    assert main(args + ["run", "--cache", "cold", "--task", "classification", "--output", str(dataset.root)]) == 0
    folder = json.loads(capsys.readouterr().out)["report"]
    first = json.loads((dataset.root / folder / "report.json").read_text(encoding="utf-8"))
    assert {p.name for p in (dataset.root / folder).iterdir()} == {"report.json", "comparisons.csv", "README.md"}
    repeat = runner.run(dataset, tasks=["classification"], cache_mode="cold")
    assert first["metrics"] == repeat["metrics"]
    assert reporting.compare(first, repeat)["left"]["run_id"] != repeat["run_id"]
    with pytest.raises(ValueError, match="same|share"):
        reporting.compare(first, repeat | {"dataset_hash": "other"})
    assert db.read_bytes() == b"untouched"
    assert not (dataset.root / "uploads").exists()


def test_cold_warm_attempts_record_failed_runs_and_timeouts(corpus):
    class BreakOnce:
        remaining = 2

        def predict(self, context):
            self.remaining -= 1
            if self.remaining == 1:
                raise TimeoutError("Synthetic timeout")
            if self.remaining == 0:
                raise RuntimeError("Synthetic failure")
            return {"classification": [pred("document_type", {"document_type": "tender"})]}

    result = runner.run(corpus[0], adapter=BreakOnce(), repetitions=2)
    assert result["performance"]["cold"]["counts"] == {"failed": 1, "timeout": 1}
    assert result["performance"]["warm"]["counts"] == {"complete": 2}
    assert result["performance"]["cold"]["latency_all_attempts"]["samples"] == 2
    assert result["performance"]["cold"]["latency_all_attempts"]["p95"] is None
    assert metrics.timings(range(1, 21))["p95"] == 19


def test_fixture_model_runs_without_a_server(corpus):
    class Adapter:
        def predict(self, context):
            response = context.client.chat(model="mock")
            return {"classification": [pred("document_type", {"document_type": response.message.content})]}

    fixture = {"sample": [{"model": "mock", "message": {"role": "assistant", "content": "tender"},
                           "prompt_eval_count": 3, "eval_count": 2}]}
    report = runner.run(corpus[0], mode="hybrid", inference="fixture", fixtures=fixture, adapter=Adapter(), cache_mode="cold")
    assert report["inference"] == "fixture"
    assert report["performance"]["cold"]["llm_calls"]["median"] == 1
    assert report["performance"]["cold"]["input_tokens"]["median"] == 3
    with pytest.raises(ValueError, match="separate"):
        reporting.compare(report, report | {"inference": "live"})


def test_cdac_date_roles_and_portal_history_are_separate():
    result = runner.run(Dataset(), document_id="cdac-structure", tasks=["amendments"],
                        cache_mode="cold", include_draft=True)
    score = result["documents"][0]["attempts"][0]["scores"]["amendments"]
    rows = {row["item"]: row for row in score["comparisons"] if row["item"]}
    assert rows["bid-end"]["attributes"]["revised_value"]["actual"] == "2026-12-22T15:30:00"
    assert rows["bid-open"]["attributes"]["revised_value"]["actual"] == "2026-12-23T16:00:00"
    assert all(row["prediction"]["attributes"]["scope"] == "operative" for row in rows.values())
    assert any(row["prediction"]["attributes"]["scope"] == "historical" and not row["prediction"]["verified"]
               for row in score["comparisons"] if row["item"] is None)
    assert score["unresolved_annotations"] == 1


def test_synthetic_scenario_uses_readiness_and_assessment_services():
    result = runner.run(Dataset(), document_id="synthetic-evidence", include_draft=True, cache_mode="cold")
    document = result["documents"][0]
    attempt = document["attempts"][0]
    assert attempt["status"] == "complete" and document["scenario_hash"]
    for task, attr in [("assessment", "outcome"), ("readiness", "status"), ("documents", "mandatory")]:
        assert attempt["scores"][task]["attributes"][attr]["accuracy"]["value"] == 1
