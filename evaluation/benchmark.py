"""Rotating, resumable comparisons on matching sources and annotations."""

from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
from tempfile import NamedTemporaryFile
from time import sleep
from uuid import uuid4

from . import runner, stages
from .dataset import digest


def hardware():
    return {"os": platform.platform(), "architecture": platform.machine(), "processor": platform.processor() or None,
            "logical_cpus": os.cpu_count(), "python": platform.python_version(),
            "peak_memory_bytes": None, "peak_memory_reason": "Ollama runs separately. Combined process/GPU peak memory is unavailable."}


def source_fingerprint():
    root = Path(__file__).resolve().parents[1]
    paths = sorted((*root.glob("*.py"), *root.glob("evaluation/*.py")))
    return {path.relative_to(root).as_posix(): digest(path.read_bytes()) for path in paths}


def local_model(timeout):
    import httpx
    import ollama
    from llm_extractor import LOCAL_HOST, MODEL

    details = {"name": MODEL, "digest": None, "quantization": None, "ollama_version": None}
    try:
        with httpx.Client(timeout=min(timeout, 5), trust_env=False) as http:
            response = http.get(LOCAL_HOST + "/api/version")
            response.raise_for_status()
            details["ollama_version"] = response.json().get("version")
        client = ollama.Client(host=LOCAL_HOST, timeout=min(timeout, 5), trust_env=False)
        model = next((row for row in client.list().models if row.model == MODEL), None)
        if model:
            details.update(digest=model.digest, quantization=model.details.quantization_level if model.details else None)
        resident = next((row for row in client.ps().models if row.model == MODEL), None)
        details["resident_before_benchmark"] = resident is not None
        details["resident_vram_bytes"] = getattr(resident, "size_vram", None)
    except (httpx.HTTPError, ollama.ResponseError, ConnectionError, ValueError, AttributeError) as error:
        details["discovery_error"] = type(error).__name__
    return details


