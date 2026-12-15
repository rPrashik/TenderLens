from datetime import date
import sqlite3
from uuid import uuid4

from fastapi.testclient import TestClient
import pymupdf
import pytest

from company_demo import import_demo
from company_models import Financial
from company_store import CompanyStore, credential_status, years_since
from database import TenderDatabase
from tender_api.main import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "test.db", tmp_path / "uploads", allowed_hosts=("testserver",))) as api:
        yield api


def profile(api):
    response = api.post("/api/company/profile", json={
        "legal_name": "Example IT", "incorporation_date": "2012-04-02", "commencement_date": "2012-05-01",
    })
    assert response.status_code == 201, response.text
    return response.json()


def new_record(api, kind, **values):
    response = api.post(f"/api/company/records/{kind}", json=values)
    assert response.status_code == 201, response.text
    return response.json()


def pdf_bytes():
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Company evidence for tests.")
        return pdf.tobytes()


def test_upgrade_from_four_is_idempotent_and_preserves_tenders(tmp_path):
    database = TenderDatabase(tmp_path / "old.db")
    database.initialize()
    tender_id = database.register_tender("EXISTING", "Existing tender", "Example issuer", "2026-01-01")
    with database.connect(write=True) as connection:
        before = dict(connection.execute("SELECT * FROM tenders").fetchone())
        for table in ("assessment_requests", "assessment_results", "assessment_runs", "company_history",
                      "company_evidence_links", "company_evidence", "company_facts"):
            connection.execute(f"DROP TABLE {table}")
        connection.execute("PRAGMA user_version = 4")
    database.initialize()
    database.initialize()
    assert CompanyStore(database).profile() is None
    with database.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 8
        assert dict(connection.execute("SELECT * FROM tenders WHERE id = ?", (tender_id,)).fetchone()) == before
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()


def test_single_company_profile_edit_and_historical_age(client):
    assert client.get("/api/company/profile").json() is None
    registration = profile(client)
    assert client.post("/api/company/profile", json={"legal_name": "Other firm"}).status_code == 409
    edited = client.patch("/api/company/profile", json={"trading_name": "Example Trading"}).json()
    assert edited["id"] == registration["id"]
    assert edited["data"]["legal_name"] == "Example IT"
    assert edited["data"]["trading_name"] == "Example Trading"
    snapshot = client.get("/api/company/overview?as_of=2017-04-03").json()
    assert snapshot["incorporation_age"] == 5
    assert snapshot["operating_age"] == 4
    revisions = client.get(f"/api/company/history?fact_id={registration['id']}").json()
    assert [row["action"] for row in revisions] == ["updated", "created"]
    assert revisions[1]["snapshot"]["data"]["trading_name"] is None
    assert years_since(date(2020, 2, 29), date(2019, 2, 28)) is None


@pytest.mark.parametrize("year,start,end", [
    ("2016-19", "2016-04-01", "2017-03-31"), ("2016-17", "2016-04-01", "2016-03-31"),
    ("2017", "2017-12-31", "2017-01-01"), ("2017", 1491004800, "2017-12-31"),
])
def test_invalid_financial_year_or_period(client, year, start, end):
    profile(client)
    response = client.post("/api/company/records/financials", json={
        "financial_year": year, "period_start": start, "period_end": end,
    })
    assert response.status_code == 422
    assert client.get("/api/company/records/financials").json() == []


def test_financial_precision_negative_and_zero(client):
    profile(client)
    values = dict(financial_year="2016-17", period_start="2016-04-01", period_end="2017-03-31",
                  total_turnover="INR 1,23,456.123456789", net_worth="-1.023 crore", net_profit="-0.001 lakh",
                  it_services_turnover="0")
    item = new_record(client, "financials", **values)
    assert item["data"]["total_turnover"] == "123456.123456789"
    assert item["data"]["maintenance_turnover"] is None
    assert item["data"]["it_services_turnover"] == "0"
    assert item["data"]["net_worth"] == "-10230000"
    assert item["data"]["net_profit"] == "-100"
    assert client.post("/api/company/records/financials", json=values | {"financial_year": "2016-2017"}).status_code == 409
    edited = client.patch(f"/api/company/records/financials/{item['id']}", json={"notes": "Reviewed"}).json()
    assert edited["data"]["total_turnover"] == "123456.123456789"
    assert Financial(**(values | {"total_turnover": "0.00000000001 crore"})).model_dump(mode="json")["total_turnover"] == "0.0001"
    snapshot = client.get("/api/company/overview?as_of=2017-02-01").json()
    assert snapshot["latest_turnover"] is None


@pytest.mark.parametrize("issue,expiry,expected", [
    (date(2024, 1, 1), date(2026, 1, 1), "expired"),
    (date(2024, 1, 1), date(2026, 8, 1), "active"),
    (date(2024, 1, 1), date(2026, 4, 1), "upcoming_expiry"),
    (None, date(2026, 4, 1), "unknown"),
    (date(2026, 4, 1), date(2027, 4, 1), "unknown"),
    (date(2024, 1, 1), None, "unknown"),
])
def test_certification_status(issue, expiry, expected):
    assert credential_status(issue, expiry, date(2026, 3, 1)) == expected


