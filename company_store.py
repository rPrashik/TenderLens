"""Transactional company storage and read-only profile metrics."""

from datetime import date, timedelta
import json
import sqlite3

from company_models import MODELS, Capability, EvidenceMetadata, Identity


SCHEMA = """
CREATE TABLE IF NOT EXISTS company_facts (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('identity', 'financials', 'certifications', 'projects', 'workforce',
        'registrations', 'declarations', 'capabilities', 'service-centers')),
    fact_key TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload) AND json_type(payload) = 'object'),
    demo INTEGER NOT NULL DEFAULT 0 CHECK (demo IN (0, 1)),
    project_id INTEGER REFERENCES company_facts(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    archived_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS company_one_identity ON company_facts(kind) WHERE kind = 'identity';
CREATE UNIQUE INDEX IF NOT EXISTS company_active_fact_key ON company_facts(kind, fact_key) WHERE archived_at IS NULL;
CREATE INDEX IF NOT EXISTS company_project_refs ON company_facts(project_id) WHERE project_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS company_evidence (
    id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
    original_filename TEXT NOT NULL,
    page_count INTEGER NOT NULL CHECK (page_count > 0),
    category TEXT NOT NULL,
    issuing_authority TEXT,
    issue_date TEXT,
    expiry_date TEXT,
    verification_status TEXT NOT NULL CHECK (verification_status IN ('unverified', 'verified', 'requires_review')),
    source_reference TEXT,
    uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    archived_at TEXT
);
CREATE TABLE IF NOT EXISTS company_evidence_links (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES company_evidence(id),
    fact_id INTEGER NOT NULL REFERENCES company_facts(id),
    source_page INTEGER CHECK (source_page IS NULL OR source_page > 0),
    note TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    archived_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS company_active_evidence_link
    ON company_evidence_links(document_id, fact_id, ifnull(source_page, 0)) WHERE archived_at IS NULL;
CREATE INDEX IF NOT EXISTS company_evidence_by_fact ON company_evidence_links(fact_id, document_id);
CREATE TABLE IF NOT EXISTS company_history (
    id INTEGER PRIMARY KEY,
    fact_id INTEGER REFERENCES company_facts(id),
    document_id INTEGER REFERENCES company_evidence(id),
    action TEXT NOT NULL CHECK (action IN ('created', 'updated', 'archived', 'linked', 'unlinked')),
    snapshot TEXT NOT NULL CHECK (json_valid(snapshot)),
    changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (fact_id IS NOT NULL OR document_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS company_history_by_fact ON company_history(fact_id, id);
CREATE INDEX IF NOT EXISTS company_history_by_document ON company_history(document_id, id);
"""


class CompanyConflict(ValueError):
    pass


class CompanyMissing(ValueError):
    pass


def key_for(kind, data):
    fields = {
        "identity": (), "financials": ("financial_year",),
        "certifications": ("name", "certificate_number", "issuing_authority", "issue_date", "scope"),
        "projects": ("name", "client", "start_date", "work_order"),
        "workforce": ("effective_date", "category", "employment_type", "qualification_category"),
        "registrations": ("registration_type", "registration_number"),
        "declarations": ("declaration_type", "effective_date"),
        "capabilities": ("name",), "service-centers": ("location", "service_type", "effective_from"),
    }
    parts = [" ".join(str(data.get(field) or "").casefold().split()) for field in fields[kind]]
    if kind == "registrations":
        parts[1] = "".join(ch for ch in parts[1] if ch.isalnum())
        if not parts[1]:
            raise ValueError("The registration number must contain a letter or digit.")
    return json.dumps(parts, ensure_ascii=False)


def years_since(start, as_of):
    if start is None or start > as_of:
        return None
    return as_of.year - start.year - ((as_of.month, as_of.day) < (start.month, start.day))


def credential_status(issue, expiry, as_of):
    if expiry is not None and expiry < as_of:
        return "expired"
    if issue is None or issue > as_of or expiry is None:
        return "unknown"
    return "upcoming_expiry" if expiry <= as_of + timedelta(days=90) else "active"


def calendar(value):
    return date.fromisoformat(value) if value else None


def visible_payload(kind, payload):
    data = json.loads(payload)
    if kind == "registrations":
        number = data.pop("registration_number")
        data["masked_registration_number"] = "••••" + (number[-4:] if len(number) > 4 else "")
    return data


