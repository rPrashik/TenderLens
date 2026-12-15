"""Local company profile and evidence endpoints."""

from datetime import date
from pathlib import PureWindowsPath
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import ValidationError

from company_demo import import_demo
from company_models import EvidenceLink, EvidenceMetadata, Identity
from company_store import CompanyStore
from pdf_ingestion import ingest_pdf
from tender_api.services import MAX_UPLOAD, Services, services, stored_pdf


router = APIRouter(prefix="/company", tags=["Company profile"])
Context = Annotated[Services, Depends(services)]
Kind = Literal["financials", "certifications", "projects", "workforce", "registrations", "declarations",
               "capabilities", "service-centers"]


def store(context):
    return CompanyStore(context.database)


def validate_call(operation, *args):
    try:
        return operation(*args)
    except ValidationError as error:
        raise HTTPException(422, [
            {"loc": ("body", *issue["loc"]), "msg": issue["msg"], "type": issue["type"]}
            for issue in error.errors()
        ]) from error


@router.get("/profile")
def profile(context: Context):
    return store(context).profile()


@router.post("/profile", status_code=201)
def create_profile(body: Identity, context: Context):
    return store(context).save_fact("identity", body)


@router.patch("/profile")
def edit_profile(body: dict, context: Context):
    company = store(context)
    current = company.profile()
    if current is None:
        raise HTTPException(404, "Create a company profile first.")
    return validate_call(company.save_fact, "identity", body, current["id"])


@router.get("/overview")
def overview(context: Context, as_of: date | None = None):
    return store(context).overview(as_of or date.today())


@router.post("/demo", status_code=201)
def load_demo(context: Context):
    return import_demo(store(context))


@router.get("/history")
def history(context: Context, fact_id: int | None = None, document_id: int | None = None):
    return store(context).history(fact_id=fact_id, document_id=document_id)


@router.get("/evidence-links")
def evidence_links(context: Context, fact_id: int | None = None, document_id: int | None = None):
    return store(context).links(fact_id=fact_id, document_id=document_id)


@router.get("/facts")
def fact_choices(context: Context):
    return store(context).facts()


@router.get("/documents")
def documents(context: Context, include_archived: bool = False):
    return store(context).documents(include_archived)


@router.post("/documents", status_code=201)
def upload_evidence(context: Context, file: UploadFile, category: Annotated[str, Form()]):
    try:
        metadata = validate_call(EvidenceMetadata.model_validate, {"category": category})
        company = store(context)
        with context.database.connect() as connection:
            company.require_profile(connection)
        content = file.file.read(MAX_UPLOAD + 1)
        if len(content) > MAX_UPLOAD:
            raise HTTPException(413, "Choose a PDF under 50 MB.")
        name = PureWindowsPath(file.filename or "evidence.pdf").name
        if not name.casefold().endswith(".pdf") or not name.isprintable() or len(name) > 250:
            raise HTTPException(422, "Choose a PDF with a valid filename.")
        result = ingest_pdf(content, context.uploads / "company-evidence", transitions=False)
        return company.save_document(result.sha256, name, len(result.pages), metadata.category)
    finally:
        file.file.close()


@router.get("/documents/{document_id}")
def evidence(document_id: int, context: Context):
    return store(context).document(document_id)


@router.get("/documents/{document_id}/pdf", response_class=FileResponse)
def evidence_pdf(document_id: int, context: Context):
    record = store(context).document(document_id)
    path = stored_pdf(context.uploads / "company-evidence", record["sha256"])
    return FileResponse(path, media_type="application/pdf", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.patch("/documents/{document_id}")
def edit_evidence(document_id: int, body: dict, context: Context):
    return validate_call(store(context).change_document, document_id, body)


@router.post("/documents/{document_id}/archive")
def archive_evidence(document_id: int, context: Context):
    return store(context).change_document(document_id)


@router.post("/documents/{document_id}/links", status_code=201)
def link_evidence(document_id: int, body: EvidenceLink, context: Context):
    return store(context).link(document_id, body)


@router.post("/documents/{document_id}/links/{link_id}/archive")
def unlink_evidence(document_id: int, link_id: int, context: Context):
    return store(context).unlink(document_id, link_id)


@router.get("/records/{kind}")
def records(kind: Kind, context: Context, include_archived: bool = False):
    return store(context).list_facts(kind, include_archived)


@router.post("/records/{kind}", status_code=201)
def create_record(kind: Kind, body: dict, context: Context):
    return validate_call(store(context).save_fact, kind, body)


@router.get("/records/{kind}/{fact_id}")
def record(kind: Kind, fact_id: int, context: Context):
    return store(context).get_fact(kind, fact_id)


@router.patch("/records/{kind}/{fact_id}")
def edit_record(kind: Kind, fact_id: int, body: dict, context: Context):
    return validate_call(store(context).save_fact, kind, body, fact_id)


@router.post("/records/{kind}/{fact_id}/archive")
def archive_record(kind: Kind, fact_id: int, context: Context):
    return store(context).archive_fact(kind, fact_id)
