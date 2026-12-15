from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

import pymupdf
import pytest

from eligibility import extract_eligibility, extract_tables
from pdf_ingestion import read_open_pdf
from table_cache import TableCache


def test_cache_isolated_and_recovers_from_corruption(tmp_path):
    key = "a" * 64
    cache = TableCache(tmp_path, key)
    cache.put(1, ["one"])
    assert cache.get(1) == ["one"]
    assert cache.get(2) is None
    assert TableCache(tmp_path, "b" * 64).get(1) is None
    assert TableCache(tmp_path, key, version="next").get(1) is None
    assert TableCache(tmp_path, key, configuration="next").get(1) is None
    (cache.directory / "1.json").write_text("{", encoding="utf-8")
    assert cache.get(1) is None
    cache.put(1, [])
    assert cache.get(1) == []


def test_concurrent_writers_leave_a_complete_cache_entry(tmp_path):
    cache = TableCache(tmp_path, "a" * 64)
    results = [[str(i)] * 100 for i in range(12)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda rows: cache.put(1, rows), results))
    assert cache.get(1) in results
    assert not list(cache.directory.glob("*.tmp"))


def test_table_only_requirements_survive_repeated_processing(tmp_path):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        for y in (50, 80, 110):
            page.draw_line((50, y), (350, y))
        for x in (50, 220, 350):
            page.draw_line((x, 50), (x, 110))
        for x, y, text in [(55, 68, "Eligibility Criteria"), (225, 68, "Threshold"),
                           (55, 98, "Minimum turnover"), (225, 98, "INR 10 crore")]:
            page.insert_text((x, y), text)
        data = pdf.tobytes()
    cache = TableCache(tmp_path, sha256(data).hexdigest())
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        pages = read_open_pdf(pdf, transitions=False)
        cold, warm = {}, {}
        rows = extract_tables(pdf, pages, cache=cache, diagnostics=cold)
        assert any(row.startswith("Minimum turnover") and row.endswith("INR 10 crore") for row in rows[1])
        assert extract_tables(pdf, pages, cache=cache, diagnostics=warm) == rows
        assert cold["table_pages_processed"] == 1
        assert warm == {"table_cache_hits": 1, "table_cache_misses": 0, "table_pages_processed": 0}


def test_cutn_preserves_eligibility_and_form_evidence_when_local_pdf_is_available(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = root / "uploads" / "f8fdbf17ec61b9868498f268f853b49fd1b10f0c0010211aa797f5b95b09b4ab.pdf"
    if not source.exists():
        pytest.skip("CUTN source PDF is available only in local uploads")
    data = source.read_bytes()
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        pages = read_open_pdf(pdf, transitions=False)
        tables = extract_tables(pdf, pages, cache=TableCache(tmp_path, sha256(data).hexdigest()))
    result = extract_eligibility(pages, tables=tables, rules_only=True)
    page_nine = [row for row in result.criteria if row.requirement_type == "eligibility_criterion" and 9 in row.source_pages]
    assert len(page_nine) == 5
    assert {row.criterion_name for row in page_nine} == {
        "Firm or company registration", "Trade experience", "Maintenance turnover",
        "Previous maintenance experience", "On-site maintenance expertise",
    }
    assert all(row.verification_status == "verified" for row in page_nine)
    assert any(row.requirement_type == "application_form_field" and any(ref.page == 15 for ref in row.evidence_quotes)
               for row in result.criteria)
