from contextlib import asynccontextmanager
import logging
from pathlib import Path
import sqlite3

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from company_store import CompanyConflict, CompanyMissing
from assessment_store import AssessmentConflict, AssessmentMissing
from readiness_store import ReadinessConflict, ReadinessMissing
from amendment_reassessment import RetryConflict, process
from database import AmendmentDecisionError, AmendmentNotFoundError, RegistrationError, TenderDatabase
from pdf_ingestion import InvalidPDF
from tender_api import assessments, company, documents, eligibility, impact, readiness, workspace
from tender_api.services import ROOT, Jobs, Services


ORIGINS = [f"http://{host}:{port}" for host in ("127.0.0.1", "localhost") for port in (5173, 4173, 8000)]


class FrontendFiles(StaticFiles):
    async def get_response(self, path, scope):
        try:
            return await super().get_response(path, scope)
        except HTTPException as error:
            parts = path.replace("\\", "/").strip("/").split("/")
            if error.status_code != 404 or parts[0] == "api" or Path(path).suffix:
                raise
            return await super().get_response("index.html", scope)


def create_app(database_path: Path = ROOT / "data" / "tenderlens.db", uploads: Path = ROOT / "uploads",
               *, allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1"), serve_frontend: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        database = TenderDatabase(database_path)
        database.initialize()
        jobs = Jobs()
        application.state.services = Services(database, uploads, jobs)
        jobs.pool.submit(process, database)
        try:
            yield
        finally:
            jobs.pool.shutdown(wait=False, cancel_futures=True)

    application = FastAPI(title="TenderLens Local API", lifespan=lifespan)
    application.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))
    application.add_middleware(CORSMiddleware, allow_origins=ORIGINS,
                               allow_methods=["GET", "POST", "PATCH"], allow_headers=["Content-Type"])

    @application.middleware("http")
    async def local_writes(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method in {"POST", "PATCH", "PUT", "DELETE"} and origin is not None and origin not in ORIGINS:
            return JSONResponse({"detail": "Only local TenderLens clients may change records."}, status_code=403)
        return await call_next(request)

    @application.exception_handler(AmendmentDecisionError)
    @application.exception_handler(RegistrationError)
    @application.exception_handler(CompanyConflict)
    @application.exception_handler(AssessmentConflict)
    @application.exception_handler(ReadinessConflict)
    @application.exception_handler(RetryConflict)
    async def conflict(_: Request, error: ValueError):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @application.exception_handler(AmendmentNotFoundError)
    @application.exception_handler(CompanyMissing)
    @application.exception_handler(AssessmentMissing)
    @application.exception_handler(ReadinessMissing)
    async def not_found(_: Request, error: ValueError):
        return JSONResponse({"detail": str(error)}, status_code=404)

    @application.exception_handler(InvalidPDF)
    @application.exception_handler(ValueError)
    async def invalid(_: Request, error: ValueError):
        return JSONResponse({"detail": str(error)}, status_code=422)

    @application.exception_handler(sqlite3.Error)
    async def storage_error(_: Request, error: sqlite3.Error):
        logging.getLogger(__name__).error("SQLite operation failed: %s", error)
        return JSONResponse({"detail": "The local database could not complete the operation."}, status_code=503)

    for router in (
        workspace.dashboard, workspace.tenders, documents.documents, documents.analysis,
        workspace.amendments, workspace.checklist, workspace.alerts, workspace.history, workspace.health, eligibility.router,
        company.router, assessments.router, readiness.router, impact.router,
    ):
        application.include_router(router, prefix="/api")
    frontend = ROOT / "frontend" / "dist"
    if serve_frontend and (frontend / "index.html").is_file():
        application.mount("/", FrontendFiles(directory=frontend, html=True), name="frontend")
    return application


app = create_app(serve_frontend=True)
