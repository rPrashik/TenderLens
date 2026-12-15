"""Isolated execution of production extractors for offline evaluation."""

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from . import annotations, metrics, stages
from .dataset import digest
from .llm_baseline import Generation, ModelAdapter, SCHEMA_VERSION, fingerprint
from .schemas import TaskTruth
from .section_scope import bounded_pages, label_candidates, restrict_tables


def prediction(identity, data, citations=(), *, verified=False, section=None):
    return {"canonical": identity, "attributes": data, "citations": list(citations),
            "verified": verified, "section": section}


def rule_classification(pages):
    text = " ".join(page.text for page in pages[:3])
    if re.search(r"\b(?:corrigendum|amendment notice)\b", text, re.I):
        return "corrigendum"
    if re.search(r"\b(?:tender enquiry|notice inviting tender|eligibility criteria|bid submission)\b", text, re.I):
        return "tender"
    return "unknown"


class MeasuredClient:
    def __init__(self, client, diagnostics, generation=None):
        self.client = client
        self.diagnostics = diagnostics
        self.generation = generation

    def chat(self, **options):
        started = perf_counter()
        self.diagnostics["llm_calls"] += 1
        if self.generation:
            options["options"] = self.generation.options(options.get("options"))
        messages = options.get("messages", [])
        prompt_hash = digest(json.dumps([entry["content"] for entry in messages if entry["role"] == "system"],
                                        ensure_ascii=False).encode())
        call = {"prompt_hash": prompt_hash, "options": options.get("options", {}),
                "schema_hash": digest(json.dumps(options.get("format"), sort_keys=True).encode())}
        self.diagnostics.setdefault("model_calls", []).append(call)
        try:
            response = self.client.chat(**options)
            call.update(done_reason=response.done_reason, raw_reply=response.message.content)
            for target, source in (("input_tokens", "prompt_eval_count"), ("output_tokens", "eval_count")):
                if (value := getattr(response, source, None)) is not None:
                    self.diagnostics[target] = self.diagnostics.get(target, 0) + value
                    call[target] = value
            for target, source in (("model_load_seconds", "load_duration"), ("prompt_evaluation_seconds", "prompt_eval_duration"),
                                   ("generation_seconds", "eval_duration")):
                if (value := getattr(response, source, None)) is not None:
                    call[target] = value / 1e9
                    self.diagnostics[target] = self.diagnostics.get(target, 0) + call[target]
            return response
        except Exception as error:
            call["error_type"] = type(error).__name__
            if re.search(r"time.?out|timed out", type(error).__name__ + str(error), re.I):
                self.diagnostics["model_timeouts"] += 1
            raise
        finally:
            call["elapsed_seconds"] = perf_counter() - started
            self.diagnostics["llm_inference_seconds"] += call["elapsed_seconds"]


def fixture_transitions(page):
    """Decode explicitly headed before/after rows in plaintext fixtures."""
    from pdf_ingestion import TableTransition

    headers, rows = (), []
    for line in page.text.splitlines():
        cells = tuple(cell.strip() for cell in line.split("|"))
        if len(cells) != 3:
            headers = ()
        elif re.search(r"\b(existing|previous|original|old)\b", cells[1], re.I) and re.search(
            r"\b(revised|new|amended)\b", cells[2], re.I
        ):
            headers = cells
        elif headers:
            rows.append(TableTransition(*cells, headers, (0, 0, 0, 0), line, True))
    return replace(page, transitions=tuple(rows))


class FixtureClient:
    """Explicit prerecorded Ollama replies. Never contacts the network."""
    def __init__(self, responses):
        self.responses = iter(responses)

    def chat(self, **_):
        import ollama
        try:
            payload = next(self.responses)
        except StopIteration:
            raise ValueError("No prerecorded response remains for this model call.") from None
        return ollama.ChatResponse.model_validate(payload)


@dataclass
class Context:
    entry: object
    pages: tuple
    tables: dict
    task_names: tuple
    client: object
    scenario: dict
    diagnostics: dict
    track: str = "pipeline"


