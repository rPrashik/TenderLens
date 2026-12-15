# Phase 3C.7 release benchmark freeze

The release freeze preserves the extraction and evaluation source fingerprints, dependencies, prompt hashes, local model digest, measurement configuration, and derived table cache version. The 24 fictional cases are the same exposed fixtures used for Phase 3C.6. The development tests use different fictional clauses. Results from the replay are excluded from independent performance claims.

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m evaluation.freeze verify --profile release --check-model
& $py -m evaluation.freeze verify --profile release --code-only
& $py -m evaluation.validation_reports.structured --freeze evaluation/datasets/phase3c7-release-freeze.json --output evaluation/reports/phase3c7
& $py -m evaluation.validation_reports.release evaluation/reports/phase3c6/results.json evaluation/reports/phase3c7/results.json
```

The first command also checks the sealed registration and annotation versions. The model check reads local service metadata and does not run inference. The second command verifies code and benchmark settings without reading the annotation lock. A separate, later human-reviewed held-out lock can therefore attest source hashes, sections and labels without any change to the frozen extraction behavior. Follow the held-out locking procedure in [the Phase 3C.6 guide](structured-freeze.md). Verify both locks before an independent run. Do not rewrite this or the original freeze to accommodate new annotations.

The evaluator uses the existing `semantic-v2.1` matcher and `material-v1` scoring. New rules measurements do not consume model tokens. Qualification table verification uses the labeled minimum column alongside the original table row and any uniquely marked footnote. Unresolved window, revenue basis, waiver and organization constraints are kept visible for review. A waiver claim alone cannot satisfy a mandatory qualification.
