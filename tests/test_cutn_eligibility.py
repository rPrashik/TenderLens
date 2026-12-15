from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import ollama

from eligibility import extract_eligibility
from pdf_ingestion import ExtractedPage


def test_cutn_literal_recovery_survives_incomplete_structured_response():
    text = (Path(__file__).parent / "fixtures" / "cutn_qualification.txt").read_text(encoding="utf-8")
    annex, form = text.split("===PAGE===")
    pages = (ExtractedPage(9, annex + "\ne. The bidder must have at least 4 years of experience unless otherwise specified.\n", False),
             ExtractedPage(15, form, False))
    table = {15: ["12 | " + " ".join(form.strip().splitlines()[2:4]) + " | 2013-14 : 2014-15 : 2015-16 :"]}
    client = Mock(spec=ollama.Client)
    client.chat.return_value = ollama.ChatResponse(
        message=ollama.Message(role="assistant", content='{"criteria":[{"criterion_name":"Turnover","original_requirement":"Turnover"}]}'),
        done_reason="stop",
    )
    result = extract_eligibility(pages, client=client, tables=table)
    assert result.status == "partial"
    assert result.diagnostics["parsing_failures"] == 1
    assert result.diagnostics["structured_candidates"] == 0
    assert result.diagnostics["selected_page_numbers"] == [9]
    assert any(item.provenance == "fallback" for item in result.criteria)
    criteria = [item for item in result.criteria if item.requirement_type == "eligibility_criterion" and item.provenance == "deterministic"]
    assert len(criteria) == 5
    assert all(item.verification_status == "verified" for item in criteria)
    turnover = next(item for item in criteria if item.category == "financial")
    assert (turnover.numeric_value, turnover.operator, turnover.currency, turnover.frequency) == (
        Decimal("3000000"), "greater_than", "INR", "annual",
    )
    assert turnover.clause_reference == "b."
    assert "ending 31st March 2016" in turnover.measurement_period
    capacity = next(item for item in criteria if item.unit == "computers")
    assert capacity.operator == "greater_than_or_equal"
    assert "in Delhi" in capacity.original_requirement
    assert "each Department/PSU" in capacity.aggregation_method
    form_fields = [item for item in result.criteria if item.requirement_type == "application_form_field"]
    assert len(form_fields) == 1 and form_fields[0].numeric_value is None
    assert {ref.source for ref in form_fields[0].evidence_quotes} == {"text", "table"}
    assert any(item.requirement_type == "supporting_document" for item in result.criteria)
