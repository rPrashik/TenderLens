"""Create or verify the Phase 3C.6 benchmark configuration without reading PDFs."""

import argparse
import importlib.metadata
import json
import platform
from pathlib import Path

from llm_extractor import CLASSIFICATION_PROMPT, MODEL
from requirement_structure import VERSION as NORMALIZATION
from eligibility_hybrid import PROMPT as HYBRID_PROMPT, Budget
from . import annotations
from .dataset import Dataset, ROOT, digest
from .llm_baseline import Generation, fingerprint
from .structured_accuracy import VERSION as METRIC


DEFAULT = ROOT / "evaluation" / "datasets" / "phase3c6-freeze.json"
RELEASE = ROOT / "evaluation" / "datasets" / "phase3c7-release-freeze.json"
SOURCE = ROOT / "evaluation" / "datasets" / "synthetic-structure-challenge.json"
MODEL_RECORD = ROOT / "evaluation" / "reports" / "phase3c5-frozen-controlled" / "4d4d744d807f491abcb306adebe2353b" / "benchmark.json"
SEALED = {"pec-computer-amc", "tnpsc-website", "peso-cloud-migration"}


def snapshot(dataset, model, *, register=True):
    packages = ("PyMuPDF", "pydantic", "ollama", "fastapi", "pytest", "streamlit", "httpx", "matplotlib")
    versions = {}
    for name in packages:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    folders = ("evaluation", "tender_api")
    files = {*ROOT.glob("*.py"), *(path for folder in folders for path in (ROOT / folder).rglob("*.py")),
             ROOT / "requirements.txt", SOURCE, ROOT / "tests" / "test_requirement_structure.py",
             ROOT / "tests" / "test_assessment.py"}
    manifest = dataset.load() if register else None
    records = {}
    for entry in manifest.documents if manifest else ():
        if entry.document_id in SEALED and (entry.dataset_split != "held_out_test" or entry.annotation_version != 1
                                            or entry.annotation_status != "draft"):
            raise ValueError(f"Sealed record changed: {entry.document_id}")
        current = annotations.load(dataset, entry)
        if entry.document_id in SEALED and (current is None or any(task.items for task in current.tasks.values())):
            raise ValueError(f"Sealed document has semantic annotations: {entry.document_id}")
        records[entry.document_id] = {"source_sha256": entry.sha256, "split": entry.dataset_split,
            "status": entry.annotation_status, "version": entry.annotation_version,
            "annotation_hash": digest(current.model_dump_json().encode()) if current else None}
    if register and not SEALED <= records.keys():
        raise ValueError("The expected sealed records are missing.")
    return {"freeze_version": 1, "source_fingerprints": {path.relative_to(ROOT).as_posix(): digest(path.read_bytes())
                                                        for path in sorted(files)},
            "dataset_manifest_hash": digest(dataset.path.read_bytes()) if register else None, "annotations": records,
            "normalization": NORMALIZATION, "matcher": "semantic-v2.1", "structured_metric": METRIC,
            "model": model, "python": platform.python_version(), "dependency_versions": versions,
            "prompts": {"llm_only_schema_and_prompt": fingerprint(), "hybrid_eligibility": digest(HYBRID_PROMPT.encode()),
                        "classification": digest(CLASSIFICATION_PROMPT.encode())},
            "configuration": {"model_identifier": MODEL, "temperature": 0, "live_comparable": {
                "context_tokens": 8192, "output_tokens": 1400, "timeout_seconds": 100, "llm_only_retries": 0,
                "seed": Generation().seed, "hybrid_budget": vars(Budget.configured())},
                "controlled_cache": ["cold", "warm"], "controlled_repetitions_per_cache": 3,
                "pipeline_cache": "cold", "pipeline_repetitions": 1,
                "quality_sample": "First cold attempt per document for comparison",
                "phase_3c6": "offline rules plus saved live prediction replay"},
            "metric_definitions": {
                "identity": "One-to-one semantic-v2.1; incomplete page scopes do not score precision.",
                "strict": "Material annotated fields compared with the legacy equality and explicit evidence alignment.",
                "fully_correct": "An identified reviewed item with all material applicable fields correct and grounded aligned evidence.",
                "decision_correctness": "Agreements over supplied independent outcome labels only.",
                "synthetic": "Frozen authored cases reported separately. They are not human-reviewed public tenders."}}


