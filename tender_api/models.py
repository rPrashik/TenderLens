from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from amendment_comparison import normalize_deadline
from schemas import ValidatedExtraction


class TenderForm(BaseModel):
    tender_id: str = Field(min_length=1, max_length=200)
    title: str | None = Field(default=None, max_length=1000)
    issuing_organization: str | None = Field(default=None, max_length=1000)
    submission_deadline: str | None = None
    analysis_id: int | None = Field(default=None, gt=0)

    @field_validator("submission_deadline")
    @classmethod
    def valid_deadline(cls, value: str | None) -> str | None:
        if value and normalize_deadline(value) is None:
            raise ValueError("Enter an unambiguous date, time and optional UTC offset.")
        return value or None


class TenderLink(BaseModel):
    tender_id: int = Field(gt=0)


class AnalysisForm(BaseModel):
    reprocess: bool = False
    manual_type: Literal["tender", "corrigendum"] | None = None


class DecisionForm(BaseModel):
    preview_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    action: Literal["apply", "reject"]
    reason: str | None = Field(default=None, max_length=4000)


class TaskForm(BaseModel):
    status: Literal["pending", "in_progress", "completed"]
    due_date: date | None = None


class Identifier(BaseModel):
    id: int


class Mutation(BaseModel):
    changed: bool


class UploadResult(Identifier):
    filename: str
    sha256: str
    size: int
    pages: int
    duplicate: bool


class JobResult(BaseModel):
    id: str
    document_id: int
    status: Literal["queued", "running", "complete", "partial", "failed", "cancelled"]
    stage: str
    analysis_id: int | None = None
    error: str | None = None
    kind: Literal["document", "eligibility", "requirements"] = "document"
    eligibility_run_id: int | None = None
    requirement_run_id: int | None = None
    state: str = "queued"
    elapsed_seconds: float = 0
    completed_batches: int = 0
    total_batches: int = 0
    current_pages: list[int] = Field(default_factory=list)
    retry_count: int = 0
    last_progress_at: str | None = None
    rules_candidates: int = 0
    llm_candidates: int = 0
    fallback_candidates: int = 0
    cancellation_requested: bool = False


class AnalysisRecord(Identifier):
    classification: str
    model_name: str
    verification_status: str
    analyzed_at: str
    review_required: bool
    accepted_at: str | None
    result: ValidatedExtraction


class PageText(BaseModel):
    page: int
    text: str


class Health(BaseModel):
    available: bool
    model_ready: bool
    model: str


class TenderRow(Identifier):
    document_readiness: dict | None = None
    tender_id: str
    title: str | None
    issuing_organization: str | None
    submission_deadline: str | None
    updated_at: str
    registration_source: str
    pending_count: int
    applied_count: int
    open_task_count: int
    unread_count: int
    remaining: str
    upcoming: bool
    expired: bool
    deadline_sort: str | None


class ActivityRow(BaseModel):
    label: str
    detail: str
    at: str
    path: str


class DashboardResult(BaseModel):
    active: int
    pending: int
    upcoming_count: int
    open_tasks: int
    unread: int
    ready: int
    conflicts: int
    shortened: int
    overdue: int
    tenders: list[TenderRow]
    upcoming: list[TenderRow]
    recent: list[ActivityRow]


class DocumentRow(Identifier):
    sha256: str
    original_filename: str
    document_type: str
    uploaded_at: str
    linked_tender_id: str | None
    tender_id: int | None
    analysis_count: int
    processing_seconds: float | None
    latest_classification: str | None
    latest_analysis_id: int | None


class DocumentDetail(DocumentRow):
    pages: int
    size: int


class SourcedRow(Identifier):
    source_page: int | None = None
    evidence_quote: str | None = None
    original_filename: str | None = None
    document_id: int | None = None


class ChangeRow(SourcedRow):
    field_name: str | None = None
    canonical_field: str | None = None
    change_type: str | None = None
    previous_value: str | None = None
    revised_value: str | None = None
    registered_tender_id: str | None = None


class AmendmentRow(ChangeRow):
    tender_title: str | None
    current_value: str | None
    verification_status: str
    application_status: str
    superseded_by_analysis_id: int | None
    outcome: str
    reason: str
    issues: list[str]
    shift_seconds: float | None


class HistoryRow(ChangeRow):
    action: str
    action_timestamp: str
    rejection_reason: str | None


class AlertRow(SourcedRow):
    amendment_id: int | None = None
    alert_type: str | None = None
    tender_code: str
    message: str
    title: str
    severity: str
    is_read: int
    created_at: str
    previous_value: str | None
    revised_value: str | None


class TaskRow(SourcedRow):
    requirement_id: int | None = None
    tender_id: int
    tender_code: str
    title: str
    description: str
    status: str
    due_date: str | None
    superseded_at: str | None
    newer_deadline: int
    amendment_id: int | None
