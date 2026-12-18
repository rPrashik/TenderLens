"""FastAPI entry point for the public Vercel workspace."""

from contextlib import asynccontextmanager, contextmanager
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict

from cloud.groq import DEFAULT_MODEL, analyze_sample
from cloud.sample import build_workspace
from database import TenderDatabase
from tender_api import assessments, company, documents, eligibility, impact, readiness, workspace
from tender_api.main import FrontendFiles, create_app as create_local_app
from tender_api.services import ROOT, Services


class DemoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DemoDatabase(TenderDatabase):
    @contextmanager
    def connect(self, *, write=False):
        with super().connect() as connection:
            connection.execute("PRAGMA query_only = ON")
            yield connection


@asynccontextmanager
async def lifespan(app):
    with TemporaryDirectory(prefix="tenderlens-fictional-") as directory:
        database, uploads = build_workspace(Path(directory))
        app.state.services = Services(DemoDatabase(database.path), uploads, jobs=None)
        yield


def create_demo_app(frontend: Path = ROOT / "frontend" / "dist"):
    local = create_local_app()
    app = FastAPI(title="TenderLens Fictional Demo", lifespan=lifespan,
                  exception_handlers=local.exception_handlers)

    @app.middleware("http")
    async def protect_workspace(request: Request, call_next):
        path = request.url.path
        if (path == "/api" or path.startswith("/api/")) and request.method not in {"GET", "HEAD", "OPTIONS"}:
            if request.method != "POST" or path != "/api/demo/analyze":
                return JSONResponse({"detail": "The hosted fictional workspace is read-only. Use localhost to change records."},
                                    status_code=403)
            if request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "Open TenderLens to run the sample analysis."}, status_code=403)
        response = await call_next(request)
        if path == "/api" or path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/health")
    def health():
        enabled = bool(os.getenv("GROQ_API_KEY", "").strip())
        return {"demo": True, "available": enabled, "model_ready": enabled,
                "model": os.getenv("GROQ_MODEL", "").strip() or DEFAULT_MODEL}

    @app.post("/api/demo/analyze")
    def sample_analysis(_: DemoRequest):
        return analyze_sample()

    reads = APIRouter()
    for router in (
        workspace.dashboard, workspace.tenders, documents.documents, documents.analysis,
        workspace.amendments, workspace.checklist, workspace.alerts, workspace.history,
        eligibility.router, company.router, assessments.router, readiness.router, impact.router,
    ):
        reads.routes.extend(route for route in router.routes
                            if isinstance(route, APIRoute) and route.methods == {"GET"}
                            and "/jobs/" not in route.path)
    app.include_router(reads, prefix="/api")
    if (frontend / "index.html").is_file():
        app.mount("/", FrontendFiles(directory=frontend, html=True), name="frontend")
    return app


app = create_demo_app()
