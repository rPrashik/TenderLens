"""Exercise the Phase 3B harness using source-only fixture inference."""

import json

import pytest

from evaluation import annotations, benchmark, reporting, runner, stages
from evaluation.cli import main
from evaluation.dataset import Dataset
from evaluation.llm_baseline import Generation, ModelAdapter, SCHEMA_VERSION
from evaluation.schemas import Annotation, Evidence, Item, Scope, TaskTruth, Truth
from pdf_ingestion import ExtractedPage


CLAUSE = "The bidder must have turnover greater than INR 30 lakh."


def reply(items=None, *, raw=None, reason="stop"):
    return {"model": "qwen2.5:7b", "done_reason": reason,
            "message": {"role": "assistant", "content": raw if raw is not None else json.dumps({"items": items})},
            "prompt_eval_count": 54, "eval_count": 20, "eval_duration": 2000000000, "load_duration": 30000000,
            "prompt_eval_duration": 50000000}


def criterion(quote=CLAUSE):
    return {"key": "Total turnover", "category": "financial", "operator": "greater_than",
            "mandatory_status": "mandatory", "threshold": "INR 30 lakh", "evidence": [{"page": 1, "quote": quote}]}


@pytest.fixture
def corpus(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text(f"Tender enquiry\nEligibility Criteria\n1. {CLAUSE}\n=== PAGE ===\nSECOND PAGE MARKER", encoding="utf-8")
    dataset = Dataset(tmp_path / "manifest.json", tmp_path)
    doc = dataset.register(path, "sample", tender_family="sample", document_type="tender", source_type="synthetic_fixture")
    note = "REVIEWER-ONLY-REFERENCE"
    task = TaskTruth(scope=Scope(kind="pages", pages=[1]), items=[
        Item(id=note, canonical="Total turnover", evidence=[Evidence(page=1, quote=CLAUSE)],
             attributes={"operator": Truth(state="expected", values=["greater_than"]), "numeric_value": Truth(state="expected", values=[3000000])})])
    annotations.publish(dataset, Annotation(document_id=doc.document_id, document_sha256=doc.sha256, version=1,
                                            tasks={"eligibility": task}, notes=note))
    return dataset


def test_llm_only_isolation_and_no_ground_truth_in_prompts(corpus, monkeypatch):
    import eligibility

    def forbidden(*args, **kwargs):
        pytest.fail("LLM-only extraction must not call deterministic eligibility recovery")

    monkeypatch.setattr(eligibility, "extract_eligibility", forbidden)
    monkeypatch.setattr(eligibility, "recover", forbidden)
    observed = []
    original = runner.FixtureClient.chat

    def spy(self, **options):
        observed.extend(row["content"] for row in options["messages"])
        return original(self, **options)

    monkeypatch.setattr(runner.FixtureClient, "chat", spy)
    result = runner.run(corpus, mode="llm", inference="fixture", fixtures={"sample": [reply([criterion()])]},
                        track="controlled", page_numbers=[1], cache_mode="cold", tasks=["eligibility"],
                        include_draft=True, generation=Generation(output=512, seed=7))
    assert all("REVIEWER-ONLY-REFERENCE" not in row and "SECOND PAGE MARKER" not in row for row in observed)
    attempt = result["documents"][0]["attempts"][0]
    assert attempt["status"] == "complete" and attempt["scores"]["eligibility"]["identification"]["tp"] == 1
    assert attempt["diagnostics"]["model_calls"][0]["options"]["seed"] == 7
    assert attempt["diagnostics"]["total_tokens"] == 74
    assert attempt["diagnostics"]["generation_tokens_per_second"] == 10
    assert result["configuration"]["schema_version"] == SCHEMA_VERSION
    assert attempt["diagnostics"]["raw_structured_candidates"]["eligibility"][0]["threshold"] == "INR 30 lakh"


@pytest.mark.parametrize(("responses", "expected_kind", "status"), [
    ([reply([], reason="length"), reply([], reason="length")], "output truncation", "failed"),
    ([reply(raw="invalid"), reply(raw='{"items": [1]}')], "parsing failure", "failed"),
    ([reply(raw="invalid"), reply([])], "parsing failure", "complete"),
])
def test_invalid_output_and_bounded_retries(corpus, responses, expected_kind, status):
    report = runner.run(corpus, mode="llm", inference="fixture", fixtures={"sample": responses}, cache_mode="cold",
                        tasks=["eligibility"], include_draft=True, generation=Generation(retries=1))
    attempt = report["documents"][0]["attempts"][0]
    diagnostics = attempt["diagnostics"]
    assert diagnostics["llm_calls"] == 2
    assert diagnostics["llm_baseline"]["retry_count"] == 1
    assert diagnostics["llm_baseline"]["failures"][0]["category"] == expected_kind
    assert attempt["status"] == status
    assert attempt["scores"]["eligibility"]["identification"]["recall"]["value"] == 0
    assert diagnostics["model_calls"][0]["raw_reply"]


def test_model_timeout_capture(corpus, monkeypatch):
    def timeout(*args, **kwargs):
        raise TimeoutError("fixture request timeout")
    monkeypatch.setattr(runner.FixtureClient, "chat", timeout)
    report = runner.run(corpus, mode="llm", inference="fixture", fixtures={}, cache_mode="cold", tasks=["eligibility"],
                        generation=Generation(retries=0))
    assert report["performance"]["cold"]["counts"] == {"timeout": 1}
    assert report["performance"]["cold"]["latency_all_attempts"]["samples"] == 1
    assert report["performance"]["cold"]["model_timeouts"]["median"] == 1


def test_raw_verified_duplicate_and_partial_annotation(corpus):
    report = runner.run(corpus, mode="llm", inference="fixture", fixtures={"sample": [
        reply([criterion("Incorrect quotation"), criterion("Incorrect quotation")])
    ]}, cache_mode="cold", tasks=["eligibility"], include_draft=True)
    attempt = report["documents"][0]["attempts"][0]
    score = attempt["stages"]["eligibility"]
    assert score["raw"]["identification"]["recall"]["value"] == 1
    assert score["verified"]["identification"]["recall"]["value"] == 0
    assert score["raw"]["identification"]["precision"]["value"] is None
    assert score["counts"]["duplicates"] == 1 and score["unsupported_rate"]["value"] == 1
    assert score["decision_counts"]["correct rejected"] == 1
    assert score["incorrectly_verified"]["value"] is None


def test_three_modes_controlled_source_equivalence_and_database_isolation(corpus):
    database = corpus.root / "data" / "tenderlens.db"
    database.parent.mkdir()
    database.write_bytes(b"production sentinel")
    report, directory = benchmark.benchmark(corpus, corpus.root / "out", inference="fixture",
        fixtures={"llm": {"sample": [reply([criterion()])]}, "hybrid": {"sample": []}},
        track="controlled", page_numbers=[1], tasks=["eligibility"], include_draft=True, repetitions=2)
    assert report["execution_order"] == ["1:rules", "1:llm", "1:hybrid", "2:llm", "2:hybrid", "2:rules"]
    fingerprints = set()
    for run in report["runs"].values():
        attempts = run["documents"][0]["attempts"]
        assert [(row["repeat"], row["cache"]) for row in attempts] == [(1, "cold"), (1, "warm"), (2, "cold"), (2, "warm")]
        assert all(row["diagnostics"]["source_pages"] == [1] for row in attempts)
        fingerprints.update(row["diagnostics"]["source_hash"] for row in attempts)
    assert len(fingerprints) == 1 and database.read_bytes() == b"production sentinel"
    assert report["contribution"]["items"] == 1
    assert report["contribution"]["reviewed_accuracy_differences"] == []
    assert report["contribution"]["cost_by_document_cache"][0]["seconds_per_additional_reviewed_correct"] is None
    reporting.write_benchmark(report, directory)
    assert {path.name for path in directory.iterdir()} >= {"benchmark.json", "documents.csv", "metrics.csv", "errors.csv", "README.md", "checkpoint.json"}


def test_interrupted_benchmark_resume_and_pipeline_track(corpus):
    fixtures = {"llm": {"sample": [reply([])]}, "hybrid": {"sample": []}}
    output = corpus.root / "output"
    calls = []

    def interrupted(dataset, **params):
        calls.append(params["mode"])
        if params["mode"] == "llm":
            raise KeyboardInterrupt()
        return runner.run(dataset, **params)

    settings = dict(inference="fixture", fixtures=fixtures, repetitions=1, track="pipeline", cache_mode="cold",
                    task_names=["eligibility"])
    settings["tasks"] = settings.pop("task_names")
    with pytest.raises(KeyboardInterrupt):
        benchmark.benchmark(corpus, output, run_slot=interrupted, **settings)
    checkpoint_path = next(output.glob("*/checkpoint.json"))
    assert list(json.loads(checkpoint_path.read_bytes())["completed"]) == ["1:rules"]

    def restored(dataset, **params):
        calls.append(params["mode"])
        return runner.run(dataset, **params)

    report, _ = benchmark.benchmark(corpus, output, resume=checkpoint_path, run_slot=restored, **settings)
    assert calls == ["rules", "llm", "llm", "hybrid"]
    assert all(run["track"] == "pipeline" for run in report["runs"].values())
    assert report["runs"]["llm"]["documents"][0]["attempts"][0]["diagnostics"]["source_pages"] == [1, 2]
    with pytest.raises(ValueError, match="same dataset"):
        benchmark.benchmark(corpus, output, resume=checkpoint_path, **(settings | {"repetitions": 2}))


def test_cli_fixture_benchmark(corpus, capsys):
    fixture = corpus.root / "responses.json"
    fixture.write_text(json.dumps({"sample": [reply([])]}), encoding="utf-8")
    assert main(["--root", str(corpus.root), "--manifest", str(corpus.path), "benchmark", "--modes", "rules,llm",
                 "--track", "controlled", "--page", "1", "--task", "eligibility", "--cache", "cold",
                 "--inference", "fixture", "--fixtures", str(fixture), "--output", str(corpus.root / "reports")]) == 0
    assert json.loads(capsys.readouterr().out)["modes"] == ["rules", "llm"]


def test_stages_expose_incorrect_accepted_values():
    task = TaskTruth(scope=Scope(kind="document", complete=True), reviewed=True, items=[
        Item(id="threshold", canonical="turnover", reviewed=True,
             attributes={"numeric_value": Truth(state="expected", values=[30])}, evidence=[Evidence(page=1, quote=CLAUSE)])])
    candidate = runner.prediction("turnover", {"numeric_value": 50}, [{"page": 1, "quote": CLAUSE}], verified=True)
    score = stages.report("eligibility", task, [candidate], [candidate], [ExtractedPage(1, CLAUSE, False)], {}, include_draft=False)
    assert score["decision_counts"]["incorrect accepted"] == 1
    assert score["incorrectly_verified"]["value"] == 1


def test_llm_only_supports_all_extraction_schemas_and_keeps_operative_scope(corpus):
    evidence = [{"p": 1, "q": "Tender enquiry"}]
    fixtures = {"sample": [
        reply([{"k": "document_type", "value": "corrigendum", "e": evidence}]),
        reply([{"k": "tender_id", "value": "X-17", "e": evidence},
               {"k": "tender_id", "value": "X-18", "e": evidence}]),
        reply([criterion()]),
        reply([{"k": "submission_deadline", "operation": "modify", "previous_value": "2026-12-09",
                "revised_value": "2026-12-22", "scope": "historical", "e": evidence}]),
        reply([{"k": "incorporation", "category": "company_registration", "mandatory": "mandatory", "e": evidence}]),
    ]}
    tasks = ["classification", "metadata", "eligibility", "amendments", "documents"]
    run = runner.run(corpus, mode="llm", inference="fixture", fixtures=fixtures, cache_mode="cold", tasks=tasks,
                     include_draft=True, track="controlled", page_numbers=[1])
    attempt = run["documents"][0]["attempts"][0]
    assert attempt["status"] == "complete"
    assert set(attempt["prediction_counts"]) == set(tasks)
    stages_by_task = attempt["stages"]
    assert stages_by_task["metadata"]["counts"]["raw"] == 2
    assert stages_by_task["metadata"]["final_candidates"][0]["attributes"]["value"]["status"] == "conflicting"
    assert stages_by_task["amendments"]["historical_exclusion"]["value"] == 1
    assert stages_by_task["documents"]["counts"]["verified"] == 0


def test_checkpoints_retry_a_temporary_windows_sharing_violation(tmp_path, monkeypatch):
    import pathlib
    replace = pathlib.Path.replace
    calls = []

    def transient(self, target):
        calls.append(target)
        if len(calls) == 1:
            raise PermissionError("file is temporarily open")
        return replace(self, target)

    monkeypatch.setattr(pathlib.Path, "replace", transient)
    path = tmp_path / "resume" / "checkpoint.json"
    benchmark.checkpoint(path, {"complete": True})
    assert calls == [path, path]
    assert json.loads(path.read_bytes()) == {"complete": True}
