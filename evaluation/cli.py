"""Offline TenderLens evaluation. Use --help for local dataset and run commands."""

import argparse
import json
from pathlib import Path
import sys

from . import annotations, benchmark, reporting, runner
from .dataset import Dataset, DEFAULT, ROOT, atomic_json
from .llm_baseline import Generation
from .schemas import Annotation, TASKS


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--manifest", type=Path, default=DEFAULT)
    cli.add_argument("--root", type=Path, default=ROOT, help="Workspace root for local sources")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    commands.add_parser("coverage")
    validation = commands.add_parser("validate")
    validation.add_argument("--document")
    register = commands.add_parser("register")
    register.add_argument("path", type=Path)
    register.add_argument("--id", required=True)
    register.add_argument("--family", required=True)
    register.add_argument("--type", required=True, choices=["tender", "corrigendum", "unrelated", "unknown"])
    register.add_argument("--source", required=True, choices=["real_public_document", "synthetic_fixture", "unrelated_document"])
    register.add_argument("--split", default="development", choices=["development", "validation", "held_out_test"])
    register.add_argument("--source-url")
    register.add_argument("--organization")
    register.add_argument("--language", default="en")
    register.add_argument("--complexity", default="unknown", choices=["low", "medium", "high", "unknown"])
    register.add_argument("--scenario-path")
    register.add_argument("--notes", default="")
    template = commands.add_parser("template")
    template.add_argument("document")
    template.add_argument("output", type=Path)
    commands.add_parser("publish").add_argument("path", type=Path)
    review = commands.add_parser("review")
    review.add_argument("document")
    review.add_argument("--reviewer", required=True)
    review.add_argument("--task", choices=TASKS)
    review.add_argument("--item", action="append", default=[])
    execute = commands.add_parser("run", help="Run one extraction mode")
    execute.add_argument("--mode", default="rules", choices=["rules", "llm", "hybrid"])
    compare_modes = commands.add_parser("benchmark", help="Run rotating, resumable comparisons")
    compare_modes.add_argument("--modes", default="rules,llm,hybrid")
    compare_modes.add_argument("--resume", type=Path, help="Checkpoint JSON or its parent directory")
    for target, track in ((execute, "pipeline"), (compare_modes, "controlled")):
        target.add_argument("--inference", default="none" if target is execute else "live",
                            choices=["none", "live", "fixture"] if target is execute else ["live", "fixture"])
        target.add_argument("--fixtures", type=Path, help="JSON map of document IDs to prerecorded Ollama replies")
        target.add_argument("--document")
        target.add_argument("--split", choices=["development", "validation", "held_out_test"])
        target.add_argument("--type", choices=["tender", "corrigendum", "unrelated", "unknown"])
        target.add_argument("--task", action="append", choices=TASKS)
        target.add_argument("--track", choices=["controlled", "pipeline"], default=track)
        target.add_argument("--page", action="append", type=int, default=[], help="Source page for a scoped controlled experiment")
        target.add_argument("--section-start", help="Inclusive PAGE:HEADING for a source-backed scoring section")
        target.add_argument("--section-end", help="Exclusive PAGE:HEADING for a source-backed scoring section")
        target.add_argument("--matcher", choices=["strict-v1", "semantic-v2", "semantic-v2.1"], default="strict-v1")
        target.add_argument("--repetitions", type=int, default=1)
        target.add_argument("--cache", choices=["cold", "warm", "both"], default="both")
        target.add_argument("--warmups", type=int, default=0, help="Unmeasured inference warm-ups for the warm document cache")
        target.add_argument("--timeout", type=float, default=60)
        target.add_argument("--context-tokens", type=int)
        target.add_argument("--output-tokens", type=int)
        target.add_argument("--seed", type=int)
        target.add_argument("--retries", type=int, help="LLM-only retry limit per packet")
        target.add_argument("--include-draft", action="store_true", help="Exploratory only")
        target.add_argument("--output", type=Path, default=ROOT / "evaluation" / "reports")
    compare = commands.add_parser("compare")
    compare.add_argument("left", type=Path)
    compare.add_argument("right", type=Path)
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    dataset = Dataset(args.manifest, args.root)
    try:
        if args.command == "register":
            result = dataset.register(args.path, args.id, tender_family=args.family, document_type=args.type,
                                      source_type=args.source, dataset_split=args.split, source_url=args.source_url,
                                      organization=args.organization, language=args.language, document_complexity=args.complexity,
                                      scenario_path=args.scenario_path, notes=args.notes).model_dump()
        elif args.command == "list":
            result = dataset.load().model_dump()
        elif args.command in {"validate", "coverage"}:
            result, errors = {}, []
            entries = [dataset.document(args.document)] if getattr(args, "document", None) else dataset.load().documents
            for entry in entries:
                try:
                    annotation = annotations.load(dataset, entry)
                    if args.command == "validate":
                        _, _, pages = dataset.verified_source(entry)
                        if annotation:
                            annotations.validate(annotation, entry, pages)
                    result[entry.document_id] = {"status": entry.annotation_status, "split": entry.dataset_split,
                                                "tasks": annotations.completeness(annotation)}
                except (OSError, ValueError) as error:
                    errors.append(f"{entry.document_id}: {error}")
            if errors:
                raise ValueError("\n".join(errors))
        elif args.command == "template":
            atomic_json(args.output, annotations.template(dataset.document(args.document)))
            result = {"template": str(args.output)}
        elif args.command == "publish":
            annotation = Annotation.model_validate_json(args.path.read_bytes())
            if annotation.status != "draft" or annotation.reviewer or annotation.reviewed_at or any(
                    task.reviewed or any(item.reviewed for item in task.items) for task in annotation.tasks.values()):
                raise ValueError("Publish drafts only. Use review to attest annotations.")
            result = {"annotation": str(annotations.publish(dataset, annotation))}
        elif args.command == "review":
            result = {"annotation": str(annotations.review(dataset, args.document, args.reviewer, args.task, args.item))}
        elif args.command in {"run", "benchmark"}:
            fixtures = json.loads(args.fixtures.read_text(encoding="utf-8")) if args.fixtures else None
            params = {key: value for key, value in {"context": args.context_tokens, "output": args.output_tokens,
                      "seed": args.seed, "retries": args.retries}.items() if value is not None}
            generation = Generation(**params) if params else None
            settings = dict(inference=args.inference, fixtures=fixtures, split=args.split, document_id=args.document,
                            document_type=args.type, tasks=args.task, repetitions=args.repetitions, cache_mode=args.cache,
                            include_draft=args.include_draft, timeout=args.timeout, track=args.track, page_numbers=args.page,
                            generation=generation, warmups=args.warmups)
            if args.section_start or args.section_end:
                settings.update(section_start=args.section_start, section_end=args.section_end)
            if args.matcher != "strict-v1":
                settings["matcher"] = args.matcher
            if args.command == "run":
                run = runner.run(dataset, mode=args.mode, **settings)
                run["hardware"] = benchmark.hardware()
                if args.inference == "live":
                    run["model_details"] = benchmark.local_model(args.timeout)
                result = {"report": str(reporting.write(run, args.output)), "documents": run["document_count"], "performance": run["performance"]}
            else:
                report, directory = benchmark.benchmark(dataset, args.output, modes=tuple(mode.strip() for mode in args.modes.split(",")),
                                                        resume=args.resume, **settings)
                reporting.write_benchmark(report, directory)
                result = {"report": str(directory), "modes": list(report["runs"]), "contribution": report["contribution"]}
        else:
            result = reporting.compare(json.loads(args.left.read_text(encoding="utf-8")), json.loads(args.right.read_text(encoding="utf-8")))
        print(json.dumps(result, indent=2, ensure_ascii=True))
        return 0
    except (OSError, ValueError) as error:
        print(f"Evaluation error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
