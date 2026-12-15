from time import sleep

from fastapi.testclient import TestClient
import pymupdf

from schemas import DocumentChange, DocumentExtraction
from tender_api.main import create_app
from tender_api import main, services


TENDER_ID = "2026_DIT_929273_1"
QUOTE = "Bid submission deadline has been extended from 9 December 2026 at 15:30 to 22 December 2026 at 15:30."
PREVIOUS = "2026-12-09T15:30:00"
REVISED = "2026-12-22T15:30:00"


def _pdf():
    with pymupdf.open() as doc:
        doc.new_page()
        doc.new_page().insert_text((40, 60), QUOTE, fontsize=9)
        return doc.tobytes()


def test_api_local_workflow_and_deduplication(tmp_path, monkeypatch):
    def extract(pages, **options):
        options["on_stage"]("Classifying document")
        options["on_stage"]("Extracting structured information")
        return DocumentExtraction(document_type="corrigendum", tender_id=TENDER_ID, changes=[
            DocumentChange(field_name="Bid submission deadline", previous_value=PREVIOUS, revised_value=REVISED,
                           source_page=2, evidence_quote=QUOTE),
        ]), []

    monkeypatch.setattr(services, "extract_document", extract)
    app = create_app(tmp_path / "test.db", tmp_path / "uploads", allowed_hosts=("testserver",))
    with TestClient(app) as client:
        payload = {"tender_id": TENDER_ID, "title": "AI Compute Services", "submission_deadline": PREVIOUS}
        created = client.post("/api/tenders", json=payload)
        assert created.status_code == 201
        assert client.post("/api/tenders", json=payload).status_code == 409
        assert client.post("/api/tenders", json={**payload, "submission_deadline": "yesterday"}).status_code == 422
        assert client.post("/api/tenders", json=payload, headers={"Origin": "https://example.org"}).status_code == 403
        assert client.post("/api/documents", files={"file": ("bad.pdf", b"invalid")}).status_code == 422
        content = _pdf()
        upload = client.post("/api/documents", files={"file": ("corr.pdf", content)})
        assert upload.status_code == 201, upload.text
        document_id = upload.json()["id"]
        second = client.post("/api/documents", files={"file": ("renamed.pdf", content)})
        assert second.json()["id"] == document_id and second.json()["duplicate"]
        assert "file_path" not in client.get("/api/documents").json()[0]
        assert client.get(f"/api/documents/{document_id}/pdf").content == content
        assert client.get(f"/api/documents/{document_id}/pages/2/image").headers["content-type"] == "image/png"
        assert client.get(f"/api/documents/{document_id}/pages/9").status_code == 404
        assert client.get("/api/documents/999/pdf").status_code == 404

        job = client.post(f"/api/analysis/{document_id}/jobs", json={})
        assert job.status_code == 202
        for _ in range(100):
            state = client.get(f"/api/analysis/jobs/{job.json()['id']}").json()
            if state["status"] in ("complete", "failed"):
                break
            sleep(0.02)
        assert state["status"] == "complete", state
        assert len(client.get(f"/api/analysis/{document_id}/runs").json()) == 1
        [change] = client.get("/api/amendments").json()
        assert change["outcome"] == "ready_to_apply"
        assert change["source_page"] == 2
        action = f"/api/amendments/{change['id']}/decision"
        assert client.post(action, json={"action": "apply"}).json() == {"changed": True}
        assert client.post(action, json={"action": "apply"}).json() == {"changed": False}
        assert client.post(action, json={"action": "reject"}).status_code == 409
        assert client.get("/api/dashboard").json()["tenders"][0]["submission_deadline"] == REVISED
        assert len(client.get("/api/history").json()) == 1
        [alert] = client.get("/api/alerts").json()
        assert client.post(f"/api/alerts/{alert['id']}/read").json()["changed"]
        assert client.get("/api/alerts?unread_only=true").json() == []
        tasks = client.get("/api/checklist").json()
        assert len(tasks) == 3
        response = client.patch(f"/api/checklist/{tasks[0]['id']}", json={"status": "completed", "due_date": "2026-12-20"})
        assert response.status_code == 200
        assert client.get("/api/dashboard").json()["open_tasks"] == 2


def test_analysis_does_not_block_reads(tmp_path, monkeypatch):
    from threading import Event

    entered, release = Event(), Event()

    def delayed(*args, **kwargs):
        entered.set()
        if not release.wait(5):
            raise RuntimeError("Test did not release extraction.")
        return DocumentExtraction(document_type="unrelated"), []

    monkeypatch.setattr(services, "extract_document", delayed)
    with TestClient(create_app(tmp_path / "test.db", tmp_path / "uploads", allowed_hosts=("testserver",))) as client:
        uploaded = client.post("/api/documents", files={"file": ("sample.pdf", _pdf())}).json()
        endpoint = f"/api/analysis/{uploaded['id']}/jobs"
        assert client.post(endpoint, json={}).status_code == 202
        assert entered.wait(3)
        try:
            assert client.get("/api/dashboard").status_code == 200
            assert client.post(endpoint, json={}).status_code == 409
        finally:
            release.set()


def test_built_frontend_serves_deep_links_but_preserves_api_404s(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "ROOT", tmp_path)
    dist = tmp_path / "frontend" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<html><title>TenderLens</title></html>", encoding="utf-8")
    app = create_app(tmp_path / "test.db", tmp_path / "uploads", allowed_hosts=("testserver",), serve_frontend=True)
    with TestClient(app) as client:
        assert "TenderLens" in client.get("/tenders/42").text
        assert client.get("/api/tenders").json() == []
        assert client.get("/api/missing").status_code == 404
        assert client.get("/api/amendments/42").status_code == 404
        assert client.get("/assets/missing.js").status_code == 404
