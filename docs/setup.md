# Local setup

Use Python 3.12 and Node.js 22. Install Ollama from the [official downloads page](https://ollama.com/download), start the local service, and pull the model.

```powershell
ollama pull qwen2.5:7b
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn tender_api.main:app --host 127.0.0.1 --port 8000
```

In another PowerShell terminal, run the Vite frontend. Its API proxy defaults to port 8000. Set `TENDERLENS_API_TARGET` before starting Vite when the API runs on a different local port.

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev -- --configLoader runner
```

Open `http://127.0.0.1:5173`. For a built workspace, run `npm.cmd run build -- --configLoader runner` and restart FastAPI. Then visit `http://127.0.0.1:8000`. The API reference is available at `/docs` on the FastAPI port.

Startup initializes `data/tenderlens.db` and applies migrations. PDFs are stored locally in `uploads/`. The workspace requires no cloud API keys. The in-memory job queue is cleared when the API restarts. Completed analysis is stored in SQLite.

Use an empty, disposable workspace for demonstrations. Company Profile offers **Load fictional demo** in an empty company workspace. Browser checks start an isolated API and database automatically.

## Tests

From the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
Set-Location frontend
npm.cmd ci
npm.cmd run typecheck
npm.cmd run lint
npm.cmd test -- --configLoader runner
npm.cmd run build -- --configLoader runner
npx.cmd playwright install chromium
npm.cmd run e2e
```

Set `PLAYWRIGHT_CHANNEL=msedge` in PowerShell to use a local Edge installation. Set `TENDERLENS_PYTHON` if the test server should use a different Python executable. Browser checks use an isolated database and substitute deterministic extraction responses for live Ollama calls.
