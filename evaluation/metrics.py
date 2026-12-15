"""Metrics whose denominators retain the reviewed evaluation scope."""

from collections import Counter

from evidence_validator import find_quote
from .matching import DATE_FIELDS, canonical, check, match, normalized, prediction_key


def ratio(numerator, denominator, scope):
    return {"numerator": numerator, "denominator": denominator, "sample_size": denominator,
            "scope": scope, "value": numerator / denominator if denominator else None}


def extraction(tp, fp, fn, scope):
    return {"tp": tp, "fp": fp, "fn": fn, "precision": ratio(tp, tp + fp, scope),
            "recall": ratio(tp, tp + fn, scope), "f1": ratio(2 * tp, 2 * tp + fp + fn, scope)}


def classification(pairs, scope="reviewed classification"):
    labels = ("tender", "corrigendum", "unrelated", "unknown", "missing")
    matrix = {label: dict.fromkeys(labels, 0) for label in labels[:-1]}
    for truth, prediction in pairs:
        matrix[truth][prediction if prediction in labels else "missing"] += 1
    by_class = {}
    for label in labels[:-1]:
        tp = matrix[label][label]
        fp = sum(row[label] for key, row in matrix.items() if key != label)
        fn = sum(matrix[label].values()) - tp
        by_class[label] = extraction(tp, fp, fn, scope)
    macros = {}
    for name in ("precision", "recall", "f1"):
        values = [item[name]["value"] for item in by_class.values() if item[name]["value"] is not None]
        macros[name] = ratio(sum(values), len(values), scope + " · defined classes")
    return {"accuracy": ratio(sum(truth == predicted for truth, predicted in pairs), len(pairs), scope),
            "per_class": by_class, "macro": macros, "confusion_matrix": matrix}


def inside(prediction, scope, use_input_scope=False):
    if scope.kind in {"document", "criteria"}:
        return True
    cites = prediction.get("citations", [])
    if not cites and use_input_scope and scope.kind == "pages" and prediction.get("input_pages"):
        return set(prediction["input_pages"]) <= set(scope.pages)
    if not cites or any(ref["page"] not in scope.pages for ref in cites):
        return False
    return scope.kind == "pages" or normalized(prediction.get("section", "")) in {normalized(value) for value in scope.sections}


ERROR_NAMES = {"numeric_value": "incorrect threshold", "numeric_upper_bound": "incorrect threshold",
               "operator": "incorrect comparison operator", "category": "incorrect category",
               "outcome": "incorrect eligibility decision", "document_type": "misclassified document",
               "unit": "wrong unit", "measurement_period": "incorrect measurement period",
               "periods": "incorrect financial period", "aggregation_method": "incorrect aggregation",
               "logical_group": "unsupported logical relationship", "scope": "historical amendment confusion"}


