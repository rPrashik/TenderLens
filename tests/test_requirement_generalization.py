"""Independent synthetic procurement examples for the semantic matcher and parser."""

import pytest

from eligibility import verify
from evaluation import metrics
from evaluation.runner import prediction
from evaluation.schemas import Evidence, Item, Scope, TaskTruth, Truth
from pdf_ingestion import ExtractedPage
from qualification_sections import clauses, continued_table_rows, explicit_requirements
from requirement_ontology import identity


@pytest.mark.parametrize(("positive", "negative", "expected"), [
    ("Experience in comparable services", "general business experience", "similar_work_experience"),
    ("experience in relevant trade", "general business experience", "relevant_trade_experience"),
    ("Proper office in Pune", "service centre in Pune", "registered_office_location"),
    ("average annual turnover", "annual turnover", "average_annual_turnover"),
    ("maintenance turnover", "annual turnover", "maintenance_turnover"),
])
def test_taxonomy_preserves_distinctions(positive, negative, expected):
    assert identity(positive) == expected
    assert identity(negative) != expected


def page(number, text):
    return ExtractedPage(number, text, False)


@pytest.mark.parametrize(("word", "logical"), [("and", "AND"), ("or", "OR")])
def test_tax_registrations_and_alternative_certifications_are_atomic(word, logical):
    pages = (page(1, f"Eligibility Criteria:\n1. The bidder must possess PAN {word} GST registration.\n"
                  f"2. The bidder must hold ISO 9001 {word} ISO 27001."),)
    rows = explicit_requirements(pages)
    assert [row.canonical_identity for row in rows] == ["gst_registration", "pan_registration", "certification", "certification"]
    assert {row.text_value for row in rows[-2:]} == {"ISO 9001", "ISO 27001"}
    assert all(row.logical_group.operator == logical for row in rows)
    assert rows[0].evidence_quotes == rows[1].evidence_quotes
    assert all(verify(row, pages, index).verification_status == "verified" for index, row in enumerate(rows))


def test_compound_financial_thresholds_keep_subject_and_operator():
    pages = (page(1, "Eligibility Criteria:\n1. The bidder must show annual turnover of at least INR 15 lakh "
                  "and net worth of more than INR 3 lakh."),)
    rows = [verify(row, pages, number) for number, row in enumerate(explicit_requirements(pages))]
    assert [(row.canonical_identity, row.numeric_value, row.operator) for row in rows] == [
        ("annual_turnover", 1500000, "greater_than_or_equal"), ("net_worth", 300000, "greater_than")]
    assert all(row.logical_group.operator == "AND" for row in rows)


def test_cross_page_nested_experience_keeps_original_fragments_and_stops_at_next_section():
    pages = (page(2, "Chapter copy\nEligibility Criteria:\n1. The bidder must have a minimum of three (3) years of experience in"),
             page(3, "Chapter copy\nPage 3 of 5\nproviding infrastructure AMC after registration, including at least one year of "
                  "experience with Government Departments.\n2. The bidder must not be blacklisted.\nC. SELECTION PROCESS:\n"
                  "3. The bidder must hold ISO 9001."))
    rows = explicit_requirements(pages)
    assert [row.canonical_identity for row in rows] == ["maintenance_experience", "government_experience", "non_blacklisting"]
    overall, subset, prohibition = [verify(row, pages, index) for index, row in enumerate(rows)]
    assert (overall.numeric_value, subset.numeric_value, prohibition.operator) == (3, 1, "prohibited")
    assert overall.measurement_period == "after registration"
    assert overall.source_pages == [2, 3]
    assert subset.qualification_relation.parent_identity == "maintenance_experience"
    assert "Government Departments" in subset.qualification_relation.organization_scope
    assert len(clauses(pages)) == 2


def test_ambiguity_proof_and_disjoint_pages_do_not_gain_semantic_claims():
    pages = (page(1, "Eligibility Criteria:\n1. The bidder must have at least three years of experience in AMC. "
                  "Including at least one year with qualifying clients.\n2. The bidder must submit PAN proof.\n"
                  "3. The bidder must disclose whether it has been blacklisted."),)
    rows = explicit_requirements(pages)
    assert [row.canonical_identity for row in rows] == ["maintenance_experience"]
    separated = (page(1, "Eligibility Criteria:\n1. The bidder must have"), page(3, "PAN registration."))
    assert not explicit_requirements(separated)


