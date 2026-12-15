"""Deterministic eligibility assessment API."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import assessment_store as store
from tender_api.services import Services, services


router = APIRouter(prefix="/assessments/tenders", tags=["Eligibility assessments"])
Context = Annotated[Services, Depends(services)]


class AssessmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    eligibility_run_id: Annotated[int, Field(strict=True, gt=0)]
    request_id: UUID
    force_reassessment: Annotated[bool, Field(strict=True)] = False


@router.post("/{tender_id}/runs", status_code=201)
def start(tender_id: int, form: AssessmentRequest, context: Context):
    identifier = store.start(context.database, tender_id, form.eligibility_run_id, str(form.request_id), form.force_reassessment)
    return {"id": identifier}


@router.get("/{tender_id}/latest")
def latest(tender_id: int, context: Context):
    return store.get(context.database, tender_id)


@router.get("/{tender_id}/runs")
def history(tender_id: int, context: Context):
    return store.history(context.database, tender_id)


@router.get("/{tender_id}/runs/{run_id}")
def detail(tender_id: int, run_id: int, context: Context):
    return store.get(context.database, tender_id, run_id)


@router.get("/{tender_id}/runs/{run_id}/freshness")
def freshness(tender_id: int, run_id: int, context: Context):
    result = store.get(context.database, tender_id, run_id)
    return {field: result[field] for field in ("outdated", "freshness_reasons")}


@router.get("/{tender_id}/runs/{run_id}/criteria/{criterion_id}")
def criterion(tender_id: int, run_id: int, criterion_id: str, context: Context):
    return store.criterion(context.database, tender_id, run_id, criterion_id)


@router.get("/{tender_id}/runs/{run_id}/criteria/{criterion_id}/evidence")
def evidence(tender_id: int, run_id: int, criterion_id: str, context: Context):
    row = store.criterion(context.database, tender_id, run_id, criterion_id)
    document = context.database.get_document(row["document_id"])
    if document is None:
        raise HTTPException(404, "The original tender is unavailable.")
    return {"tender": {"document_id": row["document_id"], "pages": row["source_pages"], "quotes": row["evidence_quotes"]},
            "company": row["company_evidence"]}
