"""Independent fictional development fixtures. No frozen challenge inputs."""

from decimal import Decimal

import pytest

from assessment_engine import assess
from eligibility import Draft, extract_eligibility, verify
from pdf_ingestion import ExtractedPage
from qualification_reliability import compliance, financial_basis, preaward_wording, table_requirements, waiver
from test_assessment import criterion, fact, inputs, outcome


def make_page(clause):
    return (ExtractedPage(1, "Eligibility Criteria:\n1. " + clause, False),)


@pytest.mark.parametrize(("clause", "method", "periods", "passing"), [
    ("Meanway's bidder must show average annual turnover of at least INR 8 crore over three financial years.", "average", 3, None),
    ("Blue Valley's bidder must have annual turnover exceeding INR 20 lakh in each of four preceding financial years.", "each", 4, None),
    ("Cedar's bidder must have turnover of at least INR 50 lakh in any two of the last three financial years.", "qualifying_years", 3, 2),
    ("The supplier needs cumulative turnover of at least INR 73 lakh over three financial years.", "cumulative", 3, None),
    ("The bidder must have turnover in any one applicable financial year.", "qualifying_years", None, 1),
    ("The bidder needs average and cumulative turnover for four financial years.", "unresolved", 4, None),
])
def test_distinct_financial_bases(clause, method, periods, passing):
    basis = financial_basis(clause)
    assert (basis.method, basis.period_count, basis.qualifying_count) == (method, periods, passing)


def test_category_exclusion_is_not_accepted_as_total_turnover():
    clause = "The bidder must have turnover from fiber installation excluding equipment resale."
    requirement = criterion("Total turnover", "financial", clause, operator="greater_than_or_equal",
                            numeric_value="5000000", currency="INR")
    assert outcome(requirement)["outcome"] == "requires_review"
    basis = financial_basis(clause + " during the last two financial years.")
    assert basis.revenue_scope == "fiber installation"
    assert "equipment resale" in basis.excluded_revenue


def test_any_two_years_assessment_counts_passes_and_does_not_count_missing_data():
    clause = "The bidder must have turnover of at least INR 50 lakh in any two of the last three financial years."
    basis = financial_basis(clause)
    requirement = criterion("Total turnover", "financial", clause, operator="greater_than_or_equal",
                            numeric_value="5000000", currency="INR", measurement_period=basis.source, financial_basis=basis)
    def history(year, value):
        return fact(year, "financials", period_start=f"{year}-04-01", period_end=f"{year+1}-03-31",
                    total_turnover=value, currency="INR")
    yes = history(2013, "5000000")
    also = history(2014, "5000000.0000001")
    no = history(2015, "4999999")
    assert outcome(requirement, yes, also, no)["outcome"] == "met"
    assert outcome(requirement, yes, no)["outcome"] == "insufficient_information"
    assert outcome(requirement, yes, history(2014, "4000000"), no)["outcome"] == "not_met"
    assert outcome(requirement, yes, also, no)["evidence_readiness"] != "verified"


def test_table_minimum_requires_both_header_and_row_and_does_not_read_blank_forms():
    tables = {1: ["Qualification Parameter | Minimum Requirement | Supporting Evidence",
                  "Annual turnover | INR 6.75 crore for the latest completed financial year | audited accounts"]}
    pages = (ExtractedPage(1, "Supplier qualification matrix", False),)
    [proposal] = table_requirements(pages, tables)
    accepted = verify(proposal, pages, 1, tables)
    assert accepted.numeric_value == Decimal("67500000") and accepted.verification_status == "verified"
    assert all(ref.source == "table" for ref in accepted.evidence_quotes)
    row_only = verify(proposal.model_copy(update={"evidence_quotes": proposal.evidence_quotes[1:]}), pages, 1, tables)
    assert row_only.verification_status == "manual_review"
    assert "header" in row_only.review_reason
    assert table_requirements((ExtractedPage(1, "Application Form", False),), tables) == []


def test_table_footnote_is_preserved_and_restricts_verification():
    pages = (ExtractedPage(1, "* Registered startups are exempt from turnover upon registration evidence.", False),)
    tables = {1: ["Qualification Parameter | Minimum Requirement",
                  "Annual turnover | INR 9 lakh for the latest financial year*"]}
    [draft] = table_requirements(pages, tables)
    assert any(ref.quote.startswith("* Registered") for ref in draft.evidence_quotes)
    row = verify(draft, pages, 1, tables)
    assert row.waiver.scope == "turnover" and row.waiver.proof_required
    assert row.verification_status == "manual_review"


