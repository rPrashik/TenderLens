"""Build a disposable workspace exclusively from fictional source text."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pymupdf

from assessment_store import start
from company_demo import import_demo
from company_store import CompanyStore
from database import TenderDatabase
from document_requirements import extract_requirements
from eligibility import extract_eligibility
from eligibility_store import save_run, source_analysis
from evidence_validator import validate_evidence
from pdf_ingestion import ingest_pdf
from readiness_store import generate_tasks, readiness_start, save_extraction
from schemas import DocumentChange, DocumentClassification, DocumentExtraction


TITLE = "Campus IT Support Services"
TENDER_CODE = "FICTIONAL-IT-001"
AGENCY = "Example Lakeside Institute"
TENDER_LINES = (
    f"Tender title: {TITLE}",
    f"Tender ID: {TENDER_CODE}",
    f"Issuing organization: {AGENCY}",
)
SAMPLE_LINES = (
    *TENDER_LINES,
    "Eligibility Criteria",
    "The bidder must have at least INR 30 lakh turnover for the financial year ending 31 March 2017.",
    "Documents to be submitted",
    "The bidder must submit a copy of its incorporation certificate.",
)


def _save_pdf(database, uploads, name, lines, extraction):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((52, 66), "\n".join(lines), fontsize=11)
        stored = ingest_pdf(pdf.tobytes(), uploads)
    document = database.save_document(stored.sha256, name, stored.path)
    analysis = database.save_analysis(
        document, "Fictional demo", validate_evidence(extraction, stored.pages, [])
    )
    return document, analysis, stored.pages


def build_workspace(directory: Path):
    database = TenderDatabase(directory / "demo.db")
    uploads = directory / "pdf"
    database.initialize()
    import_demo(CompanyStore(database))
    now = datetime.now(timezone.utc).replace(hour=10, minute=30, second=0, microsecond=0)
    original = (now + timedelta(days=10)).isoformat()
    revised = (now + timedelta(days=17)).isoformat()
    document, analysis, pages = _save_pdf(database, uploads, "fictional-tender.pdf", SAMPLE_LINES, DocumentExtraction(
        document_type="tender", tender_id=TENDER_CODE, tender_title=TITLE, issuing_organization=AGENCY,
        classification=DocumentClassification(document_type="tender", source_page=1, evidence_quote=TENDER_LINES[0]),
    ))
    tender = database.register_tender(TENDER_CODE, TITLE, AGENCY, original, analysis_id=analysis)
    source = source_analysis(database, document)
    eligibility = save_run(database, source, "demo-eligibility", "Rules", extract_eligibility(pages, rules_only=True))
    start(database, tender, eligibility, "demo-assessment")
    requirements = save_extraction(database, source, "demo-requirements", extract_requirements(pages, ask_model=False))
    readiness = readiness_start(database, tender, requirements, "demo-readiness")
    generate_tasks(database, tender, readiness)
    quote = f"Bid submission deadline extended from {original} to {revised}."
    corrigendum, _, _ = _save_pdf(database, uploads, "fictional-corrigendum.pdf", ("Corrigendum", quote), DocumentExtraction(
        document_type="corrigendum", tender_id=TENDER_CODE, changes=[DocumentChange(
            change_type="deadline", field_name="Bid submission deadline", previous_value=original,
            revised_value=revised, source_page=1, evidence_quote=quote,
        )],
    ))
    database.link_corrigendum(corrigendum, tender)
    return database, uploads
