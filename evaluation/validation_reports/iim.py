"""Consolidate the approved IIM validation scope from completed benchmark artifacts."""

import argparse
import csv
import json
from pathlib import Path

from evaluation import annotations, stages
from evaluation.dataset import Dataset, digest
from evidence_validator import find_quote


MODES = ("rules", "llm", "hybrid")


def read(path):
    return json.loads((path / "benchmark.json" if path.is_dir() else path).read_bytes())


def related_pick(item, candidates):
    """Surface source overlap for investigation without altering rubric matches."""
    return next((candidate for candidate in candidates if any(
        ref["page"] == evidence.page and ref["quote"] and
        (find_quote(ref["quote"], evidence.quote) or find_quote(evidence.quote, ref["quote"]))
        for ref in candidate["citations"] for evidence in item.evidence
    )), None)


def result_row(item, report, mode):
    result = report["runs"][mode]["documents"][0]["attempts"][0]
    score = result.get("stages", {}).get("eligibility")
    if not score:
        return {"failure_stage": "execution", "detail": result.get("error") or result["status"]}
    match = stages.index(score["final"]).get(item.id)
    if match and match["prediction"]:
        candidate = match["prediction"]
        incorrect = {key: value for key, value in match["attributes"].items() if not value["correct"]}
        accepted = stages.index(score["verified"]).get(item.id, {}).get("prediction") is not None
        detail = "All scored attributes agree" if not incorrect else "Incorrect or missing " + ", ".join(incorrect)
        if not accepted:
            detail += ". Evidence verification withheld this match"
        return {"identified": True, "verified_match": accepted, "fully_correct": not incorrect,
                "failure_stage": "attributes" if incorrect else "evidence review" if not accepted else None,
                "detail": detail, "candidate": candidate, "incorrect_attributes": incorrect}
    evidence_overlap = related_pick(item, score["final_candidates"])
    if evidence_overlap:
        where = "identity matching" if evidence_overlap.get("section") else "section attribution"
        detail = f"Overlapping source cited by {evidence_overlap['canonical']}. No scored identity match"
    else:
        where = "extraction or citation"
        detail = "No prediction with matching identity or a linked overlapping source"
    return {"identified": False, "verified_match": False, "fully_correct": False,
            "failure_stage": where, "detail": detail, "candidate": evidence_overlap}


def observations(report, matrix, mode):
    run = report["runs"][mode]
    attempt = run["documents"][0]["attempts"][0]
    stage = attempt.get("stages", {}).get("eligibility", {})
    diagnostics = attempt["diagnostics"]
    selected = diagnostics.get("eligibility", {}).get("selected_page_numbers",
                                                   diagnostics.get("selected_pages", []))
    claims = stage.get("final_candidates", [])
    appendix = [claim for claim in claims if any(ref["page"] == 10 and (
        "contract of total annual value" in ref["quote"].casefold()
        or "large govt/industrial/educational office" in ref["quote"].casefold())
        for ref in claim["citations"])]
    a4_keys = {"iim-a4-amc", "iim-a4-gov"}
    a4 = [row[mode] for row in matrix if row["id"] in a4_keys]
    cross_page = any(outcome.get("identified") and {3, 4} <= {
        ref["page"] for ref in outcome["candidate"]["citations"]} for outcome in a4)
    nested = next(row[mode] for row in matrix if row["id"] == "iim-a4-gov")
    relationships = {"measurement_period", "applicability_conditions"}
    nested_correct = bool(nested.get("identified")) and not relationships.intersection(nested.get("incorrect_attributes", {}))
    registration = {row["id"]: row[mode].get("identified", False) for row in matrix if row["id"].startswith("iim-a3-")}
    registration_predictions = [claim["canonical"] for claim in claims if
                                {"pan", "gst"} & set(claim["canonical"].lower().replace("-", " ").split())]
    return {"selected_pages": selected, "selected_pages_3_4": {3, 4} <= set(selected),
            "a4_match_with_citations_on_both_pages": cross_page, "a4_subset_attributes_correct": nested_correct,
            "registration_matches": registration,
            "registration_predictions": registration_predictions,
            "annexure_ii_item_11_predictions": appendix,
            "annexure_ii_item_11_flagged_for_review": any(claim["attributes"].get("verification_status") == "manual_review"
                                                        for claim in appendix),
            "declaration_in_eligibility": [claim["canonical"] for claim in claims if
                                           any(word in claim["canonical"].casefold() for word in ("declaration", "undertaking"))],
            "other_raw_nonqualification_candidates": stage.get("counts", {}).get("form_or_nonqualification"),
            "unsupported_candidates": stage.get("counts", {}).get("unsupported")}