class CompanyStore:
    def __init__(self, database):
        self.database = database

    @staticmethod
    def require_profile(connection):
        if connection.execute("SELECT 1 FROM company_facts WHERE kind = 'identity'").fetchone() is None:
            raise CompanyConflict("Create a company profile first.")

    @staticmethod
    def history_entry(connection, action, snapshot, *, fact_id=None, document_id=None):
        connection.execute(
            "INSERT INTO company_history(fact_id, document_id, action, snapshot) VALUES (?, ?, ?, ?)",
            (fact_id, document_id, action, json.dumps(snapshot, ensure_ascii=False)),
        )

    @staticmethod
    def fact(connection, kind, fact_id):
        row = connection.execute("SELECT * FROM company_facts WHERE kind = ? AND id = ?", (kind, fact_id)).fetchone()
        if row is None:
            raise CompanyMissing("Company record not found.")
        return row

    @staticmethod
    def public_fact(row, as_of=None):
        data = visible_payload(row["kind"], row["payload"])
        if row["kind"] == "certifications":
            data["validity"] = credential_status(calendar(data["issue_date"]), calendar(data["expiry_date"]), as_of or date.today())
        return {key: row[key] for key in ("id", "kind", "demo", "created_at", "updated_at", "archived_at")} | {"data": data}

    def profile(self):
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM company_facts WHERE kind = 'identity'").fetchone()
            return self.public_fact(row) if row else None

    def list_facts(self, kind, include_archived=False):
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM company_facts WHERE kind = ? AND (archived_at IS NULL OR ?) ORDER BY id DESC",
                (kind, include_archived),
            )
            return [self.fact_details(connection, row) for row in rows]

    def get_fact(self, kind, fact_id):
        with self.database.connect() as connection:
            return self.fact_details(connection, self.fact(connection, kind, fact_id))

    def fact_details(self, connection, row):
        result = self.public_fact(row)
        if row["kind"] == "capabilities":
            data = result["data"]
            if data["basis"] == "documented":
                linked = connection.execute(
                    """SELECT 1 FROM company_evidence_links l JOIN company_evidence d ON d.id = l.document_id
                       WHERE l.fact_id = ? AND l.archived_at IS NULL AND d.archived_at IS NULL LIMIT 1""", (row["id"],),
                ).fetchone()
                data["support_status"] = "document_linked" if linked else "document_needed"
            elif data["basis"] == "project_experience":
                project = self.fact(connection, "projects", row["project_id"])
                data["support_status"] = "project_archived" if project["archived_at"] else "project_linked"
            else:
                data["support_status"] = "self_declared"
        return result

    def facts(self):
        with self.database.connect() as connection:
            return [self.public_fact(row) for row in connection.execute(
                "SELECT * FROM company_facts WHERE archived_at IS NULL ORDER BY kind, id DESC",
            )]

    def save_fact(self, kind, body, fact_id=None):
        with self.database.connect(write=True) as connection:
            return self.write_fact(connection, kind, body, fact_id=fact_id)

    def write_fact(self, connection, kind, body, *, fact_id=None, demo=False):
        model = Identity if kind == "identity" else MODELS[kind]
        current = self.fact(connection, kind, fact_id) if fact_id is not None else None
        if current and current["archived_at"]:
            raise CompanyConflict("Archived company records cannot be edited.")
        if current and isinstance(body, dict):
            body = json.loads(current["payload"]) | body
        record = body if isinstance(body, model) else model.model_validate(body)
        if kind != "identity":
            self.require_profile(connection)
        if isinstance(record, Capability) and record.project_id:
            project = self.fact(connection, "projects", record.project_id)
            if project["archived_at"]:
                raise CompanyConflict("Choose a project that is currently in the portfolio.")
        data = record.model_dump(mode="json")
        try:
            values = key_for(kind, data), json.dumps(data, ensure_ascii=False), data.get("project_id")
            if current:
                connection.execute(
                    "UPDATE company_facts SET fact_key = ?, payload = ?, project_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (*values, fact_id),
                )
            else:
                cursor = connection.execute(
                    "INSERT INTO company_facts(kind, fact_key, payload, project_id, demo) VALUES (?, ?, ?, ?, ?)",
                    (kind, *values, demo),
                )
                fact_id = cursor.lastrowid
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorname.startswith("SQLITE_CONSTRAINT_UNIQUE"):
                raise CompanyConflict("A matching company record already exists.") from error
            raise
        result = self.public_fact(self.fact(connection, kind, fact_id))
        self.history_entry(connection, "updated" if current else "created", result | {"data": data}, fact_id=fact_id)
        return result

    def archive_fact(self, kind, fact_id):
        if kind == "identity":
            raise CompanyConflict("The workspace profile cannot be archived.")
        with self.database.connect(write=True) as connection:
            current = self.fact(connection, kind, fact_id)
            if current["archived_at"]:
                return self.public_fact(current)
            connection.execute(
                "UPDATE company_facts SET archived_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (fact_id,),
            )
            result = self.public_fact(self.fact(connection, kind, fact_id))
            self.history_entry(connection, "archived", result | {"data": json.loads(current["payload"])}, fact_id=fact_id)
            return result

    @staticmethod
    def evidence(connection, document_id):
        row = connection.execute("SELECT * FROM company_evidence WHERE id = ?", (document_id,)).fetchone()
        if row is None:
            raise CompanyMissing("Company evidence not found.")
        return dict(row)

    def documents(self, include_archived=False):
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM company_evidence WHERE archived_at IS NULL OR ? ORDER BY id DESC", (include_archived,),
            )]

    def document(self, document_id):
        with self.database.connect() as connection:
            return self.evidence(connection, document_id)

    def save_document(self, digest, name, pages, category):
        category = EvidenceMetadata(category=category).category
        with self.database.connect(write=True) as connection:
            self.require_profile(connection)
            existing = connection.execute("SELECT id FROM company_evidence WHERE sha256 = ?", (digest,)).fetchone()
            if existing:
                return self.evidence(connection, existing["id"]) | {"duplicate": True}
            cursor = connection.execute(
                """INSERT INTO company_evidence(sha256, original_filename, page_count, category, verification_status)
                   VALUES (?, ?, ?, ?, 'unverified')""", (digest, name, pages, category),
            )
            result = self.evidence(connection, cursor.lastrowid)
            self.history_entry(connection, "created", result, document_id=result["id"])
            return result | {"duplicate": False}

    def change_document(self, document_id, body=None):
        with self.database.connect(write=True) as connection:
            row = self.evidence(connection, document_id)
            if row["archived_at"]:
                if body is None:
                    return row
                raise CompanyConflict("Archived company evidence cannot be edited.")
            if body is None:
                connection.execute("UPDATE company_evidence SET archived_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (document_id,))
            else:
                current = {key: row[key] for key in EvidenceMetadata.model_fields}
                data = EvidenceMetadata.model_validate(current | body).model_dump(mode="json")
                connection.execute(
                    """UPDATE company_evidence SET category = :category, issuing_authority = :issuing_authority,
                       issue_date = :issue_date, expiry_date = :expiry_date, verification_status = :verification_status,
                       source_reference = :source_reference, updated_at = CURRENT_TIMESTAMP WHERE id = :document_id""",
                    data | {"document_id": document_id},
                )
            result = self.evidence(connection, document_id)
            self.history_entry(connection, "archived" if body is None else "updated", result, document_id=document_id)
            return result

    def link(self, document_id, form):
        with self.database.connect(write=True) as connection:
            doc = self.evidence(connection, document_id)
            fact = connection.execute("SELECT archived_at FROM company_facts WHERE id = ?", (form.fact_id,)).fetchone()
            if fact is None:
                raise CompanyMissing("Company record not found.")
            if doc["archived_at"] or fact["archived_at"]:
                raise CompanyConflict("Archived company records cannot receive new evidence links.")
            if form.source_page is not None and form.source_page > doc["page_count"]:
                raise ValueError("The source page is outside this PDF.")
            data = form.model_dump() | {"document_id": document_id}
            cursor = connection.execute(
                """INSERT INTO company_evidence_links(document_id, fact_id, source_page, note)
                   VALUES (:document_id, :fact_id, :source_page, :note) ON CONFLICT DO NOTHING""", data,
            )
            row = connection.execute(
                """SELECT * FROM company_evidence_links WHERE document_id = :document_id AND fact_id = :fact_id
                   AND source_page IS :source_page AND archived_at IS NULL""", data,
            ).fetchone()
            if cursor.rowcount:
                self.history_entry(connection, "linked", dict(row), fact_id=form.fact_id, document_id=document_id)
            return dict(row)

    def unlink(self, document_id, link_id):
        with self.database.connect(write=True) as connection:
            row = connection.execute(
                "SELECT * FROM company_evidence_links WHERE id = ? AND document_id = ?", (link_id, document_id),
            ).fetchone()
            if row is None:
                raise CompanyMissing("Company evidence link not found.")
            if not row["archived_at"]:
                connection.execute("UPDATE company_evidence_links SET archived_at = CURRENT_TIMESTAMP WHERE id = ?", (link_id,))
                row = connection.execute("SELECT * FROM company_evidence_links WHERE id = ?", (link_id,)).fetchone()
                self.history_entry(connection, "unlinked", dict(row), fact_id=row["fact_id"], document_id=document_id)
            return dict(row)

    def links(self, *, document_id=None, fact_id=None):
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute(
                """SELECT l.*, d.original_filename, d.archived_at AS document_archived_at, f.kind, f.archived_at AS fact_archived_at
                   FROM company_evidence_links l JOIN company_evidence d ON d.id = l.document_id
                   JOIN company_facts f ON f.id = l.fact_id
                   WHERE l.archived_at IS NULL AND (? IS NULL OR l.document_id = ?) AND (? IS NULL OR l.fact_id = ?)
                   ORDER BY l.id""", (document_id, document_id, fact_id, fact_id),
            )]

    def history(self, *, fact_id=None, document_id=None):
        with self.database.connect() as connection:
            history = []
            for row in connection.execute(
                    """SELECT * FROM company_history WHERE (? IS NULL OR fact_id = ?)
                       AND (? IS NULL OR document_id = ?) ORDER BY id DESC""",
                    (fact_id, fact_id, document_id, document_id),
            ):
                snapshot = json.loads(row["snapshot"])
                if snapshot.get("kind") == "registrations":
                    snapshot["data"] = visible_payload("registrations", json.dumps(snapshot["data"]))
                history.append(dict(row) | {"snapshot": snapshot})
            return history

    def overview(self, as_of):
        with self.database.connect() as connection:
            rows = list(connection.execute("SELECT * FROM company_facts WHERE archived_at IS NULL"))
            evidence_count = connection.execute("SELECT count(*) FROM company_evidence WHERE archived_at IS NULL").fetchone()[0]
            updated_at = connection.execute("SELECT max(changed_at) FROM company_history").fetchone()[0]
        by_kind = {kind: [] for kind in ("identity", *MODELS)}
        for row in rows:
            by_kind[row["kind"]].append(self.public_fact(row, as_of))
        identity = next(iter(by_kind["identity"]), None)
        data = identity["data"] if identity else {}
        financials = sorted(
            (row for row in by_kind["financials"] if row["data"]["total_turnover"] is not None and calendar(row["data"]["period_end"]) <= as_of),
            key=lambda row: row["data"]["period_end"],
        )
        employees = max(
            (row for row in by_kind["workforce"] if " ".join(row["data"]["category"].casefold().split()) == "total employees"
             and calendar(row["data"]["effective_date"]) <= as_of),
            key=lambda row: (row["data"]["effective_date"], row["id"]), default=None,
        )
        certifications = by_kind["certifications"]
        active = sum(row["data"]["validity"] in {"active", "upcoming_expiry"} for row in certifications)
        expiring = [
            {"id": row["id"], "name": row["data"].get("name", row["data"].get("registration_type")), "expiry_date": row["data"]["expiry_date"]}
            for row in (*certifications, *by_kind["registrations"])
            if credential_status(calendar(row["data"]["issue_date"]), calendar(row["data"]["expiry_date"]), as_of) == "upcoming_expiry"
        ]
        return {
            "identity": identity, "as_of": as_of.isoformat(), "profile_updated_at": updated_at,
            "incorporation_age": years_since(calendar(data.get("incorporation_date")), as_of),
            "operating_age": years_since(calendar(data.get("commencement_date")), as_of),
            "latest_turnover": financials[-1] if financials else None, "latest_workforce": employees,
            "completed_projects": sum(row["data"]["status"] == "completed" and calendar(row["data"]["completion_date"]) <= as_of
                                      for row in by_kind["projects"]),
            "active_certifications": active, "expiring_credentials": sorted(expiring, key=lambda row: row["expiry_date"]),
            "checklist": [
                {"label": title, "present": present} for title, present in (
                    ("Legal company name", bool(data.get("legal_name"))), ("Incorporation date", bool(data.get("incorporation_date"))),
                    ("Business commencement date", bool(data.get("commencement_date"))), ("Registered address", bool(data.get("registered_address"))),
                    ("Country", bool(data.get("country"))), ("Annual turnover", bool(financials)),
                    ("Total workforce snapshot", employees is not None), ("Certification record", bool(certifications)),
                    ("Project record", bool(by_kind["projects"])), ("Registration record", bool(by_kind["registrations"])),
                    ("Capability record", bool(by_kind["capabilities"])), ("Supporting PDF", evidence_count > 0),
                )
            ],
        }
