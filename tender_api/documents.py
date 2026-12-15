from pathlib import PureWindowsPath
from typing import Annotated

import pymupdf
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response

from pdf_ingestion import ingest_pdf
from schemas import ValidatedExtraction
from tender_api.models import (
    AnalysisForm, AnalysisRecord, DocumentDetail, DocumentRow, JobResult, Mutation, PageText, TenderLink, UploadResult,
)
from tender_api.services import MAX_UPLOAD, Services, services


Context = Annotated[Services, Depends(services)]
documents = APIRouter(prefix="/documents", tags=["Documents"])
analysis = APIRouter(prefix="/analysis", tags=["Analysis"])


def public_document(row) -> dict:
    return {key: row[key] for key in row.keys() if key != "file_path"}


@documents.get("", response_model=list[DocumentRow])
def list_documents(context: Context, tender_id: int | None = None) -> list[dict]:
    return [public_document(row) for row in context.database.list_documents(tender_id=tender_id)]


@documents.post("", status_code=201, response_model=UploadResult)
def upload_document(context: Context, file: UploadFile) -> UploadResult:
    try:
        content = file.file.read(MAX_UPLOAD + 1)
        if len(content) > MAX_UPLOAD:
            raise HTTPException(413, "Choose a PDF under 50 MB.")
        name = PureWindowsPath(file.filename or "document.pdf").name
        if not name.casefold().endswith(".pdf") or not name.isprintable() or len(name) > 250:
            raise HTTPException(422, "Choose a PDF with a valid filename.")
        result = ingest_pdf(content, context.uploads)
        row_id = context.database.save_document(result.sha256, name, result.path)
        return UploadResult(id=row_id, filename=name, sha256=result.sha256, pages=len(result.pages),
                            duplicate=result.duplicate, size=len(content))
    finally:
        file.file.close()


@documents.get("/{document_id}", response_model=DocumentDetail)
def document_detail(document_id: int, context: Context) -> dict:
    row = context.database.get_document(document_id)
    path = context.document_path(document_id)
    with pymupdf.open(path) as pdf:
        return {**public_document(row), "pages": len(pdf), "size": path.stat().st_size}


@documents.get("/{document_id}/pdf", response_class=FileResponse)
def original_pdf(document_id: int, context: Context) -> FileResponse:
    return FileResponse(context.document_path(document_id), media_type="application/pdf")


def _page(pdf: pymupdf.Document, number: int) -> pymupdf.Page:
    if not 1 <= number <= len(pdf):
        raise HTTPException(404, "Page not found.")
    return pdf[number - 1]


@documents.get("/{document_id}/pages/{number}", response_model=PageText)
def page_text(document_id: int, number: int, context: Context) -> PageText:
    with pymupdf.open(context.document_path(document_id)) as pdf:
        return PageText(page=number, text=_page(pdf, number).get_text())


@documents.get("/{document_id}/pages/{number}/image")
def page_image(document_id: int, number: int, context: Context, scale: Annotated[float, Query(ge=.5, le=2)] = 1.25):
    with pymupdf.open(context.document_path(document_id)) as pdf:
        page = _page(pdf, number)
        ratio = min(scale, 2200 / max(page.rect.width, page.rect.height, 1))
        image = page.get_pixmap(matrix=pymupdf.Matrix(ratio, ratio), alpha=False).tobytes("png")
    return Response(image, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@documents.post("/{document_id}/link", response_model=Mutation)
def link_document(document_id: int, form: TenderLink, context: Context) -> Mutation:
    context.database.link_corrigendum(document_id, form.tender_id)
    return Mutation(changed=True)


@analysis.get("/{document_id}/runs", response_model=list[AnalysisRecord])
def runs(document_id: int, context: Context) -> list[AnalysisRecord]:
    if context.database.get_document(document_id) is None:
        raise HTTPException(404, "Document not found.")
    return [
        AnalysisRecord(**dict(row), result=ValidatedExtraction.model_validate_json(row["extraction_json"]))
        for row in context.database.list_analyses(document_id)
    ]


@analysis.post("/{document_id}/jobs", status_code=202, response_model=JobResult)
def start_analysis(document_id: int, form: AnalysisForm, context: Context) -> JobResult:
    return context.jobs.start(context, document_id, form)


@analysis.get("/jobs/{job_id}", response_model=JobResult)
def job_status(job_id: str, context: Context) -> JobResult:
    return context.jobs.get(job_id)


@analysis.post("/{document_id}/runs/{run_id}/accept", response_model=Mutation)
def accept_analysis(document_id: int, run_id: int, context: Context) -> Mutation:
    return Mutation(changed=context.database.accept_reprocessing(document_id, run_id))
