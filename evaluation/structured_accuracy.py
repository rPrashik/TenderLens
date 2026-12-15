"""Versioned material-field scoring. Identity remains with the frozen matcher."""

from collections import Counter

from evidence_validator import find_quote
from requirement_structure import ClauseReference, condition_key, equivalent_reference, parse_reference
from .matching import check
from .metrics import ratio


VERSION = "material-v1"


def supports_conditions(expected, extracted):
    """Require the annotated restrictions and reject additional distinct restrictions."""
    if not isinstance(expected, list) or not extracted:
        return False
    wanted = {condition_key(value) for value in expected}
    seen = {condition_key(value) for value in extracted}
    if not wanted or not wanted <= seen:
        return False
    return all(value in wanted or any(f" {value} " in f" {full} " for full in wanted) for value in seen)


def compare_field(answer, field, candidate, identity):
    attributes = candidate.get("attributes", {})
    actual = attributes.get(field)
    strict = check(answer, actual, field, identity)
    if strict is not False or answer.state != "expected":
        return strict, strict
    if field == "clause_reference" and attributes.get("normalized_clause_reference"):
        locator = ClauseReference.model_validate(attributes["normalized_clause_reference"])
        return strict, any(equivalent_reference(parse_reference(value), locator) for value in answer.values)
    if field == "applicability_conditions" and attributes.get("structured_conditions"):
        proposals = [condition["original"] for condition in attributes["structured_conditions"]]
        return strict, any(supports_conditions(value, proposals) for value in answer.values)
    return strict, strict


def material_score(task, identity_score, pages, *, decisions=None, expected_decisions=None):
    """Score reviewed applicable attributes and separately report support and decisions.

    In v1 expected values, confirmed absences and explicitly reviewed conflicts
    are material. Unannotated or unresolved attributes and items are unscored.
    """
    scope = identity_score["scope"]
    expected = {item.id: item for item in task.items if item.reviewed and item.state == "expected"}
    rows = []
    stats = Counter()
    for row in identity_score["comparisons"]:
        if row.get("item") not in expected:
            continue
        item = expected[row["item"]]
        candidate = row.get("prediction")
        references = candidate.get("citations", []) if candidate else []
        grounded = bool(references) and all(ref.get("quote") and find_quote(ref["quote"], pages.get(ref["page"], ""))
                                            for ref in references) and not candidate.get("invalid_source_ids")
        cited = bool(references) and all(any(ref["page"] == proof.page and ref["quote"] and
            (find_quote(ref["quote"], proof.quote) or find_quote(proof.quote, ref["quote"])) for proof in item.evidence)
            for ref in references)
        fields = {}
        for field, truth in item.attributes.items():
            if truth.state in {"unannotated", "unresolved"}:
                continue
            strict, corrected = compare_field(truth, field, candidate, item.canonical) if candidate else (False, False)
            actual = (candidate or {}).get("attributes", {}).get(field)
            recognized = (candidate or {}).get("attributes", {})
            exists = bool(candidate) and (truth.state == "absent" or actual not in (None, "", []) or
                          field == "applicability_conditions" and bool(recognized.get("structured_conditions")))
            fields[field] = {"strict": strict, "corrected": corrected, "complete": exists,
                             "expected": truth.model_dump(mode="json"), "actual": actual}
        if fields:
            stats["material_items"] += 1
            stats["strict_all"] += bool(candidate) and grounded and cited and all(v["strict"] for v in fields.values())
            stats["corrected_all"] += bool(candidate) and grounded and cited and all(v["corrected"] for v in fields.values())
        stats["identity"] += bool(candidate)
        stats["grounded"] += grounded and cited
        for field in fields.values():
            stats["fields"] += 1
            stats["complete"] += field["complete"]
            stats["strict"] += bool(field["strict"])
            stats["corrected"] += bool(field["corrected"])
        rows.append({"id": item.id, "canonical": item.canonical, "identified": bool(candidate), "grounded": grounded,
                     "evidence_aligned": cited, "fields": fields, "prediction": candidate,
                     "fully_correct": bool(fields and candidate and grounded and cited and all(v["corrected"] for v in fields.values()))})
    expected_decisions = expected_decisions or {}
    decisions = decisions or {}
    return {"version": VERSION, "matcher": identity_score.get("matcher"), "scope": scope,
            "identification": ratio(stats["identity"], len(expected), scope),
            "complete_fields": ratio(stats["complete"], stats["fields"], scope),
            "strict_fields": ratio(stats["strict"], stats["fields"], scope),
            "corrected_fields": ratio(stats["corrected"], stats["fields"], scope),
            "grounded_requirements": ratio(stats["grounded"], len(expected), scope),
            "strict_fully_correct": ratio(stats["strict_all"], stats["material_items"], scope),
            "corrected_fully_correct": ratio(stats["corrected_all"], stats["material_items"], scope),
            "decision_correctness": ratio(sum(decisions.get(key) == value for key, value in expected_decisions.items()),
                                         len(expected_decisions), scope),
            "rows": rows}