class ProductionAdapter:
    """Adapter contract. Additional baselines can implement predict(context)."""
    def __init__(self, mode):
        self.mode = mode

    def predict(self, context):
        from document_requirements import extract_requirements
        from eligibility import extract_eligibility
        from evidence_validator import validate_evidence, DEADLINE_TRANSITION
        from llm_extractor import extract_document
        from requirement_amendments import parse
        from schemas import DocumentChange, DocumentExtraction
        from field_normalization import canonical_field
        from tender_metadata import inspect_metadata, resolve_metadata

        tasks = context.task_names
        pages = context.pages
        output = {}
        needs_doc = bool(set(tasks) & {"classification", "metadata", "amendments"})
        if needs_doc:
            clock = perf_counter()
            if self.mode == "hybrid":
                extracted, notices = extract_document(pages, client=context.client)
            else:
                kind = rule_classification(pages)
                values, citations = resolve_metadata(inspect_metadata(pages), pages) if kind == "tender" else ({}, {})
                changes = [DocumentChange(change_type="deadline", field_name=row.group("field"),
                                          previous_value=row.group("previous").rstrip("."), revised_value=row.group("revised").rstrip("."),
                                          source_page=page.number, evidence_quote=row.group())
                           for page in pages for sentence in re.split(r"(?<=\.)\s+|\n(?=[A-Z])", page.text)
                           for row in DEADLINE_TRANSITION.finditer(" ".join(sentence.split()))
                           if canonical_field(row.group("field"))] if kind == "corrigendum" else []
                extracted = DocumentExtraction(document_type=kind, metadata_evidence=citations, changes=changes, **values)
                notices = []
            validated = validate_evidence(extracted, pages, notices)
            context.diagnostics["document_pipeline_seconds"] = perf_counter() - clock
            context.diagnostics["document"] = validated.diagnostics
            context.diagnostics["document_notices"] = notices
            if notices and context.diagnostics["model_timeouts"]:
                context.diagnostics["document_status"] = "partial"
            if "classification" in tasks:
                citation = validated.classification
                refs = [{"page": citation.source_page, "quote": citation.evidence_quote}] if (
                    citation and citation.source_page and citation.evidence_quote
                ) else []
                output["classification"] = [prediction("document_type", {"document_type": validated.metadata.document_type}, refs)]
                proposed = extracted.classification
                if proposed:
                    original_refs = [{"page": proposed.source_page, "quote": proposed.evidence_quote}] if (
                        proposed.source_page and proposed.evidence_quote) else []
                    context.diagnostics.setdefault("raw_normalized", {})["classification"] = [
                        prediction("document_type", {"document_type": proposed.document_type}, original_refs)]
            if "metadata" in tasks:
                values = validated.metadata.model_dump(mode="json", exclude={"document_type"})
                for name, info in validated.metadata_evidence.items():
                    if info.status == "conflicting":
                        values[name] = {"status": "conflicting", "values": list(dict.fromkeys(
                            candidate.normalized_value for candidate in info.candidates if candidate.normalized_value))}
                output["metadata"] = [
                    prediction(name, {"value": value}, [{"page": c.source_page, "quote": c.evidence_quote}
                               for c in validated.metadata_evidence[name].candidates] if name in validated.metadata_evidence else [])
                    for name, value in values.items() if value is not None
                ]
            if "amendments" in tasks:
                output["amendments"] = []
                context.diagnostics.setdefault("raw_structured_candidates", {})["amendments"] = [
                    item.model_dump(mode="json") for item in extracted.changes or []]
                kinds = [(entry, True) for entry in validated.verified_changes] + [
                    (entry.change, False) for entry in validated.unverified_changes] + [
                    (entry, False) for entry in validated.historical_references]
                for entry, verified in kinds:
                    row = entry.model_dump(mode="json")
                    parsed = parse(entry.evidence_quote) or {}
                    row.update(operation=parsed.get("operation", "modify" if verified else "unknown"),
                               verification_status="verified" if verified else "historical" if entry.scope == "historical" else "manual_review",
                               effective_date=parsed.get("effective_date"), scope=entry.scope or ("operative" if verified else "ambiguous"))
                    output["amendments"].append(prediction(entry.canonical_field or entry.field_name, row, [
                        {"page": ref.page, "quote": ref.quote} for ref in entry.source_references
                    ] or ([{"page": entry.source_page, "quote": entry.evidence_quote}] if entry.source_page else []), verified=verified))
        if "eligibility" in tasks:
            captured = []
            result = extract_eligibility(pages, tables=context.tables, rules_only=self.mode == "rules", client=context.client,
                                         observe_candidates=captured.extend, use_all_pages=context.track == "controlled")
            clock = perf_counter()
            from eligibility import verify
            context.diagnostics.setdefault("raw_normalized", {})["eligibility"] = [
                prediction(draft.criterion_name, row.model_dump(mode="json"),
                           [cite.model_dump() for cite in draft.evidence_quotes], section=row.section_heading)
                for draft in captured for row in [verify(draft, pages, 0, context.tables)]]
            context.diagnostics.setdefault("raw_structured_candidates", {})["eligibility"] = [
                draft.model_dump(mode="json") for draft in captured]
            context.diagnostics["raw_observation_seconds"] = perf_counter() - clock
            context.diagnostics["eligibility"] = result.diagnostics
            context.diagnostics["eligibility_status"] = result.status
            context.diagnostics["notices"] = result.notices
            output["eligibility"] = [
                prediction(row.criterion_name, row.model_dump(mode="json"), [ref.model_dump() for ref in row.evidence_quotes],
                           verified=row.verification_status == "verified", section=row.section_heading)
                for row in result.criteria if row.requirement_type == "eligibility_criterion"
            ]
        if "documents" in tasks:
            captured = []
            result = extract_requirements(pages, tables=context.tables, ask_model=self.mode == "hybrid", client=context.client,
                                          observe_candidates=captured.extend)
            context.diagnostics.setdefault("raw_normalized", {})["documents"] = [
                prediction(row["key"], row, row["citations"]) for row in captured]
            context.diagnostics["documents"] = {key: value for key, value in result.items() if key != "requirements"}
            output["documents"] = [prediction(row["key"], row, row["citations"], verified=row["verification_status"] == "verified")
                                   for row in result["requirements"]]
        if "assessment" in tasks and "assessment" in context.scenario:
            from assessment_engine import assess
            output["assessment"] = [prediction(row["criterion_id"], row | {"reason": row["explanation"]}, row["evidence_quotes"])
                                    for row in assess(context.scenario["assessment"])["results"]]
        if "readiness" in tasks and "readiness" in context.scenario:
            from document_readiness import evaluate
            summary, rows = evaluate(context.scenario["readiness"])
            output["readiness"] = [prediction(str(row["requirement_id"]), row | {
                "missing_evidence": row["status"] == "missing", "requires_review": row["status"] == "requires_review",
                "reference_date": row.get("reference_date") or summary.get("reference_date"),
            }, row["requirement"]["citations"]) for row in rows]
        return output


