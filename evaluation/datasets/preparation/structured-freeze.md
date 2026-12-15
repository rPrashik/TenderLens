# Phase 3C.6 structured accuracy and freeze

This phase preserves `semantic-v2.1` for identity matching and retains strict attribute results. `material-v1` examines only reviewed applicable attributes on a matched requirement. Expected values, explicitly checked absences and reviewed conflicts are material. Unannotated attributes and unresolved values are excluded. A fully correct row requires every material field and aligned, grounded evidence. An identified row can still have incomplete fields, an incorrect decision or missing evidence.

Clause references keep the original marker, optional governing section or annexure, hierarchy path, relationship role, and cited pages. A bare numeral stays unqualified when no source heading establishes its scope. Clause A.1 and Clause B.1 remain distinct. A source-backed A. 1 and Section A, Clause 1 can compare equal. Structured condition records keep original wording and a conservative normalized form. The assessor requests review when existing company-side rules cannot safely decide a location, post-registration or nested restriction.

## Reproduce the offline evaluation

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m evaluation.freeze verify
& $py -m evaluation.freeze verify --check-model
& $py -m evaluation.validation_reports.structured --output evaluation/reports/phase3c6
```

The optional model check queries local Ollama metadata only. The freeze records the digest of the saved live benchmark model. The measured Phase 3C.6 runs call no model. They use three cold and three warm rules-only attempts on the IIM and CUTN scopes and replay saved model outputs. The fictional challenge has its own version and hash. The tuning regressions live separately in the test suite.

## Before a held-out run

1. Keep the held-out PDFs and their annotation drafts outside all tuning and prediction workflows. Assign an independent reviewer to scope, annotate and verify sources without seeing model outputs.
2. Use the existing review workflow to attest exactly which items and sections the reviewer approved. Explicitly mark unresolved values and incomplete scopes. Establish complete scope coverage before permitting precision calculations.
3. Record the approved annotation revisions, source hashes, dataset split and scope fingerprints in a separate held-out lock. Record reviewer identity, attestation time, extraction and matching fingerprints, prompt hashes, model digest and measurement configuration. Verify that lock before enabling inference and again before publishing scores.
4. Keep the lock revision read-only throughout the held-out run. Preserve reports and group related sources within the same split. Treat any example used to change production behavior as evaluation-exposed in future claims.

The Phase 3C.6 preflight expects the current held-out records to remain their sealed draft revisions. It reads registration metadata and annotation files. It never opens the held-out PDFs. A later reviewed held-out lock requires its own explicitly authorized phase and must leave this freeze intact.
