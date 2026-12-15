"""Consolidated benchmark artifacts with scoped metrics and per-document errors."""

from collections import Counter
import csv
import json
from pathlib import Path

from .metrics import aggregate, classification


def error_details(report):
    for mode, run in report["runs"].items():
        for document in run["documents"]:
            for attempt in document["attempts"]:
                base = {"document": document["document_id"], "mode": mode, "cache": attempt["cache"], "repeat": attempt["repeat"]}
                for task, stages in attempt.get("stages", {}).items():
                    for stage in ("raw", "final"):
                        score = stages[stage]
                        indexed = {row["item"]: row for row in score["comparisons"] if row["item"] is not None}
                        for error in score["errors"]:
                            row = indexed.get(error.get("item"), {})
                            candidates = [row for row in stages["raw_candidates" if stage == "raw" else "final_candidates"]
                                          if task != "eligibility" or row["attributes"].get("requirement_type", "eligibility_criterion")
                                          == "eligibility_criterion"]
                            prediction = candidates[error["prediction"]] if "prediction" in error else row.get("prediction")
                            yield base | {"task": task, "stage": stage, "category": error["kind"], "item": error.get("item"),
                                          "source": row.get("expected_evidence", []) or ((prediction or {}).get("citations", [])),
                                          "expected": {name: value["expected"] for name, value in row.get("attributes", {}).items()},
                                          "predicted": (prediction or {}).get("attributes"), "explanation": row.get(
                                              "decision", "Independent check of the normalized candidate or cited page.")}
                    for item, decision in stages["decisions"].items():
                        if decision in {"incorrect accepted", "correct rejected"}:
                            row = next(entry for entry in stages["final"]["comparisons"] if entry["item"] == item)
                            yield base | {"task": task, "stage": "verification", "category": decision, "item": item,
                                          "source": row.get("expected_evidence", []),
                                          "expected": {name: value["expected"] for name, value in row["attributes"].items()},
                                          "predicted": (row["prediction"] or {}).get("attributes"), "explanation": row["decision"]}
                    if stages["counts"]["form_or_nonqualification"]:
                        yield base | {"task": task, "stage": "raw", "category": "eligibility versus nonqualification",
                                      "predicted": stages["counts"]["form_or_nonqualification"],
                                      "explanation": "These raw candidates are classified separately from eligibility criteria."}
                    unsupported = stages.get("unsupported_candidates")
                    if unsupported is None:
                        unsupported = [candidate for candidate in stages["final_candidates"] if not candidate["citations"]]
                    for candidate in unsupported:
                        yield base | {"task": task, "stage": "verification", "category": "invalid or missing quotation",
                                      "source": candidate["citations"], "predicted": candidate["attributes"],
                                      "explanation": "The independent source check found no complete grounded citation."}
                for failure in attempt["diagnostics"].get("llm_baseline", {}).get("failures", []):
                    yield base | {"task": failure["task"], "stage": "generation", "category": failure["category"],
                                  "source": failure["pages"], "expected": "Valid structured response",
                                  "predicted": None, "explanation": f"Packet {failure['batch']}, retry {failure['retry']}"}
                if attempt.get("error"):
                    yield base | {"task": None, "stage": "execution", "category": attempt["status"], "source": [],
                                  "expected": None, "predicted": None, "explanation": attempt["error"]}


def csv_file(path, fields, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value
                             for key, value in row.items()})


def metric_rows(report):
    grouped = {}
    for mode, run in report["runs"].items():
        for document in run["documents"]:
            attempt = document["attempts"][0]
            for task, stages in attempt.get("stages", {}).items():
                for stage in ("raw", "final", "verified"):
                    score = stages[stage]
                    fields = {key: score["identification"][key] for key in ("precision", "recall", "f1")}
                    fields.update(score["evidence"])
                    fields.update({f"{key} {metric}": value for key, field in score["attributes"].items()
                                   for metric, value in field.items()})
                    fields["conflict detection accuracy"] = score["conflict_detection_accuracy"]
                    if "date_role_accuracy" in score:
                        fields["date role accuracy"] = score["date_role_accuracy"]
                    if stage == "final":
                        fields.update({name: stages[name] for name in ("incorrectly_verified", "unsupported_rate", "historical_exclusion")})
                    if task == "classification":
                        grouped.setdefault((mode, task, stage, score["scope"], "classification pairs"), []).extend(score["classification_pairs"])
                    for key, value in fields.items():
                        grouped.setdefault((mode, task, stage, score["scope"], key), []).append(value)
    for (mode, task, stage, scope, metric), values in sorted(grouped.items()):
        prefix = dict(mode=mode, task=task, stage=stage, evaluated_scope=scope)
        if metric == "classification pairs":
            scored = classification(values, scope)
            yield prefix | {"metric": "classification accuracy", "aggregation": "micro"} | scored["accuracy"]
            yield prefix | {"metric": "classification F1", "aggregation": "macro"} | scored["macro"]["f1"]
            for label, counts in scored["per_class"].items():
                for name in ("precision", "recall", "f1"):
                    yield prefix | {"metric": f"{label} {name}", "aggregation": "per class"} | counts[name]
            continue
        for aggregation, value in aggregate(values, scope).items():
            yield prefix | {"metric": metric, "aggregation": aggregation} | value