def consolidate(controlled_path, pipeline_path, output):
    dataset = Dataset()
    entry = dataset.document("iim-lucknow-amc")
    annotation = annotations.load(dataset, entry)
    approved = annotation.tasks["eligibility"]
    annotation_hash = digest(annotation.model_dump_json().encode())
    if not (approved.reviewed and approved.scope.complete and len(approved.items) == 7):
        raise ValueError("The seven-item reviewed eligibility revision is required.")
    output.mkdir(parents=True, exist_ok=True)
    result = {"reviewer": annotation.reviewer, "reviewed_at": annotation.reviewed_at,
              "annotation_version": annotation.version, "annotation_hash": annotation_hash,
              "split": entry.dataset_split, "approved_scope": approved.scope.model_dump(), "tracks": {}}
    frozen = None
    for track, path in (("controlled", controlled_path), ("pipeline", pipeline_path)):
        report = read(path)
        settings = report["configuration"]["settings"]
        if settings["track"] != track or settings["include_draft"] or not settings.get("section_start") or not settings.get("section_end"):
            raise ValueError("Use a reviewed benchmark for each track with explicit source boundaries.")
        dataset_hash = next(iter(report["runs"].values()))["dataset_hash"]
        material = (dataset_hash, settings["section_start"], settings["section_end"], report.get("source_fingerprint"))
        if frozen is not None and frozen != material:
            raise ValueError("The tracks use different datasets, section boundaries or extraction source versions.")
        frozen = material
        for mode in MODES:
            recorded = report["runs"][mode]["documents"]
            if len(recorded) != 1 or recorded[0]["document_id"] != entry.document_id or recorded[0]["annotation_hash"] != annotation_hash:
                raise ValueError("Report source or annotation differs from the approved validation record.")
        matrix = []
        for item in approved.items:
            matrix.append({"id": item.id, "requirement": item.canonical,
                           "truth": item.model_dump(), **{mode: result_row(item, report, mode) for mode in MODES}})
        result["tracks"][track] = {"benchmark_id": report["benchmark_id"], "benchmark_path": str(path),
                                   "dataset_hash": dataset_hash,
                                   "configuration": report["configuration"], "model": report["model"],
                                   "source_fingerprint": report.get("source_fingerprint"),
                                   "matrix": matrix, "contribution": report["contribution"],
                                   "observations": {mode: observations(report, matrix, mode) for mode in MODES},
                                   "attempts": {mode: report["runs"][mode]["documents"][0]["attempts"] for mode in MODES},
                                   "performance": {mode: report["runs"][mode]["performance"] for mode in MODES}}
    with (output / "requirements.csv").open("w", encoding="utf-8", newline="") as handle:
        out = csv.writer(handle)
        out.writerow(["track", "requirement_id", "requirement", "source", "ground_truth", *MODES])
        for track, value in result["tracks"].items():
            for row in value["matrix"]:
                out.writerow([track, row["id"], row["requirement"], json.dumps(row["truth"]["evidence"], ensure_ascii=False),
                              json.dumps(row["truth"]["attributes"], ensure_ascii=False),
                              *(json.dumps(row[mode], ensure_ascii=False) for mode in MODES)])
    with (output / "attempts.csv").open("w", encoding="utf-8", newline="") as handle:
        out = csv.writer(handle)
        out.writerow(["track", "mode", "cache", "repeat", "status", "TP", "FP", "FN", "precision", "recall", "F1",
                      "verified_matches", "grounded_quote_rate", "citation_page_rate", "inference_calls", "tokens", "seconds"])
        for track, value in result["tracks"].items():
            for mode, attempts in value["attempts"].items():
                for attempt in attempts:
                    stage = attempt.get("stages", {}).get("eligibility", {})
                    score = attempt["scores"].get("eligibility", {})
                    identification = score.get("identification", {})
                    diagnostics = attempt["diagnostics"]
                    out.writerow([track, mode, attempt["cache"], attempt["repeat"], attempt["status"],
                                  *(identification.get(key) for key in ("tp", "fp", "fn")),
                                  *(identification.get(key, {}).get("value") for key in ("precision", "recall", "f1")),
                                  stage.get("verified", {}).get("identification", {}).get("tp"),
                                  score.get("evidence", {}).get("quote_grounding_rate", {}).get("value"),
                                  score.get("evidence", {}).get("correct_page_rate", {}).get("value"), diagnostics["llm_calls"],
                                  diagnostics.get("total_tokens", 0 if not diagnostics["llm_calls"] else None), attempt["runtime_seconds"]])
    result["accuracy_chart"] = chart(result, output)
    (output / "validation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "README.md").write_text(markdown(result), encoding="utf-8")


def chart(result, output):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.ticker import PercentFormatter
    except ImportError:
        return None
    figure, axes = plt.subplots(1, 2, figsize=(9, 3.8), sharey=True, layout="constrained")
    for axis, (track, data) in zip(axes, result["tracks"].items()):
        for index, (mode, color) in enumerate(zip(MODES, ("#0072B2", "#D55E00", "#009E73"))):
            score = data["attempts"][mode][0]["scores"].get("eligibility", {}).get("identification", {})
            for position, metric in enumerate(("precision", "recall", "f1")):
                value = score.get(metric, {}).get("value")
                if value is not None:
                    axis.scatter(position + (index - 1) * .15, value, color=color, s=32, label=mode if position == 1 else None)
        axis.set(xticks=range(3), xticklabels=["Precision", "Recall", "F1"], ylim=(-.065, 1.07), title=track.title())
        axis.yaxis.set_major_formatter(PercentFormatter(1))
        axis.grid(axis="y", alpha=.22)
    axes[0].legend(loc="upper left", frameon=False)
    figure.suptitle("IIM Lucknow validation · Section A · 7 reviewed requirements")
    filename = "identification.svg"
    figure.savefig(output / filename)
    plt.close(figure)
    return filename


def markdown(result):
    def display(metric):
        if not metric or metric["value"] is None:
            return "N/A"
        return f"{metric['value']:.1%} ({metric['numerator']}/{metric['denominator']})"

    lines = ["# IIM Lucknow Section A validation", "",
             f"Prashik approved seven Section A eligibility requirements in v{result['annotation_version']}. "
             f"Review recorded at {result['reviewed_at']} (UTC). This is a validation document.", "",
             "Section A starts on PDF p. 3 and continues onto p. 4. The controlled track supplied only that section. "
             "The pipeline track supplied all 11 pages. Both scored candidates attributable by their grounded quotations to the approved section. "
             "Out-of-section and unattributable predictions remain visible. One attempt per track and mode is used for quality, "
             "with the first cold attempt preferred. The remaining repetitions measure variability and runtime.", "",
             "Annexure II.11 remains unresolved. Annexure-only wording and the 31 March 2021 cutoff are outside this approved scope. "
             "The seven criteria are the recall denominator. Document-wide and held-out performance cannot be inferred.", ""]
    for track, data in result["tracks"].items():
        lines += [f"## {track.title()} track", "",
                  f"Benchmark {data['benchmark_id']}. See [measurement CSV](attempts.csv) and [structured results](validation.json).", "",
                  "| Mode | TP | FP | FN | Precision | Recall | F1 | Fully correct | Verified matches | Quote grounding | Page citation |",
                  "|---|---:|---:|---:|---|---|---|---:|---:|---|---|"]
        for mode in MODES:
            attempt = data["attempts"][mode][0]
            score = attempt["scores"].get("eligibility", {})
            ids = score.get("identification", {})
            evidence = score.get("evidence", {})
            stats = [ids.get(key, "N/A") for key in ("tp", "fp", "fn")]
            stats += [display(ids.get(key)) for key in ("precision", "recall", "f1")]
            stats += [sum(bool(row[mode].get(key)) for row in data["matrix"]) for key in ("fully_correct", "verified_match")]
            stats += [display(evidence.get(key)) for key in ("quote_grounding_rate", "correct_page_rate")]
            lines.append("| " + " | ".join(map(str, [mode, *stats])) + " |")
        lines += ["", "| Mode | Operator accuracy | Threshold accuracy | Mandatory status accuracy | Manual review candidates | Unsupported | Duplicates |",
                  "|---|---|---|---|---|---:|---:|"]
        for mode in MODES:
            attempt = data["attempts"][mode][0]
            stage = attempt.get("stages", {}).get("eligibility", {})
            fields = stage.get("final", {}).get("attributes", {})
            counts = stage.get("counts", {})
            accuracies = [display(fields.get(field, {}).get("accuracy")) for field in
                          ("operator", "numeric_value", "mandatory_status")]
            review = f"{counts['manual_review']}/{counts['normalized']}" if counts.get("normalized") else "N/A"
            lines.append("| " + " | ".join(map(str, [mode, *accuracies, review, counts.get("unsupported"), counts.get("duplicates")])) + " |")
        lines += ["", "| Mode | Cache | Median seconds | Median tokens | Median calls | Status counts |",
                  "|---|---|---:|---:|---:|---|"]
        for mode in MODES:
            for cache, stats in data["performance"][mode].items():
                lines.append(f"| {mode} | {cache} | {stats['latency_all_attempts']['median']:.3f} | "
                             f"{stats['total_tokens']['median']} | {stats['llm_calls']['median']} | {stats['counts']} |")
        lines += ["", "| Requirement | Ground truth | Rules | LLM | Hybrid |", "|---|---|---|---|---|"]
        for row in data["matrix"]:
            def cell(value):
                return str(value).replace("|", "\\|")
            attributes = row["truth"]["attributes"]
            ground = "; ".join(f"{key}={attributes[key]['values']}" for key in
                               ("operator", "numeric_value", "unit", "measurement_period") if key in attributes and attributes[key]["values"])
            lines.append("| " + " | ".join(cell(value) for value in [row["requirement"], ground,
                          *(row[mode]["detail"] for mode in MODES)]) + " |")
        lines += ["", "### Source and error checks", ""]
        for mode in MODES:
            obs = data["observations"][mode]
            lines.append(f"- {mode} selected pages {obs['selected_pages']}. A.4 matched with evidence on both pages "
                         f"{obs['a4_match_with_citations_on_both_pages']}. Nested attributes correct "
                         f"{obs['a4_subset_attributes_correct']}. PAN/GST matches {obs['registration_matches']}, "
                         f"with candidate labels {obs['registration_predictions']}. "
                         f"Annexure II.11 candidate count {len(obs['annexure_ii_item_11_predictions'])}. "
                         f"Annexure II.11 surfaced for review {obs['annexure_ii_item_11_flagged_for_review']}. "
                         f"Declaration-labeled eligibility candidates {obs['declaration_in_eligibility']}.")
        contribution = data["contribution"]
        lines.extend(["", f"Incremental correct hybrid matches {contribution.get('additional_correct_hybrid')}. "
                      f"Additional incorrect hybrid identifications {contribution.get('additional_incorrect_hybrid')}. "
                      f"Correct rules matches lost {contribution.get('correct_rules_lost')}.",
                      "The matrix preserves the frozen matcher. A quotation overlap is a diagnostic hint and does not change a score.", ""])
    lines += ["## Limits", "", "Model residency was not controlled. A missing prediction may be an extraction failure, a citation "
              "failure, or a matcher identity failure. The requirement matrix distinguishes these where the available "
              "predictions and evidence support attribution. Matching scores and verification scores are separate.", ""]
    if result.get("accuracy_chart"):
        lines += ["[Identification metrics chart](identification.svg)", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("controlled", type=Path)
    parser.add_argument("pipeline", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    consolidate(args.controlled, args.pipeline, args.output)


if __name__ == "__main__":
    main()