def release_snapshot(dataset, model, *, code_only=False):
    from table_cache import TABLE_VERSION

    data = snapshot(dataset, model, register=not code_only)
    paths = data.pop("source_fingerprints")
    labels = ("evaluation/", "tests/")
    data["extraction_fingerprints"] = {key: value for key, value in paths.items() if not key.startswith(labels)}
    data["evaluation_fingerprints"] = {key: value for key, value in paths.items() if key.startswith(labels)}
    development = ROOT / "tests" / "test_qualification_release.py"
    data["evaluation_fingerprints"][development.relative_to(ROOT).as_posix()] = digest(development.read_bytes())
    data["freeze_version"] = 2
    data["release"] = "phase3c7"
    data["cache_version"] = TABLE_VERSION
    data["configuration"]["phase_3c7"] = "Rules-only replay of the preserved exposed 24-case challenge, IIM and CUTN"
    data["configuration"].pop("phase_3c6", None)
    data["frozen_challenge_sha256"] = digest(SOURCE.read_bytes())
    if code_only:
        data.pop("dataset_manifest_hash")
        data.pop("annotations")
    return data


def verify(frozen, dataset, *, code_only=False):
    if frozen.get("freeze_version") == 2:
        current = release_snapshot(dataset, frozen["model"], code_only=code_only)
        expected = {key: value for key, value in frozen.items()
                    if not code_only or key not in {"dataset_manifest_hash", "annotations"}}
        return [key for key in sorted(expected.keys() | current.keys()) if expected.get(key) != current.get(key)]
    if code_only:
        raise ValueError("Code-only verification is supported by the release profile.")
    now = snapshot(dataset, frozen["model"])
    differences = [key for key in sorted(frozen.keys() | now.keys()) if frozen.get(key) != now.get(key)]
    if "source_fingerprints" in differences:
        previous, current = frozen["source_fingerprints"], now["source_fingerprints"]
        differences.extend(path for path in sorted(previous.keys() | current.keys()) if previous.get(path) != current.get(path))
    return differences


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["create", "verify"])
    cli.add_argument("--freeze", type=Path)
    cli.add_argument("--profile", choices=["phase3c6", "release"], default="phase3c6")
    cli.add_argument("--code-only", action="store_true", help="Verify release code independently of the future annotation lock")
    cli.add_argument("--model-record", type=Path, default=MODEL_RECORD)
    cli.add_argument("--check-model", action="store_true", help="Check local Ollama metadata without inference")
    args = cli.parse_args()
    args.freeze = args.freeze or (RELEASE if args.profile == "release" else DEFAULT)
    dataset = Dataset()
    if args.action == "create":
        saved = json.loads(args.model_record.read_bytes())["model"]
        if saved["name"] != MODEL or not saved.get("digest"):
            cli.error("The supplied benchmark does not identify the expected model and digest.")
        with args.freeze.open("x", encoding="utf-8") as handle:
            data = release_snapshot(dataset, saved) if args.profile == "release" else snapshot(dataset, saved)
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        print(args.freeze)
        return
    frozen = json.loads(args.freeze.read_bytes())
    changed = verify(frozen, dataset, code_only=args.code_only)
    if args.check_model:
        from .benchmark import local_model
        if frozen["model"].get("digest") != local_model(10).get("digest"):
            changed.append("local Ollama model digest")
    if changed:
        cli.error("Freeze mismatch in " + ", ".join(changed))
    print("Release code freeze verified." if args.code_only else "Freeze verified. Sealed registration metadata is intact.")


if __name__ == "__main__":
    main()