def test_project_status_and_workforce_snapshots(client):
    profile(client)
    base = dict(name="Network rollout", client="Example PSU", client_type="PSU", start_date="2015-01-01")
    assert client.post("/api/company/records/projects", json=base | {"status": "completed"}).status_code == 422
    assert client.post("/api/company/records/projects", json=base | {
        "status": "ongoing", "completion_date": "2015-03-01",
    }).status_code == 422
    new_record(client, "projects", **base, status="completed", completion_date="2015-03-01")
    new_record(client, "projects", **(base | {"name": "Maintenance"}), status="ongoing")
    new_record(client, "workforce", effective_date="2015-02-01", category="Total employees", employee_count=0)
    new_record(client, "workforce", effective_date="2015-02-01", category="Technical engineers", employee_count=0)
    new_record(client, "workforce", effective_date="2015-04-01", category="Total employees", employee_count=15)
    prior = client.get("/api/company/overview?as_of=2015-02-01").json()
    later = client.get("/api/company/overview?as_of=2015-04-01").json()
    assert prior["completed_projects"] == 0 and later["completed_projects"] == 1
    assert prior["latest_workforce"]["data"]["employee_count"] == 0
    assert later["latest_workforce"]["data"]["employee_count"] == 15


def test_registrations_are_masked_duplicate_safe_and_archived(client):
    profile(client)
    kind = "/api/company/records/registrations"
    registration = new_record(client, "registrations", registration_type="GST", registration_number="TEST-ID-01234")
    assert registration["data"]["masked_registration_number"] == "••••1234"
    assert "TEST-ID-01234" not in str(registration)
    assert client.post(kind, json={"registration_type": "gst", "registration_number": "test id 01234"}).status_code == 409
    path = f"{kind}/{registration['id']}"
    assert client.patch(path, json={"issuing_authority": "Test authority"}).status_code == 200
    for _ in range(2):
        assert client.post(path + "/archive").status_code == 200
    assert client.get(kind).json() == []
    assert client.get(kind + "?include_archived=true").json()[0]["archived_at"]
    assert client.patch(path, json={"issuing_authority": "Other"}).status_code == 409
    history = client.get(f"/api/company/history?fact_id={registration['id']}")
    assert "TEST-ID-01234" not in history.text
    assert [row["action"] for row in history.json()] == ["archived", "updated", "created"]


def test_company_evidence_separation_duplicate_linking_and_review(client):
    identity = profile(client)
    capability = new_record(client, "capabilities", name="Maintenance", basis="documented")
    assert capability["data"].get("support_status") in (None, "document_needed")
    body = pdf_bytes()
    docs = "/api/company/documents"
    upload = lambda path: client.post(path, files={"file": ("proof.pdf", body, "application/pdf")}, data={"category": "Work order"})
    saved = upload(docs).json()
    assert not saved["duplicate"]
    assert upload(docs).json()["duplicate"]
    assert client.get("/api/documents").json() == []
    assert client.post(f"/api/analysis/{saved['id']}/jobs", json={}).status_code == 404
    assert client.get(f"{docs}/{saved['id']}/pdf").content == body
    links = f"{docs}/{saved['id']}/links"
    assert client.post(links, json={"fact_id": identity["id"], "source_page": 2}).status_code == 422
    assert client.post(links, json={"fact_id": 99999}).status_code == 404
    first = client.post(links, json={"fact_id": identity["id"], "source_page": 1}).json()
    assert first["id"] == client.post(links, json={"fact_id": identity["id"], "source_page": 1}).json()["id"]
    second = client.post(links, json={"fact_id": capability["id"]}).json()
    assert second["id"] != first["id"]
    assert client.get("/api/company/records/capabilities").json()[0]["data"]["support_status"] == "document_linked"
    assert client.get(f"{docs}/{saved['id']}").json()["verification_status"] == "unverified"
    assert client.post(f"{links}/{second['id']}/archive").status_code == 200
    assert client.get("/api/company/records/capabilities").json()[0]["data"]["support_status"] == "document_needed"
    tender = upload("/api/documents").json()
    assert tender["sha256"] == saved["sha256"]
    assert len(client.get(docs).json()) == len(client.get("/api/documents").json()) == 1


def test_demo_only_in_empty_workspace_and_no_cross_database_seed(client, tmp_path):
    demo = client.post("/api/company/demo")
    assert demo.status_code == 201
    assert demo.json()["data"]["legal_name"] == "Nexora IT Services"
    assert demo.json()["demo"] == 1
    assert client.post("/api/company/demo").status_code == 409
    history = client.get("/api/company/overview?as_of=2017-02-10").json()
    assert history["latest_turnover"]["data"]["financial_year"] == "2015-2016"
    assert history["completed_projects"] == 1
    other = TenderDatabase(tmp_path / "untouched.db")
    other.initialize()
    assert CompanyStore(other).profile() is None


def test_demo_and_fact_roll_back_if_history_cannot_be_written(tmp_path):
    database = TenderDatabase(tmp_path / f"{uuid4().hex}.db")
    database.initialize()
    store = CompanyStore(database)
    with database.connect(write=True) as connection:
        connection.execute("""CREATE TRIGGER fail_finance BEFORE INSERT ON company_history
            WHEN json_extract(NEW.snapshot, '$.kind') = 'financials'
            BEGIN SELECT RAISE(ABORT, 'test rollback'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        import_demo(store)
    assert store.profile() is None and store.history() == []
    store.save_fact("identity", {"legal_name": "Test Company"})
    with pytest.raises(sqlite3.IntegrityError):
        store.save_fact("financials", {"financial_year": "2015", "period_start": "2015-01-01", "period_end": "2015-12-31"})
    assert store.list_facts("financials") == []