def test_explicit_table_continuation_retains_both_rows_only_when_bounded():
    tables = {1: ["1 | Qualification | At least two years"], 2: [" | AMC work | Government agencies"]}
    assert list(continued_table_rows((page(1, "Requirements"), page(2, "Table continued")), tables)) == [
        ((1, tables[1][0]), (2, tables[2][0]))]
    assert not list(continued_table_rows((page(1, "Requirements"), page(2, "Unrelated table")), tables))


def test_grounded_context_changes_identity_without_changing_threshold_or_duplicating_match():
    quote = "The bidder must have at least three years in the same kind of work."
    item = Item(id="work", canonical="Similar work experience", reviewed=True, evidence=[Evidence(page=1, quote=quote)],
                attributes={"numeric_value": Truth(state="expected", values=[3])})
    truth = TaskTruth(scope=Scope(kind="document", complete=True), items=[item], reviewed=True)
    candidate = prediction("Minimum bidder experience", {"numeric_value": 5}, [{"page": 1, "quote": quote}])
    wrong = prediction("General business experience", {"numeric_value": 3}, [{"page": 1, "quote": quote}])
    assert metrics.evaluate("eligibility", truth, [candidate], {1: quote})["identification"]["tp"] == 0
    result = metrics.evaluate("eligibility", truth, [candidate, candidate, wrong], {1: quote}, matcher="semantic-v2")
    assert result["identification"]["tp"] == 1 and result["identification"]["fp"] == 2
    assert result["attributes"]["numeric_value"]["accuracy"]["value"] == 0
    assert metrics.evaluate("eligibility", truth, [], {1: quote}, matcher="semantic-v2")["identification"]["fn"] == 1
    assert metrics.evaluate("eligibility", truth, [wrong], {1: quote}, matcher="semantic-v2")["identification"]["tp"] == 0


def test_a_compound_label_does_not_satisfy_either_atomic_registration():
    quote = "The bidder must possess PAN and GST registration."
    items = [Item(id=name, canonical=name, evidence=[Evidence(page=1, quote=quote)], reviewed=True)
             for name in ("PAN registration", "GST registration")]
    truth = TaskTruth(scope=Scope(kind="document", complete=True), reviewed=True, items=items)
    joined = prediction("PAN and GST registration", {}, [{"page": 1, "quote": quote}])
    assert metrics.evaluate("eligibility", truth, [joined], {1: quote}, matcher="semantic-v2")["identification"]["tp"] == 0


def test_semantic_matcher_rejects_duplicate_certificates_and_keeps_distinct_certificates():
    quote = "The bidder must hold ISO 9001 and ISO 27001."
    items = [Item(id=certificate, canonical=f"Required certification {certificate}", evidence=[Evidence(page=1, quote=quote)],
                  reviewed=True, attributes={"text_value": Truth(state="expected", values=[certificate])})
             for certificate in ("ISO 9001", "ISO 27001")]
    scope = TaskTruth(scope=Scope(kind="document", complete=True), reviewed=True, items=items)
    p1 = prediction("Required certification ISO 9001", {"text_value": "ISO 9001", "criterion_id": "E1"}, [{"page": 1, "quote": quote}])
    p1_copy = p1 | {"attributes": p1["attributes"] | {"criterion_id": "E2"}}
    p2 = prediction("Required certification ISO 27001", {"text_value": "ISO 27001"}, [{"page": 1, "quote": quote}])
    missing = metrics.evaluate("eligibility", scope, [p1, p1_copy], {1: quote}, matcher="semantic-v2.1")
    assert missing["identification"]["tp"] == 1 and missing["identification"]["fn"] == 1
    assert missing["duplicates"]["numerator"] == 1
    complete = metrics.evaluate("eligibility", scope, [p1, p2], {1: quote}, matcher="semantic-v2.1")
    assert complete["identification"]["tp"] == 2
