"""Measure the structural changes without additional Ollama inference."""

import argparse
import csv
import json
from pathlib import Path
from time import perf_counter

from eligibility import Draft, extract_eligibility, verify as verify_evidence
from evaluation import annotations, metrics, runner, stages
from evaluation.dataset import Dataset
from evaluation.freeze import DEFAULT, SOURCE, verify as verify_freeze
from evaluation.schemas import Evidence, Item, Scope, TaskTruth, Truth
from evaluation.section_scope import bounded_pages
from evaluation.structured_accuracy import material_score
from pdf_ingestion import ExtractedPage
from .iim import read


MATCHER = "semantic-v2.1"
FIELDS = ("canonical_identity", "category", "subject", "operator", "numeric_value", "text_value", "unit", "currency",
          "measurement_period", "aggregation_method", "mandatory_status", "applicability_conditions", "exemptions",
          "logical_group", "qualification_relation", "clause_reference", "source_pages", "evidence_quotation")
BOUNDS = ("3:A. ELIGIBILITY CRITERIA:", "4:C. SELECTION PROCESS:-")
ORIGINAL_IIM = Path("evaluation/reports/phase3c5-frozen-controlled/4d4d744d807f491abcb306adebe2353b")
ORIGINAL_CUTN = Path("evaluation/reports/phase3c1-cutn-final/69445f29c1e84644bc0885ef7acba2c6")


def challenge():
    results = []
    fixture = json.loads(SOURCE.read_bytes())
    for case in fixture["cases"]:
        started = perf_counter()
        pages = tuple(ExtractedPage(index, text, False) for index, text in enumerate(case["pages"], 1))
        texts = {page.number: page.text for page in pages}
        expected = TaskTruth(scope=Scope(kind="document", complete=True), reviewed=True,
            items=[Item(id=f"gold-{index}", canonical=name, reviewed=True,
                        attributes={field: Truth(state="expected", values=[value]) for field, value in fields.items()},
                        evidence=[Evidence(page=number, quote=texts[number].strip())])
                   for index, (name, number, fields) in enumerate(case["expected"], 1)])
        extraction = extract_eligibility(pages, rules_only=True, tables={int(number): rows for number, rows in case.get("tables", {}).items()})
        predictions = [runner.prediction(item.criterion_name, item.model_dump(mode="json"),
                                        [ref.model_dump() for ref in item.evidence_quotes],
                                        verified=item.verification_status == "verified")
                       for item in extraction.criteria if item.requirement_type == "eligibility_criterion"]
        unsupported = case.get("unsupported_draft")
        withheld = None if not unsupported else verify_evidence(Draft.model_validate(unsupported), pages, 1).verification_status == "manual_review"
        scored = metrics.evaluate("eligibility", expected, predictions, texts, matcher=MATCHER)
        material = material_score(expected, scored, texts)
        verified = metrics.evaluate("eligibility", expected, [row for row in predictions if row["verified"]], texts, matcher=MATCHER)
        identity = scored["identification"]
        if expected.items:
            passed = (identity["tp"] == len(expected.items) and identity["fp"] == 0
                      and material["corrected_fully_correct"]["numerator"] == len(expected.items))
        else:
            passed = identity["fp"] == 0
        if withheld is not None:
            passed = passed and withheld
        results.append({"case": case["id"], "passed": passed, "seconds": perf_counter() - started,
                        "source_pages": texts, "expected": expected.model_dump(), "predictions": predictions,
                        "identity": identity, "material": material, "unsupported_evidence_withheld": withheld,
                        "verified_false_accepts": verified["identification"]["fp"],
                        "matched_but_not_verified": identity["tp"] - verified["identification"]["tp"]})
    return results


def audit_rows(material):
    rows = []
    for item in material["rows"]:
        candidate = item["prediction"] or {}
        attributes = candidate.get("attributes", {})
        for field in FIELDS:
            comparison = item["fields"].get(field)
            if field == "canonical_identity":
                status = "identified" if item["identified"] else "missing from extraction"
            elif field in {"source_pages", "evidence_quotation"}:
                status = "grounded and aligned" if item["grounded"] and item["evidence_aligned"] else "missing or unaligned evidence"
            elif comparison is None:
                status = "unannotated or not applicable"
            elif comparison["strict"]:
                status = "correct"
            elif comparison["corrected"]:
                status = "equivalent format or source-backed normalized representation"
            elif not comparison["complete"]:
                status = "missing from extraction"
            else:
                status = "different or only partially normalized"
            rows.append({"item": item["id"], "requirement": item["canonical"], "field": field, "finding": status,
                         "expected": comparison["expected"] if comparison else None,
                         "actual": comparison["actual"] if comparison else attributes.get(field),
                         "evidence": candidate.get("citations", [])})
    return rows