ADAPTERS = {"rules": lambda: ProductionAdapter("rules"), "hybrid": lambda: ProductionAdapter("hybrid")}


def current_commit(root):
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                              text=True, check=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def run(dataset, *, mode="rules", inference="none", fixtures=None, split=None, document_id=None, document_type=None,
        tasks=None, repetitions=1, cache_mode="both", include_draft=False, adapter=None, timeout=60,
        track="pipeline", page_numbers=(), generation=None, warmups=0, round_offset=0,
        section_start=None, section_end=None, matcher="strict-v1"):
    from database import TenderDatabase
    from llm_extractor import LOCAL_HOST, MODEL
    from eligibility import extract_tables
    from eligibility_hybrid import Budget
    from table_cache import TableCache
    import pymupdf

    if repetitions < 1 or timeout <= 0 or warmups < 0 or cache_mode not in {"cold", "warm", "both"}:
        raise ValueError("Use positive repetitions and timeout, and a supported cache mode.")
    if mode not in {"rules", "llm", "hybrid"} or mode == "rules" and inference != "none" or mode != "rules" and inference not in {"live", "fixture"}:
        raise ValueError("Rules mode is offline. LLM-only and hybrid modes require live or fixture inference.")
    if inference == "fixture" and fixtures is None:
        raise ValueError("Supply prerecorded responses for fixture inference.")
    if track not in {"controlled", "pipeline"} or page_numbers and track != "controlled":
        raise ValueError("Select source pages only for the controlled track.")
    if any(page < 1 for page in page_numbers):
        raise ValueError("Source page numbers must be positive.")
    if bool(section_start) != bool(section_end) or section_start and page_numbers:
        raise ValueError("Provide both section boundaries and omit --page.")
    if mode == "llm" and tasks and set(tasks) - {"classification", "metadata", "eligibility", "amendments", "documents"}:
        raise ValueError("The LLM-only baseline supports extraction tasks. Choose classification, metadata, eligibility, amendments or documents.")
    generation = generation or (Generation() if mode == "llm" else None)
    adapter = adapter or (ModelAdapter(generation) if mode == "llm" else ADAPTERS[mode]())
    manifest = dataset.load()
    entries = [entry for entry in manifest.documents if (split is None or entry.dataset_split == split)
               and (document_id is None or entry.document_id == document_id)
               and (document_type is None or entry.document_type == document_type)]
    if not entries:
        raise ValueError("No documents match these filters.")
    run_id = uuid4().hex
    result = {"run_id": run_id, "timestamp": datetime.now(timezone.utc).isoformat(), "dataset_version": manifest.dataset_version,
              "dataset_hash": digest(dataset.path.read_bytes()), "git_commit": current_commit(dataset.root),
              "mode": mode, "inference": inference, "model": MODEL if inference != "none" else None, "cache_mode": cache_mode,
              "track": track,
              "configuration": {"repetitions": repetitions, "tasks": list(tasks or ()), "split": split, "document_id": document_id,
                                "document_type": document_type, "include_draft": include_draft, "timeout_seconds": timeout,
                                "pdf_engine": pymupdf.VersionBind, "temperature": 0 if inference != "none" else None,
                                "context_tokens": (generation.context if generation else 16384) if inference != "none" else None,
                                "source_pages": sorted(set(page_numbers)), "warmups": warmups,
                                "section_start": section_start, "section_end": section_end,
                                "matcher": matcher,
                                "generation": asdict(generation) if generation and inference != "none" else None,
                                "prompt_schema_hash": fingerprint() if mode == "llm" else None,
                                "schema_version": SCHEMA_VERSION if mode == "llm" else None,
                                "eligibility_budget": asdict(Budget.configured()) if mode == "hybrid" else None,
                                "fixture_hash": digest(json.dumps(fixtures, sort_keys=True).encode()) if fixtures is not None else None,
                                "comparison_scope": "one scored repetition per document, preferring cold cache"},
              "document_count": len(entries), "documents": [],
              "limitations": ["Draft scores are exploratory. Complete reviewed scopes are required for precision.",
                              "Warm cache means a populated PDF table cache. Model residency is not controlled.",
                              "p95 requires at least 20 attempts per cache group."]}
    with TemporaryDirectory(prefix="tenderlens-evaluation-") as directory:
        root = Path(directory)
        TenderDatabase(root / "evaluation.sqlite3").initialize()
        uploads = root / "uploads"
        uploads.mkdir()
        for entry in entries:
            row = {"document_id": entry.document_id, "sha256": entry.sha256, "source_type": entry.source_type,
                   "split": entry.dataset_split, "annotation_version": entry.annotation_version, "annotation_status": entry.annotation_status,
                   "coverage": {}, "attempts": []}
            result["documents"].append(row)
            modes = ("cold", "warm") if cache_mode == "both" else (cache_mode,)
            for cache in modes:
                for repeat in range(repetitions):
                    started = perf_counter()
                    attempt = {"cache": cache, "repeat": repeat + round_offset + 1, "diagnostics": {}, "scores": {}, "status": "complete"}
                    row["attempts"].append(attempt)
                    diagnostics = attempt["diagnostics"]
                    diagnostics.update(llm_calls=0, llm_inference_seconds=0.0, model_timeouts=0)
                    score_inputs = None
                    try:
                        clock = perf_counter()
                        path, content, pages = dataset.verified_source(entry)
                        diagnostics["pdf_extraction_seconds"] = perf_counter() - clock
                        original_pages = pages
                        section = bounded_pages(pages, section_start, section_end) if section_start else ()
                        if section and track == "controlled":
                            pages = section
                        if page_numbers:
                            pages = tuple(page for page in pages if page.number in page_numbers)
                            if len(pages) != len(set(page_numbers)):
                                raise ValueError("A controlled source page does not exist.")
                        local = uploads / (entry.sha256 + path.suffix.lower())
                        if not local.exists():
                            local.write_bytes(content)
                        truth = annotations.load(dataset, entry)
                        if truth:
                            annotations.validate(truth, entry, original_pages)
                            annotation_hash = digest(truth.model_dump_json().encode())
                            if row.setdefault("annotation_hash", annotation_hash) != annotation_hash:
                                raise ValueError("Annotation changed during the evaluation.")
                            row["coverage"] = annotations.completeness(truth)
                        chosen = tuple(tasks or (truth.tasks if truth else ("classification",)))
                        if path.suffix.lower() == ".txt" and "amendments" in chosen:
                            pages = tuple(fixture_transitions(page) for page in pages)
                        tables = {}
                        if path.suffix.lower() == ".pdf" and (track == "controlled" or set(chosen) & {"eligibility", "documents"}):
                            table_dir = root / ("warm" if cache == "warm" else f"cold-{repeat}")
                            cached = TableCache(table_dir, entry.sha256)
                            with pymupdf.open(local) as pdf:
                                if cache == "warm" and repeat == 0:
                                    warmup = perf_counter()
                                    extract_tables(pdf, pages, cache=cached)
                                    diagnostics["cache_warmup_seconds"] = perf_counter() - warmup
                                clock = perf_counter()
                                tables = extract_tables(pdf, pages, cache=cached, diagnostics=diagnostics)
                                diagnostics["table_reconstruction_seconds"] = perf_counter() - clock
                            if section and track == "controlled":
                                tables = restrict_tables(tables, section)
                        client = None
                        if inference == "live":
                            import ollama
                            client = ollama.Client(host=LOCAL_HOST, timeout=timeout, trust_env=False, follow_redirects=False)
                        elif inference == "fixture":
                            client = FixtureClient(fixtures.get(entry.document_id, []))
                        if client is not None:
                            client = MeasuredClient(client, diagnostics, generation)
                        scenario = json.loads(dataset.resolve(entry.scenario_path).read_text(encoding="utf-8")) if entry.scenario_path else {}
                        if entry.scenario_path:
                            scenario_hash = digest(json.dumps(scenario, sort_keys=True).encode())
                            if row.setdefault("scenario_hash", scenario_hash) != scenario_hash:
                                raise ValueError("Scenario changed during the evaluation.")
                        diagnostics["source_pages"] = [page.number for page in pages]
                        diagnostics["source_hash"] = digest(json.dumps([[asdict(page) for page in pages], tables],
                                                                        sort_keys=True).encode())
                        score_inputs = (truth, chosen, {page.number: page.text for page in pages})
                        if warmups and repeat == 0 and cache == "warm":
                            clock = perf_counter()
                            warm = []
                            for _ in range(warmups):
                                info = dict(llm_calls=0, llm_inference_seconds=0.0, model_timeouts=0)
                                if inference == "fixture":
                                    warm_client = MeasuredClient(FixtureClient(fixtures.get(entry.document_id, [])), info, generation)
                                else:
                                    warm_client = MeasuredClient(client.client, info, generation) if client else None
                                try:
                                    adapter.predict(Context(entry, pages, tables, chosen, warm_client, scenario, info, track))
                                except Exception as error:
                                    info["error"] = type(error).__name__
                                warm.append({key: value for key, value in info.items()
                                             if key in {"llm_calls", "model_timeouts", "llm_inference_seconds", "error", "llm_baseline"}})
                            diagnostics["explicit_warmups"] = warm
                            diagnostics["explicit_warmup_seconds"] = perf_counter() - clock
                        predictions = adapter.predict(Context(entry, pages, tables, chosen, client, scenario, diagnostics, track))
                        diagnostics["pipeline_elapsed_seconds"] = perf_counter() - started
                        attempt["prediction_counts"] = {task: len(items) for task, items in predictions.items()}
                        verification = [item["attributes"]["verification_status"] for items in predictions.values()
                                        for item in items if "verification_status" in item["attributes"]]
                        attempt["verification_counts"] = {"total": len(verification), "manual_review": verification.count("manual_review")}
                        attempt["unscored_tasks"] = [task for task in chosen if not truth or task not in truth.tasks or task not in predictions]
                        for task in chosen:
                            if task in predictions:
                                reference = scoped_truth(truth.tasks[task], page_numbers) if truth and task in truth.tasks else None
                                raw_predictions = diagnostics.get("raw_normalized", {}).get(task, predictions[task])
                                final_predictions = predictions[task]
                                if section and reference and reference.scope.kind == "sections":
                                    if len(reference.scope.sections) != 1 or set(reference.scope.pages) != {page.number for page in section}:
                                        raise ValueError("Source boundaries must match one annotated section and its pages.")
                                    name = reference.scope.sections[0]
                                    raw_predictions = label_candidates(raw_predictions, section, name)
                                    final_predictions = label_candidates(final_predictions, section, name)
                                stage_result = stages.report(task, reference or TaskTruth(), raw_predictions, final_predictions, pages, tables,
                                                             include_draft=include_draft, raw_source=raw_source(mode, task, diagnostics),
                                                             matcher=matcher)
                                attempt.setdefault("stages", {})[task] = stage_result
                                diagnostics["shared_evidence_seconds"] = diagnostics.get("shared_evidence_seconds", 0) + stage_result["shared_evidence_seconds"]
                                if reference is None:
                                    attempt.setdefault("unscored_predictions", {})[task] = predictions[task]
                                else:
                                    attempt["scores"][task] = stage_result["final"]
                        statuses = [diagnostics.get("document_status"), diagnostics.get("eligibility_status"),
                                    diagnostics.get("documents", {}).get("status")]
                        if "failed" in statuses:
                            attempt["status"] = "failed"
                            attempt["error"] = "The production extractor returned a failed result. See diagnostics."
                        elif "partial" in statuses:
                            attempt["status"] = "partial"
                        failures = [error for error in diagnostics.get("llm_baseline", {}).get("failures", []) if error["exhausted"]]
                        if failures:
                            raw_count = sum(len(rows) for rows in predictions.values())
                            attempt["status"] = "partial" if raw_count else "timeout" if all(
                                error["category"] == "timeout" for error in failures) else "failed"
                    except Exception as error:
                        attempt["status"] = "timeout" if "timeout" in (type(error).__name__ + str(error)).lower() or "timed out" in str(error).lower() else "failed"
                        attempt["error"] = f"{type(error).__name__}: {error}"
                        if score_inputs and "prediction_counts" not in attempt:
                            truth, chosen, page_texts = score_inputs
                            for task in chosen:
                                if truth and task in truth.tasks and (task not in {"assessment", "readiness"} or task in scenario):
                                    attempt["scores"][task] = metrics.evaluate(
                                        task, truth.tasks[task], [], page_texts, include_draft=include_draft, matcher=matcher)
                    finally:
                        elapsed = perf_counter() - started
                        attempt["total_elapsed_seconds"] = elapsed
                        attempt["runtime_seconds"] = max(0.0, diagnostics.get("pipeline_elapsed_seconds", elapsed) -
                            sum(diagnostics.get(field, 0) for field in ("cache_warmup_seconds", "explicit_warmup_seconds",
                                                                        "raw_observation_seconds")) +
                            diagnostics.get("shared_evidence_seconds", 0))
                        if "input_tokens" in diagnostics and "output_tokens" in diagnostics:
                            diagnostics["total_tokens"] = diagnostics["input_tokens"] + diagnostics["output_tokens"]
                        if diagnostics.get("generation_seconds") and "output_tokens" in diagnostics:
                            diagnostics["generation_tokens_per_second"] = diagnostics["output_tokens"] / diagnostics["generation_seconds"]
    return summarize(result)


