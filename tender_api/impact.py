"""Amendment previews, matching decisions, effective versions and reassessment status."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends
from pydantic import BaseModel, ConfigDict, Field

from amendment_impact import confirm, preview, public_version, version_rows
from amendment_reassessment import process, retry, select
from assessment_store import require_tender
from tender_api.services import Services, services


router = APIRouter(tags=["Amendment impact"])
Context = Annotated[Services, Depends(services)]


class MatchForm(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    target_id: Annotated[str, Field(min_length=1, max_length=80)]


@router.get("/amendments/{amendment_id}/impact")
def impact(amendment_id: int, context: Context):
    with context.database.connect() as connection:
        connection.execute("BEGIN")
        candidate = context.database._get_amendment(connection, amendment_id)
        return preview(connection, candidate)


@router.post("/amendments/{amendment_id}/match")
def match(amendment_id: int, form: MatchForm, context: Context):
    confirm(context.database, amendment_id, form.target_id)
    return {"changed": True}


@router.get("/amendments/{amendment_id}/reassessment")
def amendment_reassessment(amendment_id: int, context: Context):
    context.database.get_amendment(amendment_id)
    return next(iter(select(context.database, amendment_id=amendment_id)), None)


@router.post("/amendments/{amendment_id}/reassessment/retry", status_code=202)
def retry_reassessment(amendment_id: int, context: Context, background: BackgroundTasks):
    context.database.get_amendment(amendment_id)
    retry(context.database, amendment_id)
    background.add_task(process, context.database, amendment_id)
    return {"changed": True}


@router.get("/tenders/{tender_id}/reassessments")
def tender_reassessments(tender_id: int, context: Context):
    with context.database.connect() as connection:
        require_tender(connection, tender_id)
    return select(context.database, tender_id=tender_id)


@router.get("/tenders/{tender_id}/requirement-versions")
def versions(tender_id: int, context: Context):
    with context.database.connect() as connection:
        require_tender(connection, tender_id)
        records = [public_version(row) for row in version_rows(connection, tender_id)]
    effective = {row["supersedes_id"] for row in records if row["supersedes_id"]}
    return [row | {"effective": row["id"] not in effective} for row in records]
