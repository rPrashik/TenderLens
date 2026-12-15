"""Comparable source grounding, stage scoring and verification analysis."""

from collections import Counter
from copy import deepcopy
import re
from time import perf_counter

from evidence_validator import find_quote
from . import metrics


def grounded(candidate, sources):
    if candidate.get("invalid_source_ids"):
        return False
    refs = candidate["citations"]
    return bool(refs) and all(any(find_quote(ref.get("quote") or "", text) for text in sources.get(ref["page"], ()))
                              for ref in refs)


def verified(task, candidate, sources):
    if not grounded(candidate, sources):
        return False
    attrs = candidate["attributes"]
    if task == "classification":
        return attrs.get("document_type") not in {None, "unknown"}
    if task == "metadata":
        value = attrs.get("value")
        return isinstance(value, str) and any(find_quote(value, ref["quote"]) for ref in candidate["citations"])
    if task == "amendments":
        from corrigendum_sources import reference_context
        from evidence_validator import _check_values
        from field_normalization import canonical_field
        from schemas import DocumentChange
        if attrs.get("scope") != "operative":
            return False
        for ref in candidate["citations"]:
            for text in sources.get(ref["page"], ()):
                quote = find_quote(ref["quote"], text)
                if not quote or reference_context(text, text.index(quote)):
                    continue
                field = candidate["canonical"]
                kind = "deadline" if canonical_field(field) else attrs.get("change_type") or "other"
                change = DocumentChange(field_name=field, change_type=kind,
                                        previous_value=attrs.get("previous_value"), revised_value=attrs.get("revised_value"),
                                        evidence_quote=quote)
                cells = [part.strip() for part in quote.split("|")]
                if len(cells) == 3 and kind == "deadline" and canonical_field(cells[0]) == canonical_field(field):
                    from amendment_comparison import normalize_deadline
                    claimed = [normalize_deadline(attrs.get(key)) for key in ("previous_value", "revised_value")]
                    source = [normalize_deadline(value, day_first=True) for value in cells[1:]]
                    if None not in claimed and claimed == source and claimed[0] != claimed[1]:
                        return True
                if _check_values(change) is None:
                    return True
        return False
    if task == "documents":
        from document_requirements import canonical_keys, financial_years
        from .matching import canonical

        quote = " ".join(ref["quote"] for ref in candidate["citations"])
        key = canonical(candidate["canonical"], task)
        keys = {canonical(name, task) for name in canonical_keys(quote)}
        if key not in keys or not re.search(r"\b(?:submit|upload|furnish|enclose|attach|provide)\b", quote, re.I):
            return False
        if re.search(r"\b(?:after award|post-award|contract execution)\b", quote, re.I):
            return False
        status = attrs.get("mandatory")
        patterns = {"mandatory": r"\b(?:must|shall|required|mandatory)\b", "optional": r"\b(?:may|optional)\b",
                    "conditional": r"\b(?:if|where|unless|provided that)\b"}
        if not re.search(patterns.get(status, r"(?!)"), quote, re.I):
            return False
        if attrs.get("periods") and set(attrs["periods"]) != set(financial_years(quote)):
            return False
        alternatives = {canonical(name, task) for name in attrs.get("alternatives", [])}
        return len(alternatives) <= 1 or alternatives <= keys and bool(re.search(r"\bor\b", quote, re.I))
    # Eligibility uses the same source validator in every mode.
    return candidate["verified"]


def correct(row):
    return row is not None and row["prediction"] is not None and all(value["correct"] for value in row["attributes"].values())


def index(score):
    return {row["item"]: row for row in score["comparisons"] if row["item"] is not None}


def report(task, truth, raw, final, pages, tables, *, include_draft, raw_source=None, matcher="strict-v1"):
    started = perf_counter()
    sources = {page.number: [page.text, *tables.get(page.number, [])] for page in pages}
    texts = {page: "\n".join(blocks) for page, blocks in sources.items()}
    raw, final = deepcopy(raw), deepcopy(final)
    for candidate in raw:
        candidate["verified"] = False
    for candidate in final:
        candidate["production_verified"] = candidate["verified"]
        candidate["verified"] = verified(task, candidate, sources)
    accepted = [candidate for candidate in final if candidate["verified"]]
    unsupported = [candidate for candidate in final if not grounded(candidate, sources)]
    evidence_seconds = perf_counter() - started
    classify = lambda candidates, raw_scope=False: metrics.evaluate(
        task, truth, candidates, texts, include_draft=include_draft, use_input_scope=raw_scope, matcher=matcher)
    scoreable = lambda rows: [row for row in rows if task != "eligibility" or
                               row["attributes"].get("requirement_type", "eligibility_criterion") == "eligibility_criterion"]
    raw_score = classify(scoreable(raw), raw_scope=True)
    final_score, accepted_score = [classify(scoreable(rows)) for rows in (final, accepted)]
    raw_map, final_map, accepted_map = map(index, (raw_score, final_score, accepted_score))
    decisions = {}
    for item, row in final_map.items():
        before, after = raw_map.get(item), accepted_map.get(item)
        if after and after["prediction"]:
            label = "correct accepted" if correct(after) else "incorrect accepted"
        elif row["prediction"] or before and before["prediction"]:
            label = "correct rejected" if correct(before) or correct(row) else "incorrect caught"
        else:
            label = "missing"
        decisions[item] = label
    counts = Counter(decisions.values())
    counts["unresolved"] = final_score["unresolved_annotations"]
    unmatched_accepted = accepted_score["identification"]["fp"] or 0
    counts["incorrect accepted"] += unmatched_accepted
    scope = final_score["scope"]
    return {"raw": raw_score, "final": final_score, "verified": accepted_score, "decisions": decisions, "raw_source": raw_source,
            "shared_evidence_seconds": evidence_seconds,
            "counts": {"raw": len(raw), "parsed": len(raw), "normalized": len(final), "verified": len(accepted),
                       "manual_review": sum(not row["verified"] and grounded(row, sources) for row in final),
                       "unsupported": len(unsupported),
                       "missing": final_score["identification"]["fn"], "duplicates": raw_score["duplicates"]["numerator"],
                       "form_or_nonqualification": len(raw) - len(scoreable(raw)),
                       "incorrect_unmatched_accepted": unmatched_accepted},
            "unsupported_rate": metrics.ratio(len(unsupported), len(final), scope + " / independent source check"),
            "historical_exclusion": metrics.ratio(sum(row["attributes"].get("scope") == "historical" and not row["verified"]
                for row in final), sum(row["attributes"].get("scope") == "historical" for row in final), scope + " / predicted historical rows"),
            "incorrectly_verified": metrics.ratio(counts["incorrect accepted"], counts["correct accepted"] + counts["incorrect accepted"], scope),
            "decision_counts": dict(counts), "raw_candidates": raw, "final_candidates": final,
            "unsupported_candidates": unsupported}
