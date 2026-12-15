# Evaluation

TenderLens separates regression tests from extraction measurement. The comparison harness supports controlled and full-pipeline runs. Controlled runs share source input across modes. The pipeline track retains each mode's normal selection and recovery behavior. Scoring evaluates requirement identity, material attributes and evidence. The Phase 3C.7 release used semantic-v2.1 matching and material-v1 scoring.

| Historical Phase 3C.7 rules-only measurement | Result | Scope |
| --- | --- | --- |
| Synthetic structure challenge | 14/24 passing cases | Previously exposed authored cases. The preceding replay also passed 14/24. |
| IIM Lucknow document regression | 7/7 identities, 5/7 fully correct on material attributes | Reviewed qualification section used during development. |
| CUTN document regression | 5/5 identities | Scoped development document regression. A fully correct material score was unavailable. |

The releases preserve reproducible configuration and versioned fingerprints. The public checkout carries a synthetic fixture registry. Historical and held-out PDF sources, raw responses, report artifacts and review drafts are local evidence. Full historical replay depends on the original registry and registered source files. Runtime, package and model differences may affect freeze verification on other machines.

Independent held-out evaluation is pending human review and a reviewed annotation lock. These historical results apply to the stated scopes and should be interpreted as development regressions.

See the [evaluation CLI guide](../evaluation/README.md) for the metrics and CLI.
