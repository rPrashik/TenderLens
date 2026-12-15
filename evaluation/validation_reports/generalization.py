"""Replay the four matcher/prediction conditions without additional inference."""

import argparse
import csv
import json
from pathlib import Path

from evidence_validator import find_quote
from evaluation import annotations, metrics, runner, stages
from evaluation.dataset import Dataset, digest
from evaluation.matching import check, semantic_score_v21
from evaluation.section_scope import bounded_pages
from .iim import read, related_pick


MODES = ("rules", "llm", "hybrid")
CONDITIONS = (("A", "original", "strict-v1"), ("B", "original", "semantic-v2.1"),
              ("C", "corrected", "strict-v1"), ("D", "corrected", "semantic-v2.1"))


def load_runs(path):
    if path.is_file():
        data = json.loads(path.read_bytes())
        return data["runs"] if "runs" in data else {data["mode"]: data}
    if (path / "benchmark.json").exists():
        return read(path)["runs"]
    return load_runs(path / "report.json")


def replay(dataset, document, track, before, after):
    entry = dataset.document(document)
    _, _, pages = dataset.verified_source(entry)
    reference = annotations.load(dataset, entry)
    annotation_hash = digest(reference.model_dump_json().encode())
    if document == "cutn-original":
        pages = tuple(page for page in pages if page.number == 9)
    elif track == "controlled":
        pages = bounded_pages(pages, "3:A. ELIGIBILITY CRITERIA:", "4:C. SELECTION PROCESS:-")
    sources = {page.number: page.text for page in pages}
    scores = []
    original_matrix = []
    for mode in MODES:
        for condition, predictions, matcher in CONDITIONS:
            run = (before if predictions == "original" else after).get(mode)
            if run is None:
                scores.append({"document": document, "track": track, "mode": mode, "condition": condition,
                               "status": "Corrected development predictions unavailable. No extra live development inference."})
                continue
            saved = run["documents"][0]
            if saved["annotation_hash"] != annotation_hash or saved["sha256"] != entry.sha256:
                raise ValueError("Replay requires the same source and annotation revision.")
            attempt = saved["attempts"][0]
            if "eligibility" not in attempt.get("stages", {}):
                scores.append({"document": document, "track": track, "mode": mode, "condition": condition,
                               "status": attempt.get("error") or attempt["status"]})
                continue
            published = attempt["stages"]["eligibility"]
            candidates = [row for row in published["final_candidates"] if
                          row["attributes"].get("requirement_type", "eligibility_criterion") == "eligibility_criterion"]
            truth = runner.scoped_truth(reference.tasks["eligibility"], [9] if document == "cutn-original" else ())
            args = {"include_draft": run["configuration"]["include_draft"], "matcher": matcher}
            score = metrics.evaluate("eligibility", truth, candidates, sources, **args)
            verified = metrics.evaluate("eligibility", truth, [candidate for candidate in candidates if candidate["verified"]],
                                        sources, **args)
            if condition == "A" and score["identification"] != published["final"]["identification"]:
                raise ValueError(f"Frozen matcher replay disagrees with original {document} {track} {mode}.")
            scores.append({"document": document, "track": track, "mode": mode, "condition": condition, "status": attempt["status"],
                           "identification": score["identification"], "verified": verified["identification"]["tp"],
                           "fully_correct": sum(stages.correct(row) for row in score["comparisons"] if row["item"] is not None),
                           "attributes": score["attributes"], "evidence": score["evidence"],
                           "unscored": score["unscored_predictions"], "unsupported": published["counts"]["unsupported"],
                           "manual_review": published["counts"]["manual_review"], "normalized": published["counts"]["normalized"],
                           "score": score, "performance": run["performance"]})
            if document == "iim-lucknow-amc" and condition == "A":
                original_matrix.extend(diagnose(truth, candidates, attempt, published, sources, track, mode))
    return scores, original_matrix