def evaluate(name, truth, predictions, pages, *, include_draft=False, use_input_scope=False, matcher="strict-v1"):
    complete = truth.scope.complete and truth.reviewed and truth.scope.kind != "criteria"
    scope = f"{truth.scope.kind}:{'complete reviewed coverage' if complete else 'annotated items only'}"
    eligible = [item for item in truth.items if item.state == "expected" and (item.reviewed or include_draft)]
    unresolved = [item for item in truth.items if item.state == "unresolved"]
    errors = [{"kind": "unresolved source ambiguity", "item": item.id} for item in unresolved]
    selected = [(i, p) for i, p in enumerate(predictions) if inside(p, truth.scope, use_input_scope)]
    matches = match(eligible, [p for _, p in selected], name, matcher=matcher, pages=pages)
    used = {selected[j][0] for j in matches.values()}
    stats, field_stats = Counter(), {}
    pairs, rows = [], []
    tp = len(matches)
    known = {canonical(item.canonical, name) for item in eligible}
    unknown = {canonical(item.canonical, name) for item in truth.items if item not in eligible}
    fingerprints = Counter()
    from json import dumps
    for p in predictions:
        key = prediction_key(p, name) if matcher == "semantic-v2.1" and name == "eligibility" else dumps(p, sort_keys=True, default=str)
        fingerprints[key] += 1
    for index, item in enumerate(eligible):
        candidate = selected[matches[index]][1] if index in matches else None
        if candidate is None:
            errors.append({"kind": "missing requirement", "item": item.id})
        actual = candidate.get("attributes", {}) if candidate else {}
        attrs = {}
        for field, answer in item.attributes.items():
            correct = check(answer, actual.get(field), field, item.canonical)
            if correct is None:
                continue
            nums = field_stats.setdefault(field, Counter())
            nums["total"] += 1
            nums["correct"] += int(correct)
            if not correct:
                nums["missing" if actual.get(field) is None else "incorrect"] += 1
                errors.append({"kind": ERROR_NAMES.get(field, "incorrect date role" if name == "metadata" and
                               ("date" in item.canonical or "deadline" in item.canonical or "opening" in item.canonical)
                               else "incorrect attribute"), "item": item.id, "field": field})
            if name == "metadata" and answer.state == "conflicting":
                stats["conflict_total"] += 1
                stats["conflict_correct"] += int(correct)
            if name == "metadata" and item.canonical in DATE_FIELDS:
                stats["date_role_total"] += 1
                stats["date_role_correct"] += int(correct)
            attrs[field] = {"expected": answer.model_dump(), "actual": actual.get(field), "correct": correct}
        if name == "classification":
            value = item.attributes.get("document_type")
            if value and value.state == "expected" and len(value.values) == 1:
                pairs.append([value.values[0], actual.get("document_type")])
        if name == "assessment":
            value = item.attributes.get("outcome")
            if value and value.state == "expected" and len(value.values) == 1:
                expected = value.values[0]
                predicted = actual.get("outcome")
                if expected != "met":
                    stats["qualification_total"] += 1
                    stats["false_qualification"] += int(predicted == "met")
                if expected != "not_met":
                    stats["rejection_total"] += 1
                    stats["false_rejection"] += int(predicted == "not_met")
                if expected in {"insufficient_information", "requires_review"}:
                    stats["abstention_total"] += 1
                    stats["abstention_correct"] += int(predicted in {"insufficient_information", "requires_review"})
        if item.evidence:
            stats["expected_evidence"] += 1
            citations = candidate.get("citations", []) if candidate else []
            stats["cited_items"] += bool(citations)
            stats["correct_page"] += any(ref["page"] == source.page for ref in citations for source in item.evidence)
            stats["matching_support"] += any(ref["page"] == source.page and bool(ref.get("quote")) and
                bool(find_quote(source.quote, ref["quote"]) or find_quote(ref["quote"], source.quote))
                for ref in citations for source in item.evidence)
        rows.append({"item": item.id, "canonical": item.canonical, "prediction": candidate, "attributes": attrs,
                     "expected_evidence": [reference.model_dump() for reference in item.evidence],
                     "decision": f"matched requirement identity using {matcher}" if candidate else "no unmatched candidate with this identity"})
    fp = 0
    scoped_indices = {i for i, _ in selected}
    for index, prediction in enumerate(predictions):
        identity = canonical(prediction["canonical"], name)
        if index not in used:
            if identity in known and index in scoped_indices and any(canonical(predictions[j]["canonical"], name) == identity for j in used):
                errors.append({"kind": "duplicate prediction", "prediction": index})
            if complete and index in scoped_indices and identity not in unknown:
                fp += 1
                decision = "unmatched in complete reviewed scope"
            else:
                stats["unscored_predictions"] += 1
                decision = "unscored outside complete reviewed scope"
            rows.append({"item": None, "canonical": prediction["canonical"], "prediction": prediction, "decision": decision})
        if index not in scoped_indices or (index not in used and not complete):
            continue
        refs = prediction.get("citations", [])
        grounded = []
        for cite in refs:
            stats["quotes"] += 1
            valid = bool(cite.get("quote") and find_quote(cite["quote"], pages.get(cite["page"], "")))
            grounded.append(valid)
            stats["grounded"] += valid
            if not valid:
                errors.append({"kind": "unsupported evidence", "prediction": index, "page": cite["page"]})
        if prediction.get("verified") and name in {"eligibility", "amendments", "documents"}:
            stats["verified_predictions"] += 1
            stats["unsupported_verification"] += int(not grounded or not all(grounded))
    duplicates = sum(count - 1 for count in fingerprints.values())
    counts = extraction(tp, fp, len(eligible) - tp, scope)
    if not complete:
        counts["fp"] = None
        counts["precision"] = ratio(0, 0, scope)
        counts["f1"] = ratio(0, 0, scope)
    return {
        "scope": scope, "scope_complete": complete, "draft_included": include_draft, "matcher": matcher,
        "annotations": len(truth.items), "scored_items": len(eligible), "unresolved_annotations": len(unresolved), "predictions": len(predictions),
        "unscored_predictions": stats["unscored_predictions"], "identification": counts,
        "attributes": {field: {"accuracy": ratio(n["correct"], n["total"], scope),
                               "missing_rate": ratio(n["missing"], n["total"], scope),
                               "incorrect_rate": ratio(n["incorrect"], n["total"], scope)} for field, n in field_stats.items()},
        "conflict_detection_accuracy": ratio(stats["conflict_correct"], stats["conflict_total"], scope),
        "date_role_accuracy": ratio(stats["date_role_correct"], stats["date_role_total"], scope),
        "evidence": {
            "correct_page_rate": ratio(stats["correct_page"], stats["expected_evidence"], scope),
            "quote_grounding_rate": ratio(stats["grounded"], stats["quotes"], scope),
            "annotated_quote_match_rate": ratio(stats["matching_support"], stats["expected_evidence"], scope),
            "unsupported_verification_rate": ratio(stats["unsupported_verification"], stats["verified_predictions"], scope),
            "coverage": ratio(stats["cited_items"], stats["expected_evidence"], scope),
        },
        "assessment": {
            "false_qualification": ratio(stats["false_qualification"], stats["qualification_total"], scope),
            "false_rejection": ratio(stats["false_rejection"], stats["rejection_total"], scope),
            "correct_abstention": ratio(stats["abstention_correct"], stats["abstention_total"], scope),
        },
        "duplicates": ratio(duplicates, len(predictions), "all predictions · exact duplicate records"),
        "classification_pairs": pairs, "comparisons": rows, "errors": errors,
    }


def aggregate(metrics, scope):
    valid = [item for item in metrics if item["value"] is not None]
    return {"micro": ratio(sum(item["numerator"] for item in valid), sum(item["denominator"] for item in valid), scope),
            "macro": ratio(sum(item["value"] for item in valid), len(valid), scope + " · scored documents")}


def timings(values):
    from math import ceil
    from statistics import mean, median, stdev
    ordered = sorted(values)
    return {"samples": len(values), "median": median(ordered) if ordered else None, "min": min(ordered, default=None),
            "max": max(ordered, default=None), "mean": mean(ordered) if ordered else None,
            "stdev": stdev(ordered) if len(ordered) > 1 else None,
            "p95": ordered[ceil(.95 * len(ordered)) - 1] if len(ordered) >= 20 else None}
