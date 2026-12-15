"""Versioned manifest and manually reviewable ground truth contracts."""

from typing import Literal
from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

Task = Literal["classification", "metadata", "eligibility", "amendments", "documents", "assessment", "readiness"]
TASKS = ("classification", "metadata", "eligibility", "amendments", "documents", "assessment", "readiness")
DocumentType = Literal["tender", "corrigendum", "unrelated", "unknown"]
Status = Literal["unannotated", "draft", "partially_reviewed", "reviewed"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Document(Model):
    document_id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    filename: str
    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    document_type: DocumentType
    source_type: Literal["real_public_document", "synthetic_fixture", "unrelated_document"]
    source_url: str | None = None
    organization: str | None = None
    page_count: int = Field(gt=0)
    language: str = "en"
    document_complexity: Literal["low", "medium", "high", "unknown"] = "unknown"
    dataset_split: Literal["development", "validation", "held_out_test"] = "development"
    tender_family: str = Field(min_length=1)
    annotation_status: Status = "unannotated"
    annotation_version: int | None = Field(default=None, gt=0)
    annotation_scope: list[Task] = Field(default_factory=list)
    scenario_path: str | None = None
    notes: str = ""

    @field_validator("path", "scenario_path")
    @classmethod
    def portable_path(cls, value):
        if value and (PurePosixPath(value).is_absolute() or ".." in PurePosixPath(value).parts or ":" in value or "\\" in value):
            raise ValueError("Use a workspace-relative path with forward slashes.")
        return value

    @model_validator(mode="after")
    def annotation_pointer(self):
        if (self.annotation_status == "unannotated") != (self.annotation_version is None):
            raise ValueError("An annotated entry requires an annotation version.")
        return self


class Manifest(Model):
    schema_version: Literal[1] = 1
    dataset_version: int = Field(default=1, gt=0)
    documents: list[Document] = Field(default_factory=list)

    @model_validator(mode="after")
    def prevent_leakage(self):
        ids, hashes, families = set(), set(), {}
        for item in self.documents:
            family = " ".join(item.tender_family.casefold().split())
            if not family:
                raise ValueError("Tender family cannot be blank.")
            if item.document_id.casefold() in ids or item.sha256 in hashes:
                raise ValueError(f"Duplicate document ID or SHA-256: {item.document_id}")
            if family in families and families[family] != item.dataset_split:
                raise ValueError(f"Tender family crosses splits: {item.tender_family}")
            ids.add(item.document_id.casefold())
            hashes.add(item.sha256)
            families[family] = item.dataset_split
        return self


class Truth(Model):
    state: Literal["expected", "absent", "conflicting", "unresolved", "unannotated"]
    values: list[JsonValue] = Field(default_factory=list)
    note: str = ""

    @model_validator(mode="after")
    def validate_state(self):
        required = {"expected": 1, "conflicting": 2}.get(self.state, 0)
        if len(self.values) < required or (self.state in {"absent", "unannotated"} and self.values):
            raise ValueError("State and acceptable values are inconsistent.")
        if self.state == "conflicting" and len({str(value) for value in self.values}) < 2:
            raise ValueError("Conflicts require at least two distinct values.")
        if self.state == "expected" and any(value is None for value in self.values):
            raise ValueError("Use absent to mark a verified missing value.")
        return self


class Evidence(Model):
    page: int = Field(gt=0)
    quote: str = Field(min_length=1)


class Item(Model):
    id: str = Field(min_length=1)
    canonical: str = Field(min_length=1)
    attributes: dict[str, Truth] = Field(default_factory=dict)
    evidence: list[Evidence] = Field(default_factory=list)
    state: Literal["expected", "unresolved"] = "expected"
    reviewed: bool = False


class Scope(Model):
    kind: Literal["document", "pages", "sections", "criteria"] = "criteria"
    pages: list[int] = Field(default_factory=list)
    sections: list[str] = Field(default_factory=list)
    complete: bool = False

    @model_validator(mode="after")
    def bounds(self):
        if any(page < 1 for page in self.pages) or len(self.pages) != len(set(self.pages)):
            raise ValueError("Scope pages must be unique positive integers.")
        if self.kind == "pages" and not self.pages or self.kind == "sections" and (not self.pages or not self.sections):
            raise ValueError("Page and section scopes require explicit bounds.")
        if self.kind == "criteria" and self.complete:
            raise ValueError("Individual criteria cannot assert complete coverage.")
        return self


class TaskTruth(Model):
    scope: Scope = Field(default_factory=Scope)
    items: list[Item] = Field(default_factory=list)
    reviewed: bool = False

    @model_validator(mode="after")
    def unique_items(self):
        if len({item.id for item in self.items}) != len(self.items):
            raise ValueError("Item IDs must be unique within a task.")
        if self.reviewed and any(not item.reviewed for item in self.items):
            raise ValueError("Review all task items before declaring the task reviewed.")
        return self


ATTRIBUTES = {
    "classification": {"document_type"},
    "metadata": {"value"},
    "eligibility": {"category", "operator", "numeric_value", "numeric_upper_bound", "unit", "currency", "measurement_period",
                    "aggregation_method", "mandatory_status", "applicability_conditions", "exemptions", "logical_group",
                    "subject", "text_value", "clause_reference"},
    "amendments": {"operation", "previous_value", "revised_value", "effective_date", "scope"},
    "documents": {"category", "mandatory", "periods", "attestation", "alternatives", "stage", "authority", "signature"},
    "assessment": {"outcome", "evidence_readiness", "reference_date", "reason"},
    "readiness": {"status", "missing_periods", "missing_evidence", "requires_review", "reference_date"},
}


class Annotation(Model):
    schema_version: Literal[1] = 1
    document_id: str
    document_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    version: int = Field(gt=0)
    status: Literal["draft", "partially_reviewed", "reviewed"] = "draft"
    reviewer: str | None = None
    reviewed_at: str | None = None
    tasks: dict[Task, TaskTruth] = Field(default_factory=dict)
    notes: str = ""

    @model_validator(mode="after")
    def validate_review(self):
        for name, task in self.tasks.items():
            for item in task.items:
                if set(item.attributes) - ATTRIBUTES[name]:
                    raise ValueError(f"Unexpected {name} attributes on {item.id}.")
                if name == "classification" and any(not isinstance(value, str) or value not in {"tender", "corrigendum", "unrelated", "unknown"}
                        for value in item.attributes.get("document_type", Truth(state="unannotated")).values):
                    raise ValueError("Invalid classification value.")
        if self.status != "draft" and not (self.reviewer and self.reviewed_at):
            raise ValueError("An explicit reviewer and review timestamp are required.")
        if self.status == "reviewed" and (not self.tasks or any(not task.reviewed for task in self.tasks.values())):
            raise ValueError("All included tasks must be reviewed.")
        return self
