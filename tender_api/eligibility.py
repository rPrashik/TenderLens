from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException

from eligibility import Category, Criterion
from eligibility_store import list_criteria, list_runs
from tender_api.models import AnalysisForm, JobResult
from tender_api.services import Services, services


router = APIRouter(prefix="/eligibility", tags=["Eligibility"])
Context = Annotated[Services, Depends(services)]


@router.post("/documents/{document_id}/jobs", status_code=202, response_model=JobResult)
def start(document_id: int, context: Context):
    try:
        return context.jobs.start(context, document_id, AnalysisForm(), eligibility=True)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.get("/jobs/{job_id}", response_model=JobResult)
def progress(job_id: str, context: Context):
    job = context.jobs.get(job_id)
    if job.kind != "eligibility":
        raise HTTPException(404, "Eligibility job not found.")
    return job


@router.post("/jobs/{job_id}/cancel", response_model=JobResult)
def cancel(job_id: str, context: Context):
    return context.jobs.cancel(job_id)


@router.get("/tenders/{tender_id}/runs")
def runs(tender_id: int, context: Context):
    return list_runs(context.database, tender_id)


@router.get("/tenders/{tender_id}/runs/{run_id}/criteria", response_model=list[Criterion])
def criteria(tender_id: int, run_id: int, context: Context, category: Category | None = None,
             verification: Literal["verified", "manual_review"] | None = None):
    return list_criteria(context.database, tender_id, run_id, category, verification)


@router.get("/tenders/{tender_id}/runs/{run_id}/criteria/{criterion_id}", response_model=Criterion)
def evidence(tender_id: int, run_id: int, criterion_id: str, context: Context):
    for item in list_criteria(context.database, tender_id, run_id):
        if item["criterion_id"] == criterion_id:
            return item
    raise HTTPException(404, "Eligibility criterion not found.")
