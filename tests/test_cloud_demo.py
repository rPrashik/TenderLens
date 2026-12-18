import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from cloud import groq
from cloud.main import create_demo_app
from cloud.sample import AGENCY, TENDER_CODE, TITLE


@pytest.fixture
def demo(tmp_path):
    (tmp_path / "index.html").write_text("<main>TenderLens React</main>", encoding="utf-8")
    with TestClient(create_demo_app(tmp_path), base_url="https://tenderlens.example") as client:
        yield client


def test_react_routes_and_fictional_workspace(demo):
    assert "TenderLens React" in demo.get("/watchlist").text
    assert demo.get("/assets/missing.js").status_code == 404
    assert demo.get("/api/missing").status_code == 404
    assert demo.get("/api/tenders").json()[0]["tender_id"] == TENDER_CODE
    assert demo.get("/api/documents/1/pdf").content.startswith(b"%PDF")
    assert TITLE in demo.get("/api/documents/1/pages/1").json()["text"]
    assert demo.get("/api/documents/1/pages/1/image").content.startswith(b"\x89PNG")
    assert demo.get("/api/amendments/1/impact").status_code == 200
    for path in ("eligibility/tenders/1/runs", "assessments/tenders/1/runs",
                 "document-readiness/tenders/1/assessments", "checklist"):
        assert demo.get("/api/" + path).json()


def test_visitors_cannot_write_or_upload(demo):
    original = demo.get("/api/tenders").json()
    assert demo.post("/api/documents", files={"file": ("private.pdf", b"private")}).status_code == 403
    assert demo.post("/api/tenders", json={"tender_id": "PRIVATE"}).status_code == 403
    assert demo.post("/api/amendments/1/apply", json={}).status_code == 403
    assert demo.get("/api/tenders").json() == original
    database = demo.app.state.services.database
    with database.connect() as connection, pytest.raises(sqlite3.OperationalError, match="readonly"):
        connection.execute("DELETE FROM tenders")


def test_sample_groq_only_uses_fictional_text_and_returns_grounded_values(demo, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "mock-private-value")
    def post(url, *, headers, json, timeout):
        assert url == "https://api.groq.com/openai/v1/chat/completions"
        assert headers["Authorization"] == "Bearer mock-private-value"
        assert TENDER_CODE in json["messages"][1]["content"]
        return httpx.Response(200, request=httpx.Request("POST", url), json={"choices": [{"message": {
            "content": groq.SampleMetadata(tender_id=TENDER_CODE, tender_title="Invented title",
                                           issuing_organization=AGENCY).model_dump_json()
        }}]})
    monkeypatch.setattr(groq.httpx, "post", post)
    assert demo.post("/api/demo/analyze", json={"text": "private input"}).status_code == 422
    assert demo.post("/api/demo/analyze", json={}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    response = demo.post("/api/demo/analyze", json={})
    assert response.status_code == 200
    assert response.json()["evidence"]["tender_id"]["page"] == 1
    assert response.json()["review_required"] == ["tender_title"]
    assert "mock-private-value" not in response.text + demo.get("/api/health").text


def test_missing_key_leaves_saved_workflow_usable(demo, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert demo.get("/api/health").json()["model_ready"] is False
    assert demo.post("/api/demo/analyze", json={}).status_code == 503
    assert demo.get("/api/analysis/1/runs").status_code == 200


@pytest.mark.parametrize("failure, expected", [("timeout", 504), ("rate_limit", 429), ("malformed", 502)])
def test_cloud_provider_errors(demo, monkeypatch, failure, expected):
    monkeypatch.setenv("GROQ_API_KEY", "mock-private-value")
    def post(url, **_):
        if failure == "timeout":
            raise httpx.ReadTimeout("mock-private-value")
        request = httpx.Request("POST", url)
        if failure == "rate_limit":
            return httpx.Response(429, request=request, headers={"Retry-After": "6"})
        return httpx.Response(200, request=request, json={"choices": []})
    monkeypatch.setattr(groq.httpx, "post", post)
    response = demo.post("/api/demo/analyze", json={})
    assert response.status_code == expected
    if expected == 429:
        assert response.headers["Retry-After"] == "6"
    assert "mock-private-value" not in response.text