@pytest.mark.parametrize(("words", "action", "scope"), [
    ("Registered MSMEs are exempt from turnover if they submit a valid registration certificate.", "full", "turnover"),
    ("Startup relaxation is reduced to INR 7 lakh for turnover upon registration evidence.", "partial", "turnover"),
    ("Government organizations are exempt from EMD upon documentary evidence.", "full", "emd"),
    ("No exemption is permitted for experience.", "none", "experience"),
    ("Registered startups are exempt unless the buyer decides otherwise.", "unresolved", "unspecified"),
])
def test_waiver_scope_is_explicit_and_never_inferred(words, action, scope):
    value = waiver(words)
    assert (value.action, value.scope) == (action, scope)


def test_unsupported_relaxation_and_unverified_claim_cannot_bypass_the_requirement():
    words = "Required annual turnover is at least INR 12 lakh. Startup relaxation is reduced to INR 7 lakh for turnover upon registration evidence."
    row = criterion("Annual turnover", "financial", words, operator="greater_than_or_equal", numeric_value="1200000", currency="INR")
    assert outcome(row)["outcome"] == "requires_review"
    value = waiver(words)
    assert value.proof_required and value.revised_threshold == "INR 7 lakh"


def test_post_award_staffing_is_excluded_and_current_staffing_is_a_qualification():
    after = "The successful bidder shall deploy ten engineers within fifteen days of award."
    current = "The bidder must currently employ at least nine qualified engineers."
    assert preaward_wording(after) is None
    result = extract_eligibility(make_page(after), rules_only=True)
    assert not [row for row in result.criteria if row.requirement_type == "eligibility_criterion"]
    result = extract_eligibility(make_page(current), rules_only=True)
    assert any(row.canonical_identity == "employee_count" and row.numeric_value == 9 for row in result.criteria)
    simulated = criterion("Employee count", "workforce", after, operator="greater_than_or_equal", numeric_value="10", unit="engineers")
    assert assess(inputs([simulated]))["results"][0]["outcome"] == "not_applicable"


def test_institutional_subset_keeps_named_psu_scope():
    clause = "The bidder must have at least six years of relevant experience, including at least three years of experience with PSUs."
    result = extract_eligibility(make_page(clause), rules_only=True)
    subset = next(row for row in result.criteria if row.qualification_relation)
    assert subset.qualification_relation.parent_identity == "relevant_experience"
    assert subset.qualification_relation.organization_scope == "PSUs" and subset.numeric_value == 3
    assert outcome(subset)["outcome"] == "requires_review"


def test_negative_compliance_records_authority_and_period_without_treating_proof_as_status():
    value = compliance("The bidder must not be debarred by the Arbor regulator within the last three years; attach a declaration.")
    assert value.prohibited == "debarred"
    assert value.authority == "the Arbor regulator" and "three years" in value.period and value.declaration_required
    assert compliance("The bidder must submit a declaration of whether it has been debarred.") is None


def test_misrepresented_year_window_and_partial_source_are_withheld():
    wording = "The bidder must show average annual turnover of at least INR 6 crore over four financial years."
    draft = Draft(criterion_name="Average annual turnover", category="financial", operator="greater_than_or_equal",
                  mandatory_status="mandatory", original_requirement="average annual turnover of at least INR 6 crore",
                  original_numeric_value="INR 6 crore", evidence_quotes=[{"page": 1, "quote": wording}])
    claim = verify(draft, make_page(wording), 1)
    assert claim.verification_status == "manual_review"
    assert "omits a financial period" in claim.review_reason


def test_release_code_preflight_does_not_require_reading_annotation_lock():
    from evaluation.freeze import release_snapshot

    class Sealed:
        def load(self):
            pytest.fail("Code preflight must not read the annotation lock")

    lock = release_snapshot(Sealed(), {"digest": "fixture"}, code_only=True)
    assert lock["release"] == "phase3c7"
    assert "dataset_manifest_hash" not in lock and "annotations" not in lock
    assert "qualification_reliability.py" in lock["extraction_fingerprints"]