def checkpoint(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w", delete=False) as handle:
        temporary = Path(handle.name)
        json.dump(state, handle, ensure_ascii=False, allow_nan=False)
    try:
        for wait in (.05, .1, .2, .4, .8):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                # OneDrive and report readers can briefly hold the existing file open on Windows.
                sleep(wait)
        else:
            temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def benchmark(dataset, output, *, modes=("rules", "llm", "hybrid"), inference="live", repetitions=1, resume=None,
              generation=None, fixtures=None, run_slot=None, **settings):
    from .llm_baseline import Generation, fingerprint

    if not modes or len(set(modes)) != len(modes) or set(modes) - {"rules", "llm", "hybrid"}:
        raise ValueError("Choose a comma-separated list of distinct modes from rules,llm,hybrid.")
    if repetitions < 1 or inference not in {"fixture", "live"}:
        raise ValueError("Use at least one repetition and select live or fixture inference.")
    if "llm" in modes and settings.get("tasks") and set(settings["tasks"]) & {"assessment", "readiness"}:
        raise ValueError("Select extraction tasks for a benchmark including the LLM-only baseline.")
    if inference == "fixture" and fixtures is None and set(modes) - {"rules"}:
        raise ValueError("Fixture inference needs prerecorded replies.")
    generation = generation or Generation()
    settings = {"track": "controlled", **settings}
    run_slot = run_slot or runner.run
    material = json.loads(json.dumps({"modes": modes, "repetitions": repetitions, "inference": inference, "settings": settings,
                                     "generation": asdict(generation), "dataset": digest(dataset.path.read_bytes()),
                                     "prompt_schema_hash": fingerprint(), "fixture_hash": digest(json.dumps(fixtures, sort_keys=True).encode())
                                     if fixtures is not None else None}))
    path = Path(resume) if resume else Path(output) / uuid4().hex / "checkpoint.json"
    if path.is_dir():
        path /= "checkpoint.json"
    if resume:
        state = json.loads(path.read_bytes())
        if state["configuration"] != material:
            raise ValueError("Resume with the same dataset, fixtures, modes, tasks, track, cache and generation settings.")
        if state["hardware"] != hardware():
            raise ValueError("Resume on the same machine and Python environment.")
        if state.get("source_fingerprint") and state["source_fingerprint"] != source_fingerprint():
            raise ValueError("Extraction or evaluation source changed since this checkpoint.")
        if inference == "live" and set(modes) - {"rules"}:
            current_model = local_model(settings.get("timeout", 60))
            if any(state["model"].get(key) != current_model.get(key) for key in ("digest", "ollama_version")):
                raise ValueError("The Ollama version or model digest changed since the original benchmark.")
    else:
        state = {"benchmark_id": path.parent.name, "timestamp": datetime.now(timezone.utc).isoformat(),
                 "configuration": material, "hardware": hardware(), "completed": {},
                 "source_fingerprint": source_fingerprint(),
                 "model": local_model(settings.get("timeout", 60)) if inference == "live" and set(modes) - {"rules"}
                 else {"name": "qwen2.5:7b" if set(modes) - {"rules"} else None}}
        checkpoint(path, state)
    for repeat in range(repetitions):
        offset = repeat % len(modes)
        for mode in (*modes[offset:], *modes[:offset]):
            key = f"{repeat + 1}:{mode}"
            if key in state["completed"]:
                continue
            state["completed"][key] = run_slot(dataset, mode=mode, inference="none" if mode == "rules" else inference,
                                               fixtures=None if mode == "rules" else (fixtures or {}).get(mode, fixtures),
                                               repetitions=1, round_offset=repeat, generation=generation, **settings)
            checkpoint(path, state)
    runs = {}
    comparisons = {}
    for mode in modes:
        slots = [state["completed"][f"{repeat + 1}:{mode}"] for repeat in range(repetitions)]
        combined = dict(slots[0], configuration=slots[0]["configuration"] | {"repetitions": repetitions})
        combined["documents"] = []
        for position, first in enumerate(slots[0]["documents"]):
            combined["documents"].append(first | {"attempts": [attempt for slot in slots
                for attempt in slot["documents"][position]["attempts"]]})
        # Score the first cold repetition, or the first warm repetition for warm-only runs.
        runs[mode] = runner.summarize(combined)
    for run in state["completed"].values():
        for document in run["documents"]:
            for attempt in document["attempts"]:
                signature = (document["sha256"], document.get("annotation_hash"), document.get("scenario_hash"),
                             attempt["diagnostics"].get("source_hash") if settings["track"] == "controlled" else None)
                # Failed preprocessing is retained and has no equivalent extracted packet to compare.
                if not attempt["diagnostics"].get("source_hash"):
                    continue
                previous = comparisons.setdefault(document["document_id"], signature)
                if signature != previous:
                    raise ValueError("Source, annotation, scenario or controlled page/table fingerprint changed during the benchmark.")
    report = {key: value for key, value in state.items() if key != "completed"}
    report.update(execution_order=list(state["completed"]), runs=runs, contribution=contribution(runs))
    return report, path.parent


def contribution(runs):
    identifiers, qualities = {}, {}
    for mode, run in runs.items():
        discovered, correct, wrong, reviewed = set(), set(), set(), set()
        for doc in run["documents"]:
            attempt = doc["attempts"][0]
            for task, score in attempt["scores"].items():
                for item, row in stages.index(score).items():
                    identity = (doc["document_id"], task, item)
                    entry = identifiers.setdefault(identity, set())
                    if row["prediction"]:
                        entry.add(mode)
                        discovered.add(identity)
                        (correct if stages.correct(row) else wrong).add(identity)
                    if score["scope_complete"] and not score["draft_included"]:
                        reviewed.add(identity)
        qualities[mode] = {"correct": correct, "incorrect": wrong, "discovered": discovered, "reviewed": reviewed}
    partitions = Counter(",".join(mode for mode in runs if mode in known) or "missed all" for known in identifiers.values())
    modes = list(runs)
    output = {"items": len(identifiers), "partitions": dict(partitions),
              "items_by_recovery": [{"document": item[0], "task": item[1], "item": item[2],
                                     "recovered_by": [mode for mode in modes if mode in known]}
                                    for item, known in sorted(identifiers.items())]}
    if "rules" not in modes or "hybrid" not in modes:
        return output
    rules, hybrid = qualities["rules"], qualities["hybrid"]
    output.update(recovered_by_rules_and_hybrid=len(rules["discovered"] & hybrid["discovered"]),
                  recovered_by_all_three=sum(len(recovered) == 3 for recovered in identifiers.values()) if len(modes) == 3 else None,
                  only_rules=partitions["rules"], only_llm=partitions["llm"], only_hybrid=partitions["hybrid"],
                  missed_by_all=partitions["missed all"],
                  additional_correct_hybrid=len(hybrid["correct"] - rules["correct"]),
                  additional_incorrect_hybrid=len(hybrid["incorrect"] - rules["incorrect"]),
                  correct_rules_lost=len(rules["correct"] - hybrid["correct"]))
    deltas = []
    for task, scopes in runs["hybrid"]["metrics"].items():
        for scope, values in scopes.items():
            before = runs["rules"]["metrics"].get(task, {}).get(scope)
            if before and "complete reviewed coverage" in scope and not runs["hybrid"]["configuration"]["include_draft"]:
                deltas.append({"task": task, "scope": scope, **{name: difference(
                    values[name]["micro"]["value"], before[name]["micro"]["value"]) for name in ("precision", "recall", "f1")}})
    output["reviewed_accuracy_differences"] = deltas
    output["cost_by_document_cache"] = []
    for rules_doc, hybrid_doc in zip(runs["rules"]["documents"], runs["hybrid"]["documents"]):
        for rule_attempt, hybrid_attempt in zip(rules_doc["attempts"], hybrid_doc["attempts"]):
            elapsed = hybrid_attempt["runtime_seconds"] - rule_attempt["runtime_seconds"]
            base = rule_attempt["runtime_seconds"]
            added_reviewed = additional_reviewed_matches(rule_attempt, hybrid_attempt)
            output["cost_by_document_cache"].append({"document": rules_doc["document_id"], "cache": rule_attempt["cache"],
                "repeat": rule_attempt["repeat"], "additional_seconds": elapsed, "relative_latency": hybrid_attempt["runtime_seconds"] / base if base else None,
                "additional_tokens": difference(hybrid_attempt["diagnostics"].get("total_tokens",
                    0 if not hybrid_attempt["diagnostics"]["llm_calls"] else None), 0),
                "manual_review_change": difference(manual_review(hybrid_attempt), manual_review(rule_attempt)),
                "seconds_per_additional_reviewed_correct": elapsed / added_reviewed if added_reviewed else None})
    return output


def difference(after, before):
    return after - before if after is not None and before is not None else None


def additional_reviewed_matches(before, after):
    count = 0
    for task in before["scores"].keys() & after["scores"].keys():
        old, new = before["scores"][task], after["scores"][task]
        if old["scope_complete"] and new["scope_complete"] and not (old["draft_included"] or new["draft_included"]):
            previous = stages.index(old)
            count += sum(stages.correct(row) and not stages.correct(previous.get(item))
                         for item, row in stages.index(new).items())
    return count


def manual_review(attempt):
    reports = attempt.get("stages", {})
    return sum(score["counts"]["manual_review"] for score in reports.values()) if reports else None
