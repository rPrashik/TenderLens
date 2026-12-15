"""Compare the frozen Phase 3C.6 and release challenge results without inference."""

import argparse
import csv
import json
from pathlib import Path


GROUPS = {
    "Financial aggregation": {"independent-financial", "average-vs-annual", "strict-bound", "historical-cutoff", "contradictory-thresholds"},
    "Tables and forms": {"table-derived", "declaration-form-only", "continued-numbered-clause", "proof-not-possession"},
    "Waivers and alternatives": {"conditional-waiver", "alternative-certs", "both-certs"},
    "Post-award timing": {"post-award-facility", "ongoing-work-excluded"},
    "Experience and scope": {"nested-clients", "distinct-service-categories", "company-age-not-relevant", "office-geography", "service-center-geography"},
    "Negative compliance": {"negative-compliance", "negative-disclosure"},
    "Evidence and identity": {"missing-evidence", "registration-pair", "repeated-clause-labels"},
}


def compare(before, after):
    old, new = before["synthetic"], after["synthetic"]
    if len(old) != len(new) or any(
        (x["case"], x["source_pages"], x["expected"]) != (y["case"], y["source_pages"], y["expected"])
        for x, y in zip(old, new)
    ):
        raise ValueError("The replay changed a frozen case, source or scoring expectation.")
    output = []
    for prior, current in zip(old, new):
        group = next(name for name, members in GROUPS.items() if prior["case"] in members)
        output.append({"case": prior["case"], "category": group, "original_pass": prior["passed"],
                       "release_pass": current["passed"], "verified_unmatched_original": prior["verified_false_accepts"],
                       "verified_unmatched_release": current["verified_false_accepts"],
                       "identification_withheld_original": prior["matched_but_not_verified"],
                       "identification_withheld_release": current["matched_but_not_verified"],
                       "unsupported_proposal_withheld": current["unsupported_evidence_withheld"]})
    return output


def report(before, after, directory):
    rows = compare(before, after)
    old_count = sum(row["original_pass"] for row in rows)
    new_count = sum(row["release_pass"] for row in rows)
    gains = [row["case"] for row in rows if row["release_pass"] and not row["original_pass"]]
    regressions = [row["case"] for row in rows if row["original_pass"] and not row["release_pass"]]
    failed = [row["case"] for row in rows if not row["release_pass"]]
    lines = ["# TenderLens Phase 3C.7 release benchmark", "",
             f"The preserved, previously exposed challenge went from **{old_count}/{len(rows)}** to **{new_count}/{len(rows)}**. "
             "This is a replay using the release freeze. It does not estimate independent held-out performance.", "",
             f"- Newly passing — {', '.join(gains) or 'none'}.",
             f"- Regressions — {', '.join(regressions) or 'none'}.",
             f"- Remaining failures — {', '.join(failed) or 'none'}.",
             f"- Verified unmatched candidates — {sum(row['verified_unmatched_original'] or 0 for row in rows)} → "
             f"{sum(row['verified_unmatched_release'] or 0 for row in rows)}. An unmatched candidate is an evaluator "
             "disagreement and needs case review before inferring a company-side false approval.",
             f"- Matched identities withheld by verification — {sum(row['identification_withheld_original'] for row in rows)} → "
             f"{sum(row['identification_withheld_release'] for row in rows)}. The explicitly unsupported proposal "
             f"was {'withheld' if any(row['unsupported_proposal_withheld'] for row in rows) else 'not withheld'}.",
             "", "| Category | Original | Release |", "|---|---:|---:|"]
    for name, cases in GROUPS.items():
        subset = [row for row in rows if row["case"] in cases]
        lines.append(f"| {name} | {sum(row['original_pass'] for row in subset)}/{len(subset)} | "
                     f"{sum(row['release_pass'] for row in subset)}/{len(subset)} |")
    lines += ["", "## Relevant document regressions", "",
              "| Document | Identity | Verified matches | Fully correct material | Cold median seconds | Warm median seconds |",
              "|---|---|---|---|---|---|"]
    for key in before["real_documents"]:
        cells = []
        for version in (before, after):
            current = version["real_documents"][key]["current"]
            match = current["stages"]["final"]["identification"]
            full = current["material"]["corrected_fully_correct"]
            cells.append([f"{match['tp']}/{match['recall']['denominator']}",
                          current["stages"]["verified"]["identification"]["tp"],
                          f"{full['numerator']}/{full['denominator']}" if full["denominator"] else "N/A",
                          *(f"{current['performance'][cache]['latency_all_attempts']['median']:.3f}" for cache in ("cold", "warm"))])
        lines.append("| " + " | ".join([key, *(f"{left} → {right}" for left, right in zip(*cells))]) + " |")
    lines += ["", "Both document runs are rules-only and consumed zero model tokens. Scores retain semantic-v2.1 and material-v1. "
              "The original predictions, test oracle and approved annotation revisions were preserved.", "",
              "[Case-level outcomes](release-case-deltas.csv) · [Release measurements](README.md) · [Structured measurements](results.json)", ""]
    (directory / "release-comparison.md").write_text("\n".join(lines), encoding="utf-8")
    with (directory / "release-case-deltas.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("before", type=Path)
    cli.add_argument("after", type=Path)
    args = cli.parse_args()
    report(json.loads(args.before.read_bytes()), json.loads(args.after.read_bytes()), args.after.parent)


if __name__ == "__main__":
    main()
