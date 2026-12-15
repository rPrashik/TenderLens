"""Models for local extraction and its evidence review."""

from datetime import datetime
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


ProcurementType = Literal["tender", "corrigendum"]
DocumentType = Literal["tender", "corrigendum", "unrelated", "unknown"]
ChangeType = Literal["deadline", "eligibility", "required_documents", "financial", "technical", "other"]


def normalize_date(value: str) -> str:
    """Normalize recognized dates while preserving ambiguous source text."""
    value = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return value
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?", value):
        try:
            return datetime.fromisoformat(value).isoformat()
        except ValueError:
            return value
    numeric = re.fullmatch(r"(\d{1,2})([./-])(\d{1,2})\2(\d{4})", value)
    if numeric:
        first, _, second, year = numeric.groups()
        if int(first) <= 12 and int(second) <= 12 and int(first) != int(second):
            return value
        day, month = (second, first) if int(second) > 12 else (first, second)
        try:
            return datetime(int(year), int(month), int(day)).date().isoformat()
        except ValueError:
            return value
    for date_format in ("%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(value, date_format).date().isoformat()
        except ValueError:
            continue
    return value


class ExtractionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class EvidenceReference(ExtractionModel):
    page: int
    quote: str
    method: Literal["text", "table", "snapshot"]
    field_label: str | None = None
    bbox: tuple[float, float, float, float] | None = None
    headers: tuple[str, ...] = ()


class DocumentChange(ExtractionModel):
    change_type: ChangeType | None = None
    field_name: str | None = None
    previous_value: str | None = None
    revised_value: str | None = None
    source_page: int | None = None
    evidence_quote: str | None = None
    suggested_action: str | None = None
    canonical_field: str | None = None
    scope: Literal["operative", "historical", "duplicate", "ambiguous"] | None = None
    source_references: list[EvidenceReference] = []


class DocumentMetadata(ExtractionModel):
    document_type: DocumentType | None = "unknown"
    tender_id: str | None = None
    tender_title: str | None = None
    issuing_organization: str | None = None
    document_date: str | None = None
    bid_submission_deadline: str | None = None
    publication_date: str | None = None
    pre_bid_meeting_date: str | None = None
    download_deadline: str | None = None
    technical_bid_opening: str | None = None
    financial_bid_opening: str | None = None
    bid_validity_period: str | None = None
    contract_duration: str | None = None


class MetadataCandidate(ExtractionModel):
    original_value: str
    normalized_value: str | None
    source_page: int
    evidence_quote: str
    method: Literal["deterministic", "llm"]


class MetadataEvidence(ExtractionModel):
    status: Literal["verified", "requires_review", "missing", "conflicting"]
    candidates: list[MetadataCandidate] = Field(default_factory=list)
    review_reason: str | None = None


class DocumentClassification(ExtractionModel):
    document_type: DocumentType
    source_page: int | None
    evidence_quote: str | None


class DetailedExtraction(DocumentMetadata):
    changes: list[DocumentChange] | None = None


class DocumentExtraction(DetailedExtraction):
    classification: DocumentClassification | None = None
    manual_type: ProcurementType | None = None
    diagnostics: dict[str, int | float] = Field(default_factory=dict, exclude=True)
    metadata_evidence: dict[str, MetadataEvidence] = Field(default_factory=dict, exclude_if=lambda evidence: not evidence)


class ReviewChange(BaseModel):
    change: DocumentChange
    issues: list[str]


class ValidatedExtraction(BaseModel):
    metadata: DocumentMetadata
    verified_changes: list[DocumentChange]
    unverified_changes: list[ReviewChange]
    notices: list[str]
    classification: DocumentClassification | None = None
    manual_type: ProcurementType | None = None
    historical_references: list[DocumentChange] = []
    diagnostics: dict[str, int | float] = {}
    metadata_evidence: dict[str, MetadataEvidence] = Field(default_factory=dict)
