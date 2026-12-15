"""Isolated FastAPI server for browser tests with a deterministic Ollama response."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from schemas import DocumentChange, DocumentExtraction, MetadataCandidate, MetadataEvidence  # noqa: E402
from eligibility import Draft, Quote, Result, verify  # noqa: E402
from tender_api import services  # noqa: E402
from tender_api.main import create_app  # noqa: E402


def fixture_model(pages, **options):
    if "SYNTHETIC CORRIGENDUM" in pages[0].text:
        return DocumentExtraction(document_type="corrigendum", tender_id="ELIG-BROWSER"), []
    options["on_stage"]("Classifying document")
    options["on_stage"]("Extracting structured information")
    if "Eligibility Criteria" in pages[0].text:
        candidate = MetadataCandidate(original_value="Eligibility Criteria", normalized_value="Eligibility test tender",
                                      source_page=1, evidence_quote="Eligibility Criteria", method="deterministic")
        return DocumentExtraction(document_type="tender", tender_id="ELIG-BROWSER", tender_title="Eligibility test tender",
                                  metadata_evidence={"tender_title": MetadataEvidence(status="verified", candidates=[candidate])}), []
    quote = "Bid submission deadline has been extended from 9 December 2026 at 15:30 to 22 December 2026 at 15:30."
    return DocumentExtraction(
        document_type="corrigendum", tender_id="DEMO-CLOUD-01", changes=[
            DocumentChange(
                field_name="Bid submission deadline", previous_value="2026-12-09T15:30:00",
                revised_value="2026-12-22T15:30:00", source_page=2, evidence_quote=quote,
            )
        ],
    ), []


def fixture_eligibility(pages, **options):
    options["on_stage"]("Verifying eligibility evidence")
    quote = "The bidder must have at least INR 10 crore turnover for the financial year ending 31 March 2017."
    criterion = verify(Draft(
        criterion_name="Minimum turnover", category="financial", original_requirement=quote,
        original_numeric_value="INR 10 crore", operator="greater_than_or_equal",
        mandatory_status="mandatory", measurement_period="financial year ending 31 March 2017",
        evidence_quotes=[Quote(page=2, quote=quote)],
    ), pages, 1)
    return Result(criteria=[criterion], status="complete", notices=[], diagnostics={})


if __name__ == "__main__":
    services.extract_document = fixture_model
    services.extract_eligibility = fixture_eligibility
    with TemporaryDirectory(prefix="tenderlens-browser-") as directory:
        path = Path(directory)
        uvicorn.run(create_app(path / "test.db", path / "uploads"), host="127.0.0.1", port=8769)