def write(report, root):
    root = Path(root)
    report["error_details"] = list(error_details(report))
    report["metrics"] = list(metric_rows(report))
    document_rows = []
    for mode, run in report["runs"].items():
        for doc in run["documents"]:
            for attempt in doc["attempts"]:
                document_rows.append({"mode": mode, "document": doc["document_id"], "source_type": doc["source_type"],
                    "split": doc["split"], "annotation": doc["annotation_status"], "cache": attempt["cache"], "repeat": attempt["repeat"],
                    "status": attempt["status"], "seconds": attempt["runtime_seconds"],
                    "phases": {key: value for key, value in attempt["diagnostics"].items() if isinstance(value, (int, float))},
                    "stages": {task: score["counts"] for task, score in attempt.get("stages", {}).items()}})
    csv_file(root / "documents.csv", ["mode", "document", "source_type", "split", "annotation", "cache", "repeat",
                                     "status", "seconds", "phases", "stages"], document_rows)
    csv_file(root / "metrics.csv", ["mode", "task", "stage", "evaluated_scope", "metric", "aggregation", "numerator",
                                   "denominator", "sample_size", "scope", "value"], report["metrics"])
    csv_file(root / "errors.csv", ["mode", "document", "cache", "repeat", "task", "stage", "category", "item",
                                  "source", "expected", "predicted", "explanation"], report["error_details"])
    report["charts"] = plot(report, root)
    (root / "README.md").write_text(markdown(report), encoding="utf-8")
    (root / "benchmark.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def markdown(report):
    configuration = report["configuration"]
    settings = configuration["settings"]
    first = next(iter(report["runs"].values()))
    lines = ["# TenderLens extraction benchmark", "", "## Executive summary", "",
             f"- Track {settings['track']} with {'explicit source page selection' if settings.get('page_numbers') else 'whole-document input'}.",
             f"- Inference {configuration['inference']}. Rules mode uses no Ollama calls.",
             f"- Draft scoring {'enabled for exploration' if settings.get('include_draft') else 'disabled'}.",
             "", "## Dataset and annotation review", ""]
    for doc in first["documents"]:
        lines.append(f"- {doc['document_id']} — {doc['source_type']}, {doc['split']}, {doc['annotation_status']} v{doc['annotation_version']}.")
    lines += ["", "## Methodology and model configuration", "",
              f"- Source pages {settings.get('page_numbers') or 'all'}. Cache {first['cache_mode']}. "
              f"{configuration['repetitions']} measured repetitions per mode and cache.",
              "- Execution order rotates each repetition. The first attempt per document contributes to accuracy.",
              "- Acceptance checks source grounding independently of production output. Grounding alone does not prove semantic accuracy.",
              "- Document cache state is measured. Ollama model residency and prompt caching follow the local service.",
              f"- Generation {configuration['generation']}. Model {report['model']}.",
              "", "## Runtime and token consumption", "",
              "| Mode | Cache | Attempts | Min (s) | Median (s) | Mean (s) | SD (s) | Max (s) | P95 (s) | Median tokens | Status |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    def show(value):
        return "N/A" if value is None else f"{value:.3g}"
    for mode, run in report["runs"].items():
        for cache, stats in run["performance"].items():
            timing = stats["latency_all_attempts"]
            columns = " | ".join(show(timing[field]) for field in ("min", "median", "mean", "stdev", "max", "p95"))
            tokens = 0 if mode == "rules" else stats["total_tokens"]["median"]
            lines.append(f"| {mode} | {cache} | {timing['samples']} | {columns} | {show(tokens)} | {stats['counts']} |")
    lines += ["", "## Extraction accuracy, metadata and evidence verification", "",
              "| Mode | Task | Stage | Metric | Scope | Value |",
              "|---|---|---|---|---|---:|"]
    for row in report["metrics"]:
        if row["aggregation"] == "micro" and row["metric"] in {
            "precision", "recall", "f1", "classification accuracy", "value accuracy", "conflict detection accuracy",
            "quote_grounding_rate", "incorrectly_verified", "unsupported_rate"
        }:
            lines.append(f"| {row['mode']} | {row['task']} | {row['stage']} | {row['metric']} | {row['evaluated_scope']} | "
                         f"{show(row['value'])} ({row['numerator']}/{row['denominator']}) |")
    lines += ["", "## LLM contribution", ""]
    lines += [f"- {key.replace('_', ' ')} — {value}" for key, value in report["contribution"].items() if isinstance(value, (int, dict))]
    lines += ["", "## Error analysis", ""]
    for (doc, mode, kind), count in sorted(Counter((row["document"], row["mode"], row["category"])
                                                   for row in report["error_details"]).items()):
        lines.append(f"- {doc} / {mode} / {kind} — {count}")
    lines += ["", "## Known limitations", "",
              "- Complete reviewed scopes are needed for precision. Draft results are descriptive development measurements.",
              "- The LLM-only baseline has no semantic recovery. Complex required-document conditions can still require review.",
              "- Rules and hybrid raw counts start at the earliest observable extractor candidate. Raw hybrid Ollama replies are separate.",
              "- PDF table cache warm-up is recorded separately. Peak combined process and GPU memory is unavailable."]
    if report["charts"]:
        lines += ["", "## Figures", "", *[f"- [{name}]({name})" for name in report["charts"]]]
    return "\n".join(lines) + "\n"


def plot(report, directory):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return []
    measurements = [(mode, cache, data["latency_all_attempts"])
                    for mode, run in report["runs"].items() for cache, data in run["performance"].items()]
    if not measurements or min(data["samples"] for _, _, data in measurements) < 3:
        return []
    labels = [f"{mode} · {cache} (n={data['samples']})" for mode, cache, data in measurements]
    figure, axis = plt.subplots(figsize=(8, 4.4), layout="constrained")
    for index, (mode, cache, data) in enumerate(measurements):
        color = {"rules": "#0072B2", "llm": "#D55E00", "hybrid": "#009E73"}[mode]
        median = data["median"]
        axis.errorbar(median, index, xerr=[[median - data["min"]], [data["max"] - median]],
                      marker="o", linestyle="none", capsize=4, color=color)
    settings = report["configuration"]["settings"]
    axis.set_yticks(range(len(labels)), labels)
    axis.invert_yaxis()
    axis.set(xlabel="Elapsed seconds (median and observed range)",
             title=f"TenderLens {settings['track']} benchmark · {report['configuration']['inference']}")
    if settings.get("include_draft"):
        axis.set_title(f"{axis.get_title()} · draft annotations")
    axis.grid(axis="x", alpha=.25)
    filename = "extraction-latency.svg"
    figure.savefig(directory / filename)
    plt.close(figure)
    charts = [filename]
    token_groups = [(mode, cache, data["input_tokens"]["median"], data["output_tokens"]["median"],
                     data["latency_all_attempts"]["samples"])
                    for mode, run in report["runs"].items() for cache, data in run["performance"].items()]
    token_groups = [row for row in token_groups if row[2] is not None and row[3] is not None]
    if token_groups and any(row[2] + row[3] for row in token_groups):
        figure, axis = plt.subplots(figsize=(8, 4.4), layout="constrained")
        axis.barh(range(len(token_groups)), [row[2] for row in token_groups], label="Input", color="#0072B2")
        axis.barh(range(len(token_groups)), [row[3] for row in token_groups], left=[row[2] for row in token_groups],
                  label="Output", color="#E69F00")
        axis.set_yticks(range(len(token_groups)), [f"{row[0]} · {row[1]} (n={row[4]})" for row in token_groups])
        axis.invert_yaxis()
        axis.set(xlabel="Median tokens per attempt", title=f"Local model token use · {report['configuration']['inference']}")
        axis.legend()
        figure.savefig(directory / "token-consumption.svg")
        plt.close(figure)
        charts.append("token-consumption.svg")
    return charts
