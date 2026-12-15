# TenderLens evaluation

The evaluation CLI runs the existing Python extractors and deterministic decision engines directly. FastAPI, React and Streamlit can stay stopped. Each run creates an isolated SQLite database, upload directory and table cache. It reads the registered source bytes after a SHA-256 check and resolves annotations independently of production outputs.

## Run from PowerShell

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m evaluation.cli --help
& $py -m evaluation.cli list
& $py -m evaluation.cli coverage
& $py -m evaluation.cli validate
& $py -m evaluation.cli run --mode rules --split development --include-draft
& $py -m evaluation.cli run --mode rules --document cutn-original --task eligibility --repetitions 3 --include-draft
& $py -m evaluation.cli run --mode hybrid --inference live --document cutn-original --task eligibility --repetitions 3 --include-draft
& $py -m evaluation.cli compare evaluation/reports/RULES_RUN/report.json evaluation/reports/HYBRID_RUN/report.json
```

The rules adapter uses the production rule-only eligibility and document requirement extractors, metadata resolution, evidence validators, assessment and readiness engines. Document type in rules mode comes from a simple offline heuristic because production classification uses Ollama. For live hybrid runs, start local Ollama with `qwen2.5:7b` installed. You can exercise the same structured calls offline using `--inference fixture --fixtures replies.json`. The fixture file maps document IDs to ordered Ollama chat-response objects, each with a `message` containing `role` and `content`. Include a response for each expected call per attempt. Fixture runs measure the harness and local processing. Live and fixture reports cannot be compared to each other.

Use `--task` more than once to select multiple tasks. Use `--cache cold`, `warm` or `both` to control the PDF table cache. Warm-up populates that cache and has its own timing. Ollama's model residency follows the running service. Timings include failed and partial attempts. The p95 uses the nearest rank when at least 20 attempts exist per cache group.

Each run writes `report.json`, `comparisons.csv` and `README.md` under `evaluation/reports/<run-id>/`. Reports include source, scenario and annotation fingerprints, configuration, scoped metrics, timings and errors. Quality metrics use the first attempt per document with cold cache preferred when present. Repetitions contribute to latency. The report directory is ignored because it can contain source quotations.

## Register and review sources

```powershell
& $py -m evaluation.cli register evaluation/datasets/local/example.pdf --id example --family organization-tender-reference --type tender --source real_public_document --split validation
& $py -m evaluation.cli template example evaluation/datasets/local/example-draft.json
# Edit the draft against the original source. Remove unused task templates before publishing.
& $py -m evaluation.cli publish evaluation/datasets/local/example-draft.json
& $py -m evaluation.cli validate --document example
& $py -m evaluation.cli review example --reviewer 'Reviewer name' --task eligibility --item turnover
# Omit --item only after reviewing every included item and the specified scope.
```

Registration requires a family ID and rejects repeated hashes and families that cross splits. Keep derivatives, translations, corrigenda and alternate representations of the same procurement in one family. Family assignment and near-duplicate review require human judgment. Sources stay local. Store UTF-8 text fixtures with form feeds or `=== PAGE ===` separators. Real files stay in place. If the original CUTN PDF is missing in another checkout, use the filename and hash in the manifest to restore it, or choose `cutn-text` to exercise the qualification excerpt.

Annotation revisions are write-once. `publish` accepts drafts and `review` records an explicit attestation in a new revision. Check citations and field semantics against the source before attesting. `--include-draft` produces exploratory measurements. `expected` can list genuinely interchangeable answers, `conflicting` requires evidence of competing values, and `unresolved` records ambiguity. Use `absent` for an explicitly checked omission and `unannotated` to omit a field from scoring. `template` supplies the document identity, hash, and version. The following is one task fragment.

```json
{
  "eligibility": {
    "scope": {"kind": "pages", "pages": [9], "complete": false},
    "items": [
      {
        "id": "turnover",
        "canonical": "Maintenance turnover",
        "attributes": {
          "operator": {"state": "expected", "values": ["greater_than"]},
          "numeric_value": {"state": "expected", "values": ["INR 30 lakh"]}
        },
        "evidence": [
          {"page": 9, "quote": "with maintenance turnover of more than Rs. 30 lakh per annum during the last 3 years"}
        ]
      }
    ]
  }
}
```

The stored CUTN annotation includes exact quotations and page numbers. For assessment and readiness, pass a JSON scenario with `--scenario-path` at registration. The `assessment` and `readiness` keys hold the corresponding production engine input snapshots. See the fixed synthetic scenario in [fixtures](datasets/fixtures/synthetic-evidence.json).

## Compare and interpret results

| Measure | Calculation |
| --- | --- |
| Identification | Precision = TP/(TP+FP), recall = TP/(TP+FN), F1 = 2TP/(2TP+FP+FN). Matching is one-to-one by canonical identity with source evidence used to break ties. |
| Classification | Correct labels over labeled examples, confusion matrix, and one-vs-rest precision, recall and F1 by class. |
| Attributes and metadata | Correct, missing and incorrect values over scored annotations for each field. Conflict accuracy counts correctly detected competing values over annotated conflicts. |
| Evidence | Correct page and matching annotated quote over items with reference evidence. Grounding checks source occurrence over cited quotes. Unsupported verification counts verified predictions with missing or ungrounded references over scored verified predictions. |
| Operational | Failed, partial and fallback attempts over attempted runs, manual review over predictions carrying verification statuses, and exact excess duplicate records over predictions. |
| Assessment | Outcome accuracy from the outcome attribute. False qualification over cases expected to abstain or fail, false rejection over cases expected to qualify or abstain, and correct abstention over cases expected to abstain. |

Micro aggregation sums numerators and denominators. Macro aggregation averages defined per-document rates, or per-class rates for classification. Zero denominators produce `null`. Dates retain date-only, local time and offset-aware precision. Matching resolves decimal and INR notation while preserving strict operator and measurement-period differences. A grounded quote is a source occurrence check. Values, roles and whether the quote supports the target assertion are assessed separately.

Complete, explicitly reviewed page or section scopes permit precision within those bounds. Drafts and incomplete scopes provide annotated-item recall and attribute checks. Extra predictions outside those bounds stay unscored. The five CUTN qualifications on page 9 are an incomplete scope, and their recall measures only recovery of those five items. A prediction missing any evidence needed to place it within a page or section remains unscored there.

## Initial dataset

All 15 records are in development. The corpus contains the original CUTN PDF, its qualification text fixture, three C-DAC text fixtures, four unrelated test excerpts, four synthetic corrigendum scenarios, one eligibility regression fixture, and one synthetic assessment and readiness scenario. The original C-DAC PDF is unavailable in this workspace. Its text fixtures preserve the 9 to 22 December submission change at 15:30, the distinct bid-opening change, and historical portal references.

All annotations still require human review. Prioritize the five CUTN qualification clauses, competing CUTN deadlines and opening times, and the original C-DAC pages when available. Add independent complete examples in validation and held-out splits for general classification, extraction and decision quality estimates.

## Three-way benchmarks

The LLM-only baseline reads page text and reconstructed table rows. Its prompts request structured extraction for classification, metadata, eligibility, amendments, and required documents. It validates and normalizes the model's own candidates. It does not fill gaps from rules, annotations, or production predictions. Run rules and hybrid modes for deterministic downstream assessment and readiness.

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r evaluation/requirements.txt
& $py -m evaluation.cli run --mode llm --inference live --document cutn-original --task classification
& $py -m evaluation.cli benchmark --track controlled --document cutn-original --task eligibility --page 9 --include-draft --repetitions 3 --timeout 100 --context-tokens 8192 --output-tokens 1400 --retries 0
& $py -m evaluation.cli benchmark --track pipeline --document cdac-structure --task amendments --include-draft --cache cold --timeout 100
```