def diagnose(truth, predictions, attempt, published, sources, track, mode):
    diagnostics = attempt["diagnostics"]
    selected = diagnostics.get("eligibility", {}).get("selected_page_numbers",
                diagnostics.get("selected_pages", diagnostics.get("source_pages", [])))
    for item in truth.items:
        overlapping = [row for row in predictions if related_pick(item, [row])]
        supported = [row for row in overlapping if semantic_score_v21(item, row, "eligibility", sources) is not None]
        candidate = (supported or overlapping or [None])[0]
        fields = candidate["attributes"] if candidate else {}
        tests = {key: check(answer, fields.get(key), key, item.canonical)
                 for key, answer in item.attributes.items() if key in {"operator", "numeric_value"}}
        mismatched_fields = [key for key, answer in item.attributes.items()
                             if check(answer, fields.get(key), key, item.canonical) is False] if candidate else []
        grounded = None if not candidate else stages.grounded(candidate, {key: [value] for key, value in sources.items()})
        inference = published["final"]
        found = stages.index(inference)[item.id]["prediction"]
        if candidate is None:
            cause = "omitted or no attributable candidate"
        elif not supported:
            cause = "wrong, combined or ambiguous concept despite evidence overlap"
        elif False in tests.values():
            cause = "identity recovered by semantic matcher, with threshold or operator error"
        else:
            cause = "strict identity miss; separately inspect remaining fields and verification"
        yield {"track": track, "mode": mode, "id": item.id, "requirement": item.canonical,
               "source_pages_selected": {ref.page for ref in item.evidence} <= set(selected),
               "source_packet_limit": "Selection confirms page availability only. Original model packets were not saved in full.",
               "overlapping_candidate_generated": bool(candidate), "correct_subject_under_ontology": bool(supported),
               "threshold_correct": tests.get("numeric_value"), "operator_correct": tests.get("operator"),
               "grounded": grounded, "normalized_identity": candidate["canonical"] if candidate else None,
               "normalized_numeric_value": fields.get("numeric_value"), "normalized_operator": fields.get("operator"),
               "normalized_identity_threshold_and_operator_correct": None if not candidate else bool(
                   supported and False not in tests.values()),
               "remaining_attribute_mismatches": mismatched_fields,
               "strict_match": bool(found), "verification_rejected": None if not candidate else not candidate["verified"],
               "verification_reason": fields.get("review_reason"), "genuine_error": not supported or False in tests.values(),
               "cause": cause, "citation": candidate["citations"] if candidate else [],
               "source": [ref.model_dump() for ref in item.evidence]}


def write(output, inputs):
    dataset = Dataset()
    scores, matrix = [], []
    for document, track, original, corrected in inputs:
        cells, rows = replay(dataset, document, track, load_runs(original), load_runs(corrected))
        scores.extend(cells)
        matrix.extend(rows)
    output.mkdir(parents=True, exist_ok=True)
    data = {"taxonomy": "procurement-v1", "original_matcher": "strict-v1", "corrected_matcher": "semantic-v2.1",
            "comparisons": scores, "failure_matrix": matrix}
    (output / "comparison.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for filename, rows in (("failure-matrix.csv", matrix), ("conditions.csv", scores)):
        keys = list(dict.fromkeys(key for row in rows for key in row if key != "score"))
        with (output / filename).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=keys)
            writer.writeheader()
            for row in rows:
                writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value
                                 for key, value in row.items() if key in keys})
    (output / "README.md").write_text(markdown(data), encoding="utf-8")


