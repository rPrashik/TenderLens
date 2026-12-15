"""Shared storage configuration and bounded background analysis."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import perf_counter
from uuid import uuid4

from fastapi import HTTPException, Request

from database import TenderDatabase
from evidence_validator import validate_evidence
from eligibility import extract_eligibility, extract_tables
from eligibility_hybrid import EligibilityCancelled
from eligibility_store import save_run, source_analysis
from llm_extractor import MODEL, ExtractionError, extract_document
from pdf_ingestion import InvalidPDF, extract_pages, read_open_pdf
from table_cache import TableCache
from schemas import ValidatedExtraction
from tender_api.models import AnalysisForm, JobResult


ROOT = Path(__file__).resolve().parents[1]
MAX_UPLOAD = 50 * 1024 * 1024


def stored_pdf(directory: Path, key: str) -> Path:
    path = (directory / f"{key}.pdf").resolve()
    if path.parent != directory.resolve() or not path.is_file():
        raise HTTPException(404, "The original PDF is unavailable.")
    return path


@dataclass
class Services:
    database: TenderDatabase
    uploads: Path
    jobs: "Jobs"

    def document_path(self, document_id: int) -> Path:
        document = self.database.get_document(document_id)
        if document is None:
            raise HTTPException(404, "Document not found.")
        return stored_pdf(self.uploads, document["sha256"])


def services(request: Request) -> Services:
    return request.app.state.services


class Jobs:
    def __init__(self) -> None:
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tender-analysis")
        self.lock = Lock()
        self.records: dict[str, JobResult] = {}
        self.started: dict[str, float] = {}

    def get(self, job_id: str) -> JobResult:
        with self.lock:
            entry = self.records.get(job_id)
            if entry is None:
                raise HTTPException(404, "Analysis job no longer exists. The service may have restarted. Start a new extraction.")
            if entry.status in {"queued", "running"}:
                return entry.model_copy(update={"elapsed_seconds": perf_counter() - self.started[job_id]})
            return entry

    def update(self, job_id: str, **changes) -> None:
        with self.lock:
            changes.update(last_progress_at=datetime.now(timezone.utc).isoformat(),
                           elapsed_seconds=perf_counter() - self.started[job_id])
            self.records[job_id] = self.records[job_id].model_copy(update=changes)

    def cancel(self, job_id: str, *, kind: str = "eligibility") -> JobResult:
        with self.lock:
            job = self.records.get(job_id)
            if not job or job.kind != kind:
                raise HTTPException(404, "Extraction job not found.")
            if job.status not in {"queued", "running"} or job.state == "saving_results":
                raise HTTPException(409, "This job has already finished or is saving results.")
            changes = {"cancellation_requested": True, "stage": "Cancellation requested",
                       "last_progress_at": datetime.now(timezone.utc).isoformat()}
            if job.status == "queued":
                changes.update(status="cancelled", state="cancelled", stage="Eligibility extraction cancelled" if kind == "eligibility" else "Requirement extraction cancelled",
                               elapsed_seconds=perf_counter() - self.started[job_id])
            self.records[job_id] = job.model_copy(update=changes)
            return self.records[job_id]

    def check_cancel(self, job_id: str, *, saving: bool = False) -> None:
        with self.lock:
            job = self.records[job_id]
            if job.cancellation_requested:
                raise EligibilityCancelled()
            if saving:
                self.records[job_id] = job.model_copy(update={
                    "state": "saving_results", "stage": "Saving results", "last_progress_at": datetime.now(timezone.utc).isoformat(),
                })

    def start(self, context: Services, document_id: int, form: AnalysisForm, *, eligibility: bool = False,
              requirements: bool = False, ask_model: bool = True) -> JobResult:
        path = context.document_path(document_id)
        source = source_analysis(context.database, document_id) if eligibility or requirements else None
        previous = None
        if form.manual_type:
            runs = context.database.list_analyses(document_id)
            if not runs:
                raise HTTPException(409, "Analyze the document before assigning its type.")
            latest = ValidatedExtraction.model_validate_json(runs[0]["extraction_json"])
            if latest.metadata.document_type != "unknown":
                raise HTTPException(409, "Manual classification is available for unknown results.")
            previous = latest.classification
        with self.lock:
            active = [job for job in self.records.values() if job.status in {"queued", "running"}]
            if any(job.document_id == document_id for job in active):
                raise HTTPException(409, "This document already has an active analysis.")
            if len(active) >= 8:
                raise HTTPException(429, "The local analysis queue is full.")
            if len(self.records) >= 128:
                oldest = next(key for key, job in self.records.items() if job.status not in {"running", "queued"})
                del self.records[oldest]
                del self.started[oldest]
            job = JobResult(id=uuid4().hex, document_id=document_id, status="queued", stage="Waiting for extraction" if requirements else "Waiting for local AI",
                            kind="requirements" if requirements else "eligibility" if eligibility else "document",
                            last_progress_at=datetime.now(timezone.utc).isoformat())
            self.records[job.id] = job
            self.started[job.id] = perf_counter()
            self.pool.submit(self.run, context, job.id, document_id, path, form, previous, source, requirements, ask_model)
        return job

    def run(self, context: Services, job_id: str, document_id: int, path: Path, form: AnalysisForm, previous, source=None,
            requirements: bool = False, ask_model: bool = True) -> None:
        try:
            if source is not None:
                with self.lock:
                    job = self.records.get(job_id)
                    if not job or job.status == "cancelled":
                        return
                    self.records[job_id] = job.model_copy(update={"status": "running", "state": "reading_document"})
            self.update(job_id, status="running", state="reading_document", stage="Reading document")
            started = perf_counter()
            content = path.read_bytes()
            if sha256(content).hexdigest() != path.stem:
                raise InvalidPDF("The stored PDF no longer matches the original upload.")
            if source is not None:
                import pymupdf
                from document_requirements import CHECKLIST

                table_diagnostics = {}
                with pymupdf.open(stream=content, filetype="pdf") as document:
                    pages = read_open_pdf(document, transitions=False)
                    pdf_seconds = perf_counter() - started
                    started = perf_counter()
                    self.update(job_id, stage="Reading submission tables" if requirements else "Reading eligibility tables")
                    tables = extract_tables(
                        document, pages, check_cancel=lambda: self.check_cancel(job_id),
                        cache=TableCache(context.database.path.parent / "cache" / "tables", path.stem),
                        diagnostics=table_diagnostics, extra_relevance=CHECKLIST.search if requirements else None,
                    )
                    table_seconds = perf_counter() - started
                if requirements:
                    from document_requirements import extract_requirements
                    from eligibility_store import list_criteria
                    from readiness_store import save_extraction

                    with context.database.connect() as connection:
                        related = connection.execute(
                            "SELECT max(id) FROM eligibility_runs WHERE document_id=? AND analysis_id=? AND status<>'failed'",
                            (document_id, source["latest_analysis_id"]),
                        ).fetchone()[0]
                    supporting = list_criteria(context.database, source["tender_id"], related) if related else []
                    output = extract_requirements(
                        pages, tables=tables, supporting=supporting, ask_model=ask_model,
                        on_stage=lambda stage: self.update(job_id, stage=stage), check_cancel=lambda: self.check_cancel(job_id),
                    )
                    self.check_cancel(job_id, saving=True)
                    output["table_cache"] = table_diagnostics
                    identifier = save_extraction(context.database, source, job_id, output)
                    self.update(job_id, status=output["status"], state="completed", stage="Requirement extraction " + output["status"],
                                requirement_run_id=identifier)
                    return
                result = extract_eligibility(
                    pages, tables=tables,
                    on_progress=lambda stage, **data: self.update(job_id, state=stage, stage=stage.replace("_", " ").capitalize(), **data),
                    on_stage=lambda stage: self.update(job_id, stage=stage),
                    check_cancel=lambda: self.check_cancel(job_id),
                )
                self.check_cancel(job_id, saving=True)
                result.diagnostics.update(pdf_extraction_seconds=pdf_seconds, table_extraction_seconds=table_seconds,
                                          analysis_seconds=perf_counter() - started,
                                          processing_seconds=pdf_seconds + perf_counter() - started, **table_diagnostics)
                run_id = save_run(context.database, source, job_id, MODEL, result)
                self.update(job_id, status="complete" if result.status == "complete" else result.status,
                            state="completed" if result.status == "complete" else result.status,
                            stage="Eligibility extraction " + result.status, eligibility_run_id=run_id,
                            error=" ".join(result.notices) if result.status == "failed" else None)
                return
            pages = extract_pages(content)
            pdf_seconds = perf_counter() - started
            started = perf_counter()
            result, notices = extract_document(
                pages, manual_type=form.manual_type, previous_classification=previous,
                on_stage=lambda stage: self.update(job_id, stage=stage),
            )
            self.update(job_id, stage="Verifying evidence")
            analysis = validate_evidence(result, pages, notices)
            analysis.diagnostics.update(pdf_extraction_seconds=pdf_seconds, analysis_seconds=perf_counter() - started)
            self.update(job_id, stage="Preparing results")
            saved = context.database.save_analysis(document_id, MODEL, analysis, review_required=form.reprocess)
            self.update(job_id, status="complete", stage="Analysis complete", analysis_id=saved)
        except EligibilityCancelled:
            self.update(job_id, status="cancelled", state="cancelled",
                        stage="Requirement extraction cancelled" if requirements else "Eligibility extraction cancelled")
        except (InvalidPDF, ExtractionError) as error:
            self.update(job_id, status="failed", state="failed", stage="Analysis failed", error=str(error))
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Local analysis failed")
            self.update(job_id, status="failed", state="failed", stage="Analysis failed", error="The document could not be processed. Check the local server log.")
