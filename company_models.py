"""Validated company facts and exact monetary input."""

from datetime import date
from decimal import Decimal
import re
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer, model_validator


def money(value):
    if not isinstance(value, str):
        raise ValueError("Enter money as decimal text to preserve precision.")
    text = value.strip()
    match = re.fullmatch(
        r"(?P<sign>[+-]?)\s*(?P<prefix>₹|INR)?\s*(?P<number>\d[\d,]*(?:\.\d+)?)"
        r"\s*(?P<scale>lakh|crore)?\s*(?P<suffix>INR)?", text, re.I,
    )
    if not match:
        raise ValueError("Use a decimal amount, such as 2500000.50 or 25 lakh.")
    number = match["number"]
    whole = number.split(".")[0]
    if "," in whole and not re.fullmatch(r"\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3}", whole):
        raise ValueError("Invalid amount grouping.")
    digits = number.replace(",", "")
    if len(digits) > 70:
        raise ValueError("Amount is too long.")
    value = Decimal(match["sign"] + digits)
    shift = {"lakh": 5, "crore": 7}.get((match["scale"] or "").lower(), 0)
    sign, coefficient, exponent = value.as_tuple()
    return Decimal((sign, coefficient, exponent + shift))


Amount = Annotated[Decimal, BeforeValidator(money), PlainSerializer(lambda value: format(value, "f"), when_used="json")]
Text = Annotated[str, Field(max_length=500)]
Notes = Annotated[str, Field(max_length=8000)]
Name = Annotated[str, Field(min_length=1, max_length=300)]
Tags = Annotated[list[Name], Field(max_length=100)]
Review = Literal["unverified", "verified", "requires_review"]
Presence = Literal["yes", "no", "unknown"]


def exact_date(value):
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Use a calendar date in YYYY-MM-DD format.")
    return date.fromisoformat(value)


CalendarDate = Annotated[date, BeforeValidator(exact_date)]


def check_currency(values, fields):
    if isinstance(values, dict) and values.get("currency", "INR") != "INR":
        for field in fields:
            value = values.get(field)
            if isinstance(value, str) and re.search(r"₹|INR|lakh|crore", value, re.I):
                raise ValueError("INR, lakh, and crore amounts require INR currency.")
    return values


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, coerce_numbers_to_str=False)
    source_reference: Text | None = None


class Identity(Fact):
    legal_name: Name
    trading_name: Text | None = None
    registration_type: Text | None = None
    incorporation_date: CalendarDate | None = None
    commencement_date: CalendarDate | None = None
    trade_start_date: CalendarDate | None = None
    registered_address: Notes | None = None
    headquarters: Text | None = None
    operating_locations: Tags = Field(default_factory=list)
    country: Text | None = None
    industry: Text | None = None
    business_categories: Tags = Field(default_factory=list)
    description: Notes | None = None
    website: Text | None = None
    msme_status: Presence = "unknown"
    startup_status: Presence = "unknown"

    @model_validator(mode="after")
    def dates_and_website(self):
        for value in (self.incorporation_date, self.commencement_date, self.trade_start_date):
            if value and value > date.today():
                raise ValueError("Company dates must be today or earlier.")
        if self.website:
            from urllib.parse import urlsplit
            url = urlsplit(self.website)
            if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
                raise ValueError("Enter an http or https website URL.")
        return self


class Financial(Fact):
    financial_year: Annotated[str, Field(pattern=r"^\d{4}(?:-(?:\d{2}|\d{4}))?$")]
    period_start: CalendarDate
    period_end: CalendarDate
    total_turnover: Amount | None = None
    it_services_turnover: Amount | None = None
    maintenance_turnover: Amount | None = None
    software_development_turnover: Amount | None = None
    net_worth: Amount | None = None
    net_profit: Amount | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] = "INR"
    audited_status: Literal["audited", "unaudited", "unknown"] = "unknown"
    notes: Notes | None = None

    @model_validator(mode="before")
    @classmethod
    def amount_currency(cls, values):
        return check_currency(values, ("total_turnover", "it_services_turnover", "maintenance_turnover",
                                       "software_development_turnover", "net_worth", "net_profit"))

    @model_validator(mode="after")
    def validate_period(self):
        year, _, end = self.financial_year.partition("-")
        first_year = int(year)
        last_year = first_year + bool(end)
        if end and end not in {str(last_year), f"{last_year % 100:02d}"}:
            raise ValueError("Use consecutive years, such as 2016-17.")
        if (self.period_start.year, self.period_end.year) != (first_year, last_year) or self.period_start >= self.period_end:
            raise ValueError("Period dates must be ordered and match the financial year.")
        self.financial_year = f"{first_year}-{last_year}" if end else year
        for field in ("total_turnover", "it_services_turnover", "maintenance_turnover", "software_development_turnover"):
            value = getattr(self, field)
            if value is not None and value < 0:
                raise ValueError("Turnover cannot be negative.")
        return self


