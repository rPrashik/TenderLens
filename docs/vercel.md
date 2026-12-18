# Vercel Hobby demo

TenderLens has two entry points. `tender_api.main:app` serves the local workspace with SQLite, Ollama, uploads and amendment decisions. `cloud.main:app` serves the same React build and an isolated fictional workspace on Vercel.

## Dashboard settings

In Vercel, select **Add New → Project → Import** and choose `rPrashik/TenderLens` under a Hobby account. The deployment commit must be on the branch you select. Use these settings.

| Setting | Value |
| --- | --- |
| Root Directory | Repository root, `.` |
| Framework Preset | FastAPI |
| Node.js Version | 22.x |
| Python Version | 3.12, selected by `pyproject.toml` |
| Install Command | Platform default |
| Build Command | `npm --prefix frontend ci && npm --prefix frontend run build`, supplied by `vercel.json` |
| Output Directory | Platform default for FastAPI. The function serves `frontend/dist`. |
| Production Branch | `main` after reviewing and merging the deployment changes |
| Fluid Compute | Enabled |
| Storage and integrations | None |

Use Hobby for a personal, non-commercial demonstration and review [the current plan terms](https://vercel.com/docs/plans/hobby). Once Git is connected, pushes may trigger builds. Import or deploy only when ready. For the first preview, leave both AI variables unset.

| Server environment variable | Required | Purpose |
| --- | --- | --- |
| `GROQ_API_KEY` | Optional | Enables live analysis of the single built-in fictional sample. Add it to the desired Vercel environment as a sensitive variable. |
| `GROQ_MODEL` | Optional | Overrides `openai/gpt-oss-20b`. Use a Groq model with JSON mode. |

The equivalent localhost workspace uses Ollama and needs no Groq configuration. Put the Groq key only in function environment variables. The frontend receives the provider’s availability and verified sample fields.

## Storage and execution

The demo seeds a small SQLite database and generates its sample PDFs in an OS temporary directory at function startup. The database is query-only after initialization. The API exposes read routes and a separate sample analysis endpoint. This avoids storing user documents, maintaining visitor accounts, or relying on a warm function for persistence. The tour and theme preferences are stored in each visitor’s browser.

Visitors can inspect the dashboard, sample PDFs, registered tender, eligibility and assessment results, readiness, a pending amendment preview and checklist. Live Groq results are checked against the bundled text and returned to the initiating browser. The cloud demo has no persistent personal workspace. Uploading, editing, running arbitrary extracts, marking tasks complete and approving amendments require localhost. Keep the optional key unset if the public Groq quota should stay unused. Public traffic can otherwise consume the provider’s request allowance.

The function cap is 30 seconds. The optional Groq request is synchronous with bounded connect and read timeouts. Rate limits appear as HTTP 429. The app also supports a saved sample when the provider is disabled or unavailable. Cloud Python uses the smaller runtime dependency set in `pyproject.toml`. The Vercel ignore and bundle rules exclude local documents, evaluation artifacts, development files and Streamlit. See [FastAPI on Vercel](https://vercel.com/docs/frameworks/backend/fastapi) and [Vercel Function limits](https://vercel.com/docs/functions/limitations).

## Preview checks

After creating the preview, load `/`, refresh `/watchlist`, open `/analyze/1` and click a source-page link. Check that `/api/health` reports `demo: true`, `/api/tenders` shows a fictional record and a POST to `/api/documents` receives HTTP 403. Walk through all six onboarding steps and restart the tour in Help Center. Confirm the build logs select `cloud.main:app` and the cloud Python dependencies.

To exercise the same entry point on Windows after building the React frontend, run this from the repository root.

```powershell
.\.venv\Scripts\python.exe -m uvicorn cloud.main:app --host 127.0.0.1 --port 8001
```

This port serves the fictional demo. The normal localhost workspace uses port 8000.