Matplotlib is optional. A benchmark with at least three measured attempts per mode and cache produces an SVG latency figure when Matplotlib is installed.

The controlled track fingerprints the shared page text, page numbers, and table rows supplied to each mode. Eligibility page selection is disabled in this track. An explicit `--page` selection creates a scoped experiment. Its gold annotations are intersected with those pages for scoring, and document-level claims are left unscored. Without `--page`, the controlled track offers all document pages. The pipeline track lets rules and hybrid apply their usual page selection and recovery. The LLM-only pipeline processes all source packets, so its inference workload can be larger.

Every completed mode and repetition is saved to a checkpoint before the next begins. Rerun the same benchmark command with `--resume path/to/checkpoint.json`. Modes rotate across repetitions. A failed measured attempt stays in the report. Resume skips completed slots, including recorded failures. Use a new benchmark to repeat them. Fixture benchmarks accept either a shared map of document IDs to replies or separate maps under the `llm` and `hybrid` keys.

Use `--warmups 1` to add one unmeasured inference warm-up in the warm document-cache track. Each live model call logs its effective generation options, prompt and schema hashes, raw reply, observed tokens, model loading, prompt evaluation and generation times. Hybrid retains production per-stage output caps and retry routing. `--output-tokens` caps each request, and `--retries` sets the LLM-only per-packet retry limit. The seed is recorded where requested. Temperature zero and a fixed seed can still produce variable outputs across local runtime conditions.

Benchmarks write `benchmark.json`, `documents.csv`, `metrics.csv`, `errors.csv`, and `README.md`. Structured replies and candidate sources stay in the ignored report directory. Raw quality scores use normalized values for comparison and keep the original replies separately. Rules and hybrid eligibility and required-document extraction expose pre-consolidation candidates. Other production tasks may expose their earliest available normalized values and separate Ollama replies. Evidence checks distinguish quote grounding, acceptance and errors against annotated attributes. Additional correct candidates count recoveries whose scored attributes agree, not identification alone. Review-scoped improvements remain undefined until the corpus has complete human-reviewed examples.

## Failure investigation

The LLM-only structured response now requires at least one source fragment ID per candidate. The IDs come from the current input packet and resolve to its original text or table rows. The verifier still checks the resolved quotation and claim against the source. A saved packet's page scope can support raw identification for a missing citation, while verified scoring still requires a valid source reference.

```powershell
& $py -m evaluation.investigation --corrected-cutn path/to/cutn-report --corrected-cdac path/to/cdac-report
```

The investigation reads the retained Phase 3B artifacts and writes a separate Markdown report, diagnostic JSON, and CUTN candidate CSV. It derives diagnostic source overlaps from the registered PDF without using those overlaps as evidence or modifying the original reports.

Phase 3C.3 added one validation PDF and three held-out PDFs to the historical local registry. The local preparation notes live under `datasets/preparation/`. The public checkout ships the synthetic fixture registry. Earlier benchmark counts describe the original development dataset. See the [public evaluation summary](../docs/evaluation.md).

For the Phase 3C.6 matcher-preserving structural metric, synthetic challenge, and sealed-dataset preflight, see the [structured accuracy and freeze guide](datasets/preparation/structured-freeze.md).

For the release benchmark replay and extraction freeze, see the [Phase 3C.7 release guide](datasets/preparation/release-freeze.md).