class Credential(Fact):
    issuing_authority: Text | None = None
    issue_date: CalendarDate | None = None
    expiry_date: CalendarDate | None = None
    verification_status: Review = "unverified"

    @model_validator(mode="after")
    def validate_dates(self):
        if self.issue_date and self.expiry_date and self.issue_date > self.expiry_date:
            raise ValueError("Expiry date must be on or after the issue date.")
        return self


class Certification(Credential):
    name: Name
    standard: Text | None = None
    version: Text | None = None
    level: Text | None = None
    certificate_number: Text | None = None
    scope: Notes | None = None


class Registration(Credential):
    registration_type: Name
    registration_number: Name


class Project(Fact):
    name: Name
    client: Name
    client_type: Name
    government_or_psu: Presence = "unknown"
    industry: Text | None = None
    location: Text | None = None
    contract_value: Amount | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] = "INR"
    start_date: CalendarDate
    completion_date: CalendarDate | None = None
    status: Literal["completed", "ongoing", "cancelled"]
    service_categories: Tags = Field(default_factory=list)
    technologies: Tags = Field(default_factory=list)
    scope: Notes | None = None
    devices_maintained: Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)] | None = None
    device_type: Text | None = None
    device_measurement: Literal["annual", "project_total", "unknown"] = "unknown"
    service_start: CalendarDate | None = None
    service_end: CalendarDate | None = None
    company_role: Text | None = None
    completion_certificate: Text | None = None
    work_order: Text | None = None
    notes: Notes | None = None

    @model_validator(mode="before")
    @classmethod
    def amount_currency(cls, values):
        return check_currency(values, ("contract_value",))

    @model_validator(mode="after")
    def validate_project(self):
        if self.status == "completed":
            if not self.completion_date or not self.start_date <= self.completion_date <= date.today():
                raise ValueError("Completed projects need a completion date between their start and today.")
        elif self.completion_date:
            raise ValueError("Only completed projects may have an actual completion date.")
        if self.service_start and self.service_end and self.service_start > self.service_end:
            raise ValueError("Service dates are out of order.")
        if self.contract_value is not None and self.contract_value < 0:
            raise ValueError("Contract value cannot be negative.")
        return self


class Workforce(Fact):
    effective_date: CalendarDate
    category: Name
    employee_count: Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]
    employment_type: Text | None = None
    qualification_category: Text | None = None
    skills: Tags = Field(default_factory=list)
    notes: Notes | None = None

    @model_validator(mode="after")
    def historical_snapshot(self):
        if self.effective_date > date.today():
            raise ValueError("A workforce snapshot cannot be in the future.")
        return self


class Declaration(Fact):
    declaration_type: Name
    effective_date: CalendarDate
    status: Literal["declared_clear", "declared_issue", "unknown"] = "unknown"
    verification_status: Review = "unverified"
    notes: Notes | None = None


class Capability(Fact):
    name: Name
    effective_date: CalendarDate | None = None
    description: Notes | None = None
    basis: Literal["self_declared", "documented", "project_experience"] = "self_declared"
    project_id: Annotated[int, Field(gt=0)] | None = None

    @model_validator(mode="after")
    def validate_basis(self):
        if self.basis == "project_experience" and not self.project_id:
            raise ValueError("Choose a project to support project experience.")
        if self.basis != "project_experience" and self.project_id:
            raise ValueError("A project reference belongs to the project experience basis.")
        return self


class ServiceCenter(Fact):
    location: Name
    service_type: Name
    status: Literal["operational", "planned", "closed", "unknown"] = "unknown"
    effective_from: CalendarDate | None = None
    effective_until: CalendarDate | None = None
    capabilities: Tags = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_dates(self):
        if self.effective_from and self.effective_until and self.effective_from > self.effective_until:
            raise ValueError("Effective dates are out of order.")
        return self


class EvidenceMetadata(Credential):
    category: Name


class EvidenceLink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: Annotated[int, Field(gt=0)]
    source_page: Annotated[int, Field(gt=0)] | None = None
    note: Text | None = None


MODELS = {
    "financials": Financial, "certifications": Certification, "projects": Project,
    "workforce": Workforce, "registrations": Registration, "declarations": Declaration,
    "capabilities": Capability, "service-centers": ServiceCenter,
}
