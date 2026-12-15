"""Machine-readable and human-readable run artifacts."""

import csv
import json
from pathlib import Path


def write(report, directory):
    root = Path(directory) / report["run_id"]
    root.mkdir(parents=True, exist_ok=False)
    (root / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    with (root / "comparisons.csv").open("w", encoding="utf-8", newline="") as handle:
        out = csv.writer(handle)
        out.writerow(["document", "cache", "repeat", "task", "scope", "item", "field", "decision", "expected", "predicted", "correct"])
        for doc in report["documents"]:
            for run in doc["attempts"]:
                for task, score in run["scores"].items():
                    for row in score["comparisons"]:
                        for name, data in (row.get("attributes") or {"": {}}).items():
                            out.writerow([doc["document_id"], run["cache"], run["repeat"], task, score["scope"], row["item"], name,
                                          row["decision"], json.dumps(data.get("expected"), ensure_ascii=False),
                                          json.dumps(data.get("actual", row["prediction"]), ensure_ascii=False), data.get("correct")])
    lines = [f"# Evaluation {report['run_id']}", "", f"- Dataset {report['dataset_version']} · {report['dataset_hash']}",
             f"- Mode {report['mode']} · inference {report['inference']} · {report['document_count']} document(s)",
             f"- Model {report['model'] or 'none'} · Git {report['git_commit'] or 'unavailable'}", "", "## Scoped metrics", ""]
    if report["configuration"]["include_draft"]:
        lines.append("**Exploratory run. Includes unreviewed annotations.**")
    for task, scopes in report["metrics"].items():
        for scope, values in scopes.items():
            lines.append(f"- {task} · {scope}")
            entries = {"classification accuracy": values["classification"]["accuracy"]} if task == "classification" else {
                name: values[name]["micro"] for name in ("precision", "recall", "f1")}
            for name, value in entries.items():
                shown = f"{value['value']:.1%}" if value["value"] is not None else "N/A"
                lines.append(f"  - {name.upper()} {shown} ({value['numerator']}/{value['denominator']})")
    lines += ["", "## Runtime", ""]
    for cache, stats in sorted(report["performance"].items()):
        timing = stats["latency_all_attempts"]
        lines.append(f"- {cache}: {stats['counts']} · median {timing['median']:.3f} s · min {timing['min']:.3f} s · max {timing['max']:.3f} s · p95 {timing['p95'] if timing['p95'] is not None else 'N/A'}")
    lines += ["", "## Coverage and errors", ""]
    for doc in report["documents"]:
        coverage = ", ".join(f"{task} {value['reviewed']}/{value['items']} reviewed" for task, value in doc["coverage"].items())
        lines.append(f"- {doc['document_id']} · {doc['split']} · {doc['annotation_status']} v{doc['annotation_version'] or '-'} · {coverage or 'no annotations'}")
        for attempt in doc["attempts"]:
            if attempt.get("error"):
                lines.append(f"  - {attempt['cache']} attempt {attempt['repeat']}: {attempt['error']}")
    lines.extend(f"- {name}: {count}" for name, count in sorted(report["errors"].items()))
    lines.extend(["", "## Limitations", "", *["- " + issue for issue in report["limitations"]]])
    (root / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


def compare(left, right):
    fields = ("dataset_hash", "cache_mode")
    config = ("tasks", "split", "document_id", "document_type", "include_draft", "repetitions")
    if any(left[key] != right[key] for key in fields) or any(left["configuration"][key] != right["configuration"][key] for key in config):
        raise ValueError("Reports must share dataset, selected scope, repetitions, and cache mode.")
    if (left.get("track", "pipeline"), left["configuration"].get("source_pages", [])) != (
        right.get("track", "pipeline"), right["configuration"].get("source_pages", [])
    ):
        raise ValueError("Reports must share benchmark track and source pages.")
    def material(report):
        return [(item["document_id"], item["sha256"], item["annotation_version"], item.get("annotation_hash"),
                 item.get("scenario_hash")) for item in report["documents"]]
    if material(left) != material(right):
        raise ValueError("Reports use different document or annotation revisions.")
    if {left["inference"], right["inference"]} == {"fixture", "live"}:
        raise ValueError("Prerecorded and live inference are separate evaluation regimes.")
    return {side: {key: report[key] for key in ("run_id", "mode", "inference", "performance", "metrics")}
            for side, report in (("left", left), ("right", right))}


def write_benchmark(report, root):
    from .benchmark_reporting import write
    return write(report, root)
