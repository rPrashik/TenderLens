from pathlib import Path

import pytest

from pdf_ingestion import ExtractedPage, extract_pages
from schemas import DetailedExtraction
from tender_metadata import inspect_metadata, resolve_metadata


def parse(*texts, proposal=None):
    pages = tuple(ExtractedPage(i, text, False) for i, text in enumerate(texts, 1))
    return resolve_metadata(inspect_metadata(pages), pages, proposal)


@pytest.mark.parametrize("label", [
    "Tender ID", "Tender No.", "Tender Enquiry No.", "Tender Reference Number",
    "NIT No.", "RFP No.", "Ref. No.",
])
def test_tender_reference_labels(label):
    values, evidence = parse(f"{label}: 36/2016-17")
    assert values["tender_id"] == "36/2016-17"
    assert evidence["tender_id"].candidates[0].evidence_quote == f"{label}: 36/2016-17"


def test_schedule_distinguishes_dates_durations_and_organizations():
    values, evidence = parse(
        "Central University of Tamil Nadu, India, invites tenders.\nIssue date: 10.02.2017\n"
        "Published on: 11/02/2017\nPre-bid meeting: 21 February 2017 11:00 hrs\n"
        "Last date for sale: 02-03-2017 at 3:00 PM\nBid submission deadline: 03-Mar-2017 at 15:00 hrs\n"
        "Technical bid opening: 03.03.2017 at 16:00:15\nFinancial bid opening: 17/03/2017\n"
        "Bid validity: 180 days from submission\nContract period of 12 months",
        "Past experience for Acme Training Corporation is acceptable.",
    )
    assert values == {
        "issuing_organization": "Central University of Tamil Nadu", "document_date": "2017-02-10",
        "publication_date": "2017-02-11", "pre_bid_meeting_date": "2017-02-21T11:00:00",
        "download_deadline": "2017-03-02T15:00:00", "bid_submission_deadline": "2017-03-03T15:00:00",
        "technical_bid_opening": "2017-03-03T16:00:15", "financial_bid_opening": "2017-03-17",
        "bid_validity_period": "180 days", "contract_duration": "12 months",
    }
    assert all(evidence[field].status == "verified" for field in values)


def test_conflicts_and_ambiguous_dates_require_review():
    values, evidence = parse(
        "Issued by: First University\nBid submission deadline: 2026-12-09 at 15:00\nIssue date: 02.03.2026",
        "Issued by: Second University\nBid submission deadline: 2026-12-09 at 16:00",
    )
    assert not values
    assert evidence["issuing_organization"].status == "conflicting"
    assert evidence["bid_submission_deadline"].status == "conflicting"
    assert evidence["document_date"].status == "requires_review"
    assert [item.source_page for item in evidence["bid_submission_deadline"].candidates] == [1, 2]


def test_relative_duration_and_incidental_issuer_are_not_verified():
    relative = "180 days from the last date of submission"
    values, evidence = parse(
        f"Bid validity is {relative}.\nPrior experience with First University.",
        proposal=DetailedExtraction(document_type="tender", bid_submission_deadline=relative,
                                    issuing_organization="First University", tender_id="MADE-UP"),
    )
    assert values == {"bid_validity_period": "180 days"}
    assert evidence["bid_submission_deadline"].status == "requires_review"
    assert evidence["issuing_organization"].status == "requires_review"
    assert evidence["tender_id"].status == "missing"


def test_cutn_original_metadata_when_local_pdf_is_available():
    root = Path(__file__).resolve().parents[1]
    pdf = next((root / "uploads").glob("f8fdbf17ec61b9868498f268f853b49fd1b10f0c0010211aa797f5b95b09b4ab.pdf"), None)
    if pdf is None:
        pytest.skip("CUTN source PDF is available only in local uploads")
    pages = extract_pages(pdf.read_bytes())
    values, evidence = resolve_metadata(inspect_metadata(pages), pages)
    assert values["tender_id"] == "36/2016-17"
    assert values["issuing_organization"] == "Central University of Tamil Nadu"
    assert values["document_date"] == "2017-02-10"
    assert "Annual Maintenance Contract" in values["tender_title"]
    assert values["bid_validity_period"] == "180 days"
    assert evidence["bid_validity_period"].candidates[0].source_page == 4
    for key, times in {
        "bid_submission_deadline": ["15:00:00", "16:00:00"],
        "technical_bid_opening": ["16:00:00", "17:00:00"],
    }.items():
        assert key not in values
        assert evidence[key].status == "conflicting"
        assert [(c.source_page, c.normalized_value) for c in evidence[key].candidates] == [
            (i, "2017-03-03T" + time) for i, time in enumerate(times, 1)
        ]
