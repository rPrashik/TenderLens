"""Independent evaluator fixtures and reproduction of the nested citation loss."""

import pytest

from evidence_validator import validate_evidence
from evaluation import metrics, stages
from evaluation.llm_baseline import Eligibility, Generation, normalize, packets, request_schema
from evaluation.runner import prediction
from evaluation.schemas import Evidence, Item, Scope, TaskTruth, Truth
from pdf_ingestion import ExtractedPage
from schemas import DocumentChange, DocumentExtraction


SOURCE = "The bidder must have AMC turnover of more than INR 12 lakh."
CLAIM = "Bid submission deadline has been extended from 9 December 2026 at 15:30 to 22 December 2026 at 15:30."


def expected(value):
    return Truth(state="expected", values=[value])


def truth(*, page_scope=False):
    scope = Scope(kind="pages", pages=[2], complete=True) if page_scope else Scope(kind="document", complete=True)
    return TaskTruth(scope=scope, reviewed=True, items=[
        Item(id="financial", canonical="Maintenance turnover", reviewed=True,
             evidence=[Evidence(page=2, quote=SOURCE)],
             attributes={"numeric_value": expected(1200000), "operator": expected("greater_than")})])


def draft(reference, *, amount="INR 12 lakh", operator="greater_than"):
    return Eligibility(k="AMC turnover", c="financial", o=operator, m="mandatory", v=amount, r=[reference])


def inputs():
    pages = (ExtractedPage(2, SOURCE, False),)
    [packet] = list(packets(pages, {}, Generation()))
    return pages, packet


def test_live_wire_schema_requires_packet_specific_references():
    first = request_schema("eligibility", ["p2s1"])
    second = request_schema("eligibility", ["p3s1", "p3s2"])
    candidate = first["$defs"]["Eligibility"]
    assert "r" in candidate["required"]
    assert candidate["properties"]["r"]["minItems"] == 1
    assert candidate["properties"]["r"]["items"]["enum"] == ["p2s1"]
    assert second["$defs"]["Eligibility"]["properties"]["r"]["items"]["enum"] == ["p3s1", "p3s2"]


@pytest.mark.parametrize(("amount", "operator", "attribute", "accepted"), [
    ("INR 12 lakh", "greater_than", None, True),
    ("INR 12 lakh", "greater_than_or_equal", "operator", False),
    ("INR 13 lakh", "greater_than", "numeric_value", False),
    (None, "greater_than", "numeric_value", False),
])
def test_identity_is_independent_of_attributes_and_validation(amount, operator, attribute, accepted):
    pages, packet = inputs()
    row = normalize("eligibility", draft(packet[0]["id"], amount=amount, operator=operator), pages, {}, packet)
    score = stages.report("eligibility", truth(), [row], [row], pages, {}, include_draft=False)
    assert score["final"]["identification"]["tp"] == 1
    assert score["final"]["identification"]["precision"]["value"] == 1
    assert score["verified"]["identification"]["tp"] == int(accepted)
    assert score["final"]["evidence"]["quote_grounding_rate"]["value"] == 1
    for name, stats in score["raw"]["attributes"].items():
        assert stats["accuracy"]["value"] == int(attribute != name)


@pytest.mark.parametrize("refs", [[], ["p0s1"], ["p2s1", "p2s999"], ["p3s1"]])
def test_packet_provenance_allows_raw_identity_but_does_not_verify_missing_or_invented_ids(refs):
    pages, packet = inputs()
    candidate = draft(packet[0]["id"]).model_copy(update={"references": refs})
    row = normalize("eligibility", candidate, pages, {}, packet)
    score = stages.report("eligibility", truth(page_scope=True), [row], [row], pages, {}, include_draft=False)
    assert score["raw"]["identification"]["tp"] == 1
    assert score["verified"]["identification"]["tp"] == 0
    assert score["unsupported_rate"]["value"] == 1
    assert row["input_pages"] == [2]


def test_manually_counted_duplicates_unrelated_and_abstentions():
    pages, packet = inputs()
    valid = normalize("eligibility", draft(packet[0]["id"]), pages, {}, packet)
    unrelated = prediction("Network cabling", {"operator": "required"}, [{"page": 2, "quote": SOURCE}])
    score = stages.report("eligibility", truth(), [valid, valid, unrelated], [valid, valid, unrelated],
                          pages, {}, include_draft=False)
    counts = score["raw"]["identification"]
    assert (counts["tp"], counts["fp"], counts["fn"]) == (1, 2, 0)
    assert (counts["precision"]["value"], counts["recall"]["value"], counts["f1"]["value"]) == (1/3, 1, 1/2)
    assert score["counts"]["duplicates"] == 1
    absent = TaskTruth(scope=Scope(kind="document", complete=True), reviewed=True)
    abstained = metrics.evaluate("eligibility", absent, [], {})
    assert abstained["identification"]["fp"] == 0 and abstained["identification"]["recall"]["value"] is None
    wrong_page = prediction("AMC turnover", {}, [{"page": 1, "quote": SOURCE}], verified=True)
    assert stages.report("eligibility", truth(), [wrong_page], [wrong_page], pages, {},
                         include_draft=False)["verified"]["identification"]["tp"] == 0


@pytest.mark.parametrize(("page", "refs", "revised", "verified"), [
    (None, [(1, CLAIM)], "22 December 2026 at 15:30", True),
    (None, [(2, CLAIM)], "22 December 2026 at 15:30", False),
    (None, [(1, CLAIM), (2, CLAIM)], "22 December 2026 at 15:30", False),
    (None, [(1, CLAIM)], "23 December 2026 at 15:30", False),
    (2, [(1, CLAIM)], "22 December 2026 at 15:30", False),
])
def test_cdac_live_shape_still_requires_exact_source_and_values(page, refs, revised, verified):
    payload = {"change_type": "deadline", "field_name": "Bid submission deadline",
               "previous_value": "9 December 2026 at 15:30", "revised_value": revised, "evidence_quote": CLAIM,
               "source_references": [{"page": number, "quote": quote, "method": "text"} for number, quote in refs]}
    if page is not None:
        payload["source_page"] = page
    change = DocumentChange.model_validate(payload)
    result = validate_evidence(DocumentExtraction(document_type="corrigendum", changes=[change]),
                               (ExtractedPage(1, f"Historical fixture\n{CLAIM}", False),))
    assert bool(result.verified_changes) is verified
    if verified:
        assert result.verified_changes[0].revised_value == "2026-12-22T15:30:00"