def measurements(dataset):
    output = {}
    for identifier, archived in (("iim-lucknow-amc", ORIGINAL_IIM), ("cutn-original", ORIGINAL_CUTN)):
        entry = dataset.document(identifier)
        truth = annotations.load(dataset, entry).tasks["eligibility"]
        _, _, source = dataset.verified_source(entry)
        is_iim = identifier.startswith("iim-")
        pages = (bounded_pages(source, *BOUNDS) if is_iim else tuple(page for page in source if page.number == 9))
        texts = {page.number: page.text for page in pages}
        archived_runs = read(archived)["runs"]
        previous = {}
        for mode, saved in archived_runs.items():
            result = saved["documents"][0]["attempts"][0]["stages"]["eligibility"]
            score = result["final"]
            gold = truth if is_iim else runner.scoped_truth(truth, [9])
            previous[mode] = {"identification": score["identification"], "material": material_score(gold, score, texts),
                              "original_fully_correct": result["decision_counts"].get("correct accepted", 0),
                              "performance": saved["performance"]}
        configuration = {"section_start": BOUNDS[0], "section_end": BOUNDS[1]} if is_iim else {"page_numbers": [9]}
        current = runner.run(dataset, mode="rules", document_id=identifier, tasks=["eligibility"],
                             include_draft=not is_iim, track="controlled", repetitions=3, matcher=MATCHER, **configuration)
        result = current["documents"][0]["attempts"][0]["stages"]["eligibility"]
        current_score = result["final"]
        scope = truth if is_iim else runner.scoped_truth(truth, [9])
        current_material = material_score(scope, current_score, texts)
        output[identifier] = {"annotation_version": entry.annotation_version, "archived": previous,
            "current": {"stages": result, "material": current_material, "performance": current["performance"]}}
        if is_iim:
            output[identifier]["current"]["attribute_audit"] = audit_rows(current_material)
    return output


def markdown(report):
    def fraction(metric):
        return f"{metric['numerator']}/{metric['denominator']}" if metric["value"] is not None else "N/A"
    measures = report["real_documents"]
    synthetic = report["synthetic"]
    lines = ["# Phase 3C.6 structured accuracy and benchmark freeze", "",
             "This report separates deterministic measurements from archived live inference. IIM Lucknow is tuning-exposed "
             "validation and CUTN has draft annotations. The held-out sources remained sealed.", "",
             "## IIM attribute audit and deterministic regression", "",
             "| Run | Identity | Strict applicable attributes | Normalized material attributes | Strict full structure | Material full structure |",
             "|---|---:|---:|---:|---:|---:|"]
    iim = measures["iim-lucknow-amc"]
    rows = [(f"Archived {mode}", values["material"]) for mode, values in iim["archived"].items()]
    rows.append(("New rules-only", iim["current"]["material"]))
    for label, row in rows:
        lines.append("| " + " | ".join([label, *(fraction(row[key]) for key in ("identification", "strict_fields",
                        "corrected_fields", "strict_fully_correct", "corrected_fully_correct"))]) + " |")
    lines += ["", "The [attribute matrix](attribute-matrix.csv) includes original and re-extracted rows. "
              "Material scoring excludes unreviewed and inapplicable fields. It requires identity, all reviewed applicable "
              "fields and aligned grounded evidence. No eligibility-decision labels were inferred for these PDF benchmarks.",
              "", "## Offline measurements", "",
              "| Source | Draft or reviewed identity | Verified matches | Cold median seconds | Warm median seconds | Tokens |",
              "|---|---:|---:|---:|---:|---:|"]
    for name, data in measures.items():
        current = data["current"]
        ids = current["stages"]["final"]["identification"]
        cold, warm = (current["performance"][cache]["latency_all_attempts"]["median"] for cache in ("cold", "warm"))
        lines.append(f"| {name} | {ids['tp']}/{ids['recall']['denominator']} | {current['stages']['verified']['identification']['tp']} "
                     f"| {cold:.3f} | {warm:.3f} | 0 |")
    lines += ["", "CUTN stays in draft scope, so its reviewed material metrics are undefined. Archived live timings and token "
              "counts are retained in the JSON. No new model inference was used.",
              "", "## Frozen synthetic challenge", "",
              f"Passed {sum(case['passed'] for case in synthetic)}/{len(synthetic)} fictional cases.",
              f"Verified unmatched candidates {sum(case['verified_false_accepts'] or 0 for case in synthetic)}. "
              f"Identification matches withheld by verification {sum(case['matched_but_not_verified'] for case in synthetic)}. "
              "Withholding an identity match does not establish a false rejection because its attributes may be wrong.",
              "", "| Case | Result | TP / FP / FN | Applicable material fields correct |",
              "|---|---|---|---|"]
    for case in synthetic:
        identity = case["identity"]
        lines.append(f"| {case['case']} | {'pass' if case['passed'] else 'fail'} | "
                     f"{identity['tp']} / {identity['fp']} / {identity['fn']} | "
                     f"{fraction(case['material']['corrected_fields'])} |")
    lines += ["", "Challenge failures are retained without tuning after this evaluation. Synthetic results are not public-tender "
              "accuracy estimates. Unsupported quotations, unresolved conditions, operator boundaries and incomplete assessment "
              "have independent tuning-side regressions.", ""]
    return "\n".join(lines)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, default=Path("evaluation/reports/phase3c6"))
    cli.add_argument("--freeze", type=Path, default=DEFAULT)
    args = cli.parse_args()
    dataset = Dataset()
    freeze = json.loads(args.freeze.read_bytes())
    if changed := verify_freeze(freeze, dataset):
        cli.error("Freeze mismatch: " + ", ".join(changed))
    results = {"real_documents": measurements(dataset), "synthetic": challenge()}
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    iim = results["real_documents"]["iim-lucknow-amc"]
    rows = [row | {"run": mode} for mode, saved in iim["archived"].items() for row in audit_rows(saved["material"])]
    rows.extend(row | {"run": "reextracted rules"} for row in iim["current"]["attribute_audit"])
    with (args.output / "attribute-matrix.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value
                             for key, value in row.items()})
    (args.output / "README.md").write_text(markdown(results), encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()
