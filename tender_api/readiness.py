"""Required-document extraction, evidence review, readiness and checklist API."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from document_requirements import financial_years
import readiness_store as store
from tender_api.models import AnalysisForm
from tender_api.services import Services, services


router = APIRouter(prefix="/document-readiness", tags=["Document readiness"])
Context = Annotated[Services, Depends(services)]
Positive = Annotated[int, Field(strict=True, gt=0)]


class ExtractForm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    use_model: bool = True


class RunForm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    extraction_id: Positive
    request_id: UUID
    force_reassessment: Annotated[bool, Field(strict=True)] = False


class LinkForm(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    evidence_id: Positive
    option: Annotated[str, Field(min_length=1, max_length=80)]
    source_page: Positive | None = None
    periods: Annotated[list[str], Field(max_length=40)] = Field(default_factory=list)
    signature_confirmed: bool = False
    attestation_confirmed: bool = False
    certification_confirmed: bool = False
    format_confirmed: bool = False
    validity_confirmed: bool = False
    scope_confirmed: bool = False
    note: Annotated[str, Field(max_length=1000)] = ""

    @field_validator("periods")
    @classmethod
    def validate_periods(cls, values):
        years = []
        for value in values:
            normalized = financial_years(value)
            if len(normalized) != 1 or normalized[0] != value:
                raise ValueError("Use a full consecutive financial year, such as 2015-2016.")
            years.extend(normalized)
        return sorted(set(years))


class ReviewForm(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    note: Annotated[str, Field(min_length=1, max_length=1000)]
    mandatory: Literal["mandatory", "optional"] | None = None
    alternative_mode: Literal["any", "all"] | None = None


class RemovalForm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    evidence_id: Positive


class TaskForm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requirement_id: Positive | None = None


@router.post("/tenders/{tender_id}/documents/{document_id}/jobs", status_code=202)
def start_extraction(tender_id: int, document_id: int, form: ExtractForm, context: Context):
    doc = context.database.get_document(document_id)
    if doc is None or doc["tender_id"] != tender_id:
        raise HTTPException(404, "Original document not found for this tender.")
    if doc["document_type"] != "tender" or not doc["latest_analysis_id"]:
        raise HTTPException(409, "Choose an analyzed original tender.")
    return context.jobs.start(context, document_id, AnalysisForm(), requirements=True, ask_model=form.use_model)


@router.get("/jobs/{job_id}")
def job_status(job_id: str, context: Context):
    job = context.jobs.get(job_id)
    if job.kind != "requirements":
        raise HTTPException(404, "Requirement extraction job not found.")
    return job


@router.post("/jobs/{job_id}/cancel")
def cancel(job_id: str, context: Context):
    return context.jobs.cancel(job_id, kind="requirements")


@router.get("/tenders/{tender_id}/extractions")
def extractions(tender_id: int, context: Context):
    return store.extraction_list(context.database, tender_id)


@router.get("/tenders/{tender_id}/extractions/{run_id}")
def extraction(tender_id: int, run_id: int, context: Context):
    return store.extraction(context.database, tender_id, run_id)


@router.get("/tenders/{tender_id}/requirements/{requirement_id}")
def requirement(tender_id: int, requirement_id: int, context: Context):
    return store.details(context.database, tender_id, requirement_id)


@router.post("/tenders/{tender_id}/requirements/{requirement_id}/links", status_code=201)
def link(tender_id: int, requirement_id: int, form: LinkForm, context: Context):
    return {"id": store.decide(context.database, tender_id, requirement_id, "linked", form.evidence_id,
                               form.model_dump(exclude={"evidence_id"}))}


@router.post("/tenders/{tender_id}/requirements/{requirement_id}/unlink")
def unlink(tender_id: int, requirement_id: int, form: RemovalForm, context: Context):
    return {"id": store.decide(context.database, tender_id, requirement_id, "removed", form.evidence_id, {})}


@router.post("/tenders/{tender_id}/requirements/{requirement_id}/review")
def review(tender_id: int, requirement_id: int, form: ReviewForm, context: Context):
    return {"id": store.decide(context.database, tender_id, requirement_id, "reviewed", None, form.model_dump())}


@router.post("/tenders/{tender_id}/assessments", status_code=201)
def assess(tender_id: int, form: RunForm, context: Context):
    return {"id": store.readiness_start(context.database, tender_id, form.extraction_id,
                                        str(form.request_id), form.force_reassessment)}


@router.get("/tenders/{tender_id}/assessments")
def assessments(tender_id: int, context: Context):
    return store.readiness_history(context.database, tender_id)


@router.get("/tenders/{tender_id}/assessments/{run_id}")
def assessment(tender_id: int, run_id: int, context: Context):
    return store.readiness_run(context.database, tender_id, run_id)


@router.post("/tenders/{tender_id}/assessments/{run_id}/tasks")
def preparation_tasks(tender_id: int, run_id: int, form: TaskForm, context: Context):
    return store.generate_tasks(context.database, tender_id, run_id, form.requirement_id)