def raw_source(mode, task, diagnostics):
    if mode == "llm":
        return "parsed model output with normalized scoring fields"
    if task in diagnostics.get("raw_normalized", {}):
        return "observed production candidates before consolidation"
    return "earliest available normalized production output"


def scoped_truth(task, selected_pages):
    if not selected_pages:
        return task
    selected = set(selected_pages)
    # A selected-page experiment cannot attest full-document metadata or classification.
    if task.scope.kind == "document":
        return None
    candidates = [item for item in task.items if item.evidence and all(ref.page in selected for ref in item.evidence)]
    pages = sorted(selected.intersection(task.scope.pages or selected))
    if not pages:
        return None
    scope = task.scope.model_copy(update={"pages": pages})
    return task.model_copy(update={"scope": scope, "items": candidates})


def summarize(result):
    from collections import Counter
    attempts = [attempt for document in result["documents"] for attempt in document["attempts"]]
    modes = {}
    for cache in sorted({item["cache"] for item in attempts}):
        rows = [item for item in attempts if item["cache"] == cache]
        counts = Counter(row["status"] for row in rows)
        modes[cache] = {"latency_all_attempts": metrics.timings([row["runtime_seconds"] for row in rows]),
                        "counts": dict(counts), "failed_rate": metrics.ratio(counts["failed"] + counts["timeout"], len(rows), cache),
                        "partial_rate": metrics.ratio(counts["partial"], len(rows), cache)}
        flat = [row["diagnostics"].get("document", {}) | row["diagnostics"].get("eligibility", {}) |
                row["diagnostics"].get("llm_baseline", {}) |
                row["diagnostics"] for row in rows]
        for values in flat:
            if values.get("llm_calls") == 0:
                values.update(input_tokens=0, output_tokens=0, total_tokens=0)
        for field in ("pdf_extraction_seconds", "table_reconstruction_seconds", "selecting_sections_seconds",
                      "eligibility_seconds", "validating_evidence_seconds", "llm_calls", "input_tokens", "output_tokens",
                      "llm_inference_seconds", "model_timeouts", "document_pipeline_seconds", "evidence_validation_seconds",
                      "retry_count", "fallback_candidates", "table_cache_hits", "table_cache_misses", "total_tokens",
                      "generation_seconds", "prompt_evaluation_seconds", "model_load_seconds", "generation_tokens_per_second",
                      "extracting_rules_seconds", "shared_evidence_seconds"):
            modes[cache][field] = metrics.timings([entry[field] for entry in flat if isinstance(entry.get(field), (int, float))])
        modes[cache]["fallback_rate"] = metrics.ratio(sum(bool(entry.get("fallback_candidates")) for entry in flat), len(rows), cache)
        verification = [row["verification_counts"] for row in rows if "verification_counts" in row]
        modes[cache]["manual_review_rate"] = metrics.ratio(sum(row["manual_review"] for row in verification),
            sum(row["total"] for row in verification), cache + " · predictions with verification status")
    result["performance"] = modes
    scores = {}
    for document in result["documents"]:
        first = document["attempts"][0]
        for task, score in first["scores"].items():
            scores.setdefault(task, {}).setdefault(score["scope"], []).append(score)
    result["metrics"] = {}
    for task, scopes in scores.items():
        result["metrics"][task] = {}
        for scope, rows in scopes.items():
            def combined(parts):
                rows_with_value = [row for row in parts if row is not None]
                return metrics.aggregate(rows_with_value, scope)
            totals = {name: combined([row["identification"][name] for row in rows]) for name in ("precision", "recall", "f1")}
            totals["attributes"] = {field: {
                name: combined([row["attributes"].get(field, {}).get(name) for row in rows])
                for name in ("accuracy", "missing_rate", "incorrect_rate")
            } for field in sorted({field for row in rows for field in row["attributes"]})}
            for domain in ("evidence", "assessment"):
                totals[domain] = {name: combined([row[domain][name] for row in rows]) for name in rows[0][domain]}
            totals["conflict_detection_accuracy"] = combined([row["conflict_detection_accuracy"] for row in rows])
            totals["duplicates"] = combined([row["duplicates"] for row in rows])
            if task == "classification":
                totals["classification"] = metrics.classification([pair for row in rows for pair in row["classification_pairs"]], scope)
            result["metrics"][task][scope] = totals
    result["errors"] = dict(Counter(error["kind"] for document in result["documents"]
                                    for score in document["attempts"][0]["scores"].values() for error in score["errors"]))
    return result