def markdown(data):
    lines = ["# Phase 3C.5 generalization and matcher audit", "",
             "IIM Lucknow v4 is a tuning-exposed validation example. CUTN is an exploratory development example. "
             "The original reports and reviewed ground truth were retained. No held-out document was read or scored.",
             "", "A replays original predictions with the frozen matcher. B changes only the matcher. "
             "C uses corrected predictions with the frozen matcher. D uses corrected predictions with semantic-v2.1. "
             "Live runs used semantic-v2. The later offline replay adds duplicate and certificate identity checks without rerunning inference.",
             "", "| Source/track | Mode | Condition | TP / FP / FN | Precision | Recall | F1 | Verified | Fully correct |",
             "|---|---|---|---|---|---|---|---:|---:|"]
    def shown(value):
        return "N/A" if value is None else f"{value:.1%}"
    for row in data["comparisons"]:
        ids = row.get("identification")
        label = f"{row['document']} {row['track']}"
        if ids:
            scores = " | ".join(shown(ids[key]["value"]) for key in ("precision", "recall", "f1"))
            lines.append(f"| {label} | {row['mode']} | {row['condition']} | {ids['tp']} / {ids['fp']} / {ids['fn']} | "
                         f"{scores} | {row['verified']} | {row['fully_correct']} |")
        else:
            lines.append(f"| {label} | {row['mode']} | {row['condition']} | {row['status']} | N/A | N/A | N/A | | |")
    lines += ["", "## Original IIM controlled failure matrix", "",
              "| Requirement | Rules | LLM | Hybrid |", "|---|---|---|---|"]
    original = [row for row in data["failure_matrix"] if row["track"] == "controlled"]
    for identifier in dict.fromkeys(row["id"] for row in original):
        rows = {row["mode"]: row for row in original if row["id"] == identifier}
        lines.append("| " + " | ".join([rows[MODES[0]]["requirement"],
                      *(rows[mode]["cause"] for mode in MODES)]) + " |")
    lines += ["", "## Runtime and evidence in the IIM validation tracks", "",
              "| Track | Predictions | Mode | Cache | Median seconds | Median tokens | Median calls | Status counts |",
              "|---|---|---|---|---:|---:|---:|---|"]
    for row in data["comparisons"]:
        if row["document"] != "iim-lucknow-amc" or row["condition"] not in {"A", "D"}:
            continue
        for cache, performance in row.get("performance", {}).items():
            latency = performance["latency_all_attempts"]["median"]
            lines.append(f"| {row['track']} | {'original' if row['condition'] == 'A' else 'corrected'} | {row['mode']} | "
                         f"{cache} | {latency:.3f} | {performance['total_tokens']['median']} | {performance['llm_calls']['median']} | "
                         f"{performance['counts']} |")
    lines += ["", "| Track | Mode | Corrected scored quote grounding | Manual review candidates | Unsupported | Outside scope |",
              "|---|---|---|---|---:|---:|"]
    for row in data["comparisons"]:
        if row["document"] == "iim-lucknow-amc" and row["condition"] == "D" and "evidence" in row:
            grounding = row["evidence"]["quote_grounding_rate"]
            lines.append(f"| {row['track']} | {row['mode']} | {grounding['numerator']}/{grounding['denominator']} "
                         f"| {row['manual_review']}/{row['normalized']} | {row['unsupported']} | {row['unscored']} |")
    lines += ["", "The CSV preserves source availability, source wording, candidate identity, threshold, operator, "
              "grounding, normalization, matching and verification for every original requirement and mode. "
              "An overlapping quotation never supplies missing semantics. A false-positive count for CUTN remains undefined "
              "under its incomplete draft scope.",
              "", "## Remaining limitations", "",
              "The deterministic ontology is deliberately finite. Conditional attributes and relation structure can still differ "
              "from reviewed annotations. Source-backed identity and fully correct structured output are reported separately. "
              "The LLM-only baseline received no rule-generated candidates. The held-out set remains unmeasured.", "",
              "[Failure matrix](failure-matrix.csv) · [Conditions CSV](conditions.csv) · [Structured results](comparison.json)", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair", action="append", nargs=4, metavar=("DOCUMENT", "TRACK", "ORIGINAL", "CORRECTED"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    write(args.output, [(document, track, Path(original), Path(corrected))
                        for document, track, original, corrected in args.pair])


if __name__ == "__main__":
    main()
