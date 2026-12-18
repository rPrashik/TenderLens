# TenderLens

**AI-powered tender intelligence, eligibility assessment and amendment tracking for bid teams.**

Bid teams must find precise requirements in lengthy tenders, match them to company evidence and keep decisions current when a corrigendum arrives. TenderLens brings the PDF, source citations, company facts, approval decisions and preparation tasks into one local workspace.

![React](https://img.shields.io/badge/React-19-149eca) ![TypeScript](https://img.shields.io/badge/TypeScript-5-3178c6) ![Python](https://img.shields.io/badge/Python-3.12-3776ab) ![FastAPI](https://img.shields.io/badge/FastAPI-API-009688) ![SQLite](https://img.shields.io/badge/SQLite-local-003b57) ![Ollama](https://img.shields.io/badge/Ollama-Qwen2.5%3A7b-333333)

![TenderLens dashboard with fictional records](docs/screenshots/dashboard-light.webp)

## What it does

- Upload and classify tenders and corrigenda. View original PDF pages, extracted text, and source citations.
- Extract eligibility criteria and check them against dated company facts. Track supporting evidence readiness separately.
- Compare amendments with registered requirements. Preview eligibility and readiness effects, approve or reject changes, and review the audit history.
- Track deadlines, missing documents, preparation tasks and local alerts.

## How it works

React and TypeScript provide the workspace, Vite builds it, and FastAPI serves the local API. PyMuPDF reads PDFs, SQLite stores workflow records, and Ollama runs Qwen2.5:7b locally.

```mermaid
flowchart LR
    UI[React workspace] --> API[FastAPI]
    API --> DB[(SQLite)]
    API --> PDF[Local PDFs and PyMuPDF]
    API --> Engine[Extraction and verification]
    PDF --> Engine
    Engine <--> Model[Local Ollama]
    Engine --> DB
```

```mermaid
flowchart LR
    PDF[Upload and classify PDF] --> Extract[Rules and local AI propose candidates]
    Extract --> Verify[Validate values and page evidence]
    Verify --> Assess[Compare with dated company facts]
    Verify --> Review[Review corrigendum and preview impact]
    Review --> Approve[Approve or reject]
    Approve --> History[Audit history and reassessment]
```

Deterministic rules parse tender structures, verify quotations and values, and calculate supported qualification outcomes. Local AI proposes structured candidates for supported extraction workflows. The verifier checks cited pages and whether the cited material supports the extracted claim. Ambiguous findings need review. Applying an amendment requires an explicit human decision.

See the [architecture](docs/architecture.md) for the extraction, evidence and amendment workflows.

## Run locally on Windows

Install Python 3.12, Node.js 22, and [Ollama](https://ollama.com/download). In PowerShell from the repository root, install the local model and start the API.

```powershell
ollama pull qwen2.5:7b
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn tender_api.main:app --host 127.0.0.1 --port 8000
```

In a second terminal from the repository root, start the frontend.

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev -- --configLoader runner
```

Open `http://127.0.0.1:5173`. To serve the built frontend from FastAPI, run `npm.cmd run build -- --configLoader runner` in `frontend`, then restart the API and open `http://127.0.0.1:8000`. See the [setup guide](docs/setup.md) for test commands, local storage and demo data.

## Workspace preview

- [Dashboard in dark mode](docs/screenshots/dashboard-dark.webp)
- [Document analysis](docs/screenshots/document-analysis.webp) and [eligibility extraction](docs/screenshots/eligibility-extraction.webp)
- [Company profile](docs/screenshots/company-profile.webp) and [eligibility assessment](docs/screenshots/eligibility-assessment.webp)
- [Amendment impact](docs/screenshots/amendment-impact.webp) and [document readiness](docs/screenshots/document-readiness.webp)
- [Mobile watchlist](docs/screenshots/mobile-watchlist.webp)

## Testing and evaluation

For a hosted portfolio demo, see the [Vercel Hobby setup](docs/vercel.md). It serves the React workspace with fictional records and optional server-side Groq sample analysis. The local setup above supports private documents and approval workflows.

The regression suite covers PDF ingestion, eligibility, evidence, amendment transactions, persistence and browser workflows. The Playwright suite uses isolated fixtures and a deterministic substitute for Ollama responses. Run the suites using the [test commands](docs/setup.md#tests).

The historical Phase 3C.7 rules-only replay passed **14 of 24** previously exposed synthetic structure cases. Two separate document regressions measured specific reviewed sections. Independent held-out evaluation is pending reviewer approval and a reviewed annotation lock. See [evaluation methodology and results](docs/evaluation.md).

## Limitations and future work

Scanned or poorly structured PDFs can require text recovery and manual review. Unsupported qualification rules, missing dates and incomplete evidence need human judgment. Analysis requires a reachable local model and depends on available hardware. Future work includes independent held-out validation, broader OCR support, and more qualification rules for complex conditions.
