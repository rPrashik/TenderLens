"""Local SQLite storage for tender registrations, documents, and analysis history."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from amendment_comparison import Comparison, compare_amendment, normalize_deadline
from field_normalization import canonical_field, label_key
from schemas import DocumentChange, ValidatedExtraction
from tender_workflow import WORKFLOW_SCHEMA, record_deadline_followups


SCHEMA_VERSION = 8
AMENDMENT_DEFINITION = """
    id INTEGER PRIMARY KEY,
    tender_id INTEGER REFERENCES tenders(id),
    document_id INTEGER NOT NULL,
    analysis_id INTEGER NOT NULL,
    change_type TEXT,
    field_name TEXT,
    previous_value TEXT,
    revised_value TEXT,
    source_page INTEGER,
    evidence_quote TEXT,
    verification_status TEXT NOT NULL CHECK (verification_status IN ('verified', 'manual_review')),
    application_status TEXT NOT NULL DEFAULT 'pending' CHECK (application_status IN ('pending', 'applied', 'rejected')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    candidate_key TEXT NOT NULL,
    UNIQUE (document_id, candidate_key),
    UNIQUE (id, document_id),
    FOREIGN KEY (analysis_id, document_id) REFERENCES analyses(id, document_id),
    FOREIGN KEY (document_id, tender_id) REFERENCES documents(id, tender_id) DEFERRABLE INITIALLY DEFERRED
"""
AMENDMENT_COLUMNS = """
    id, tender_id, document_id, analysis_id, change_type, field_name, previous_value, revised_value,
    source_page, evidence_quote, verification_status, application_status, created_at, candidate_key
"""

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS tenders (
    id INTEGER PRIMARY KEY,
    tender_id TEXT NOT NULL COLLATE NOCASE UNIQUE CHECK (length(trim(tender_id)) > 0),
    title TEXT,
    issuing_organization TEXT,
    submission_deadline TEXT,
    registration_source TEXT NOT NULL CHECK (registration_source IN ('manual', 'ai_reviewed')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
    original_filename TEXT NOT NULL,
    file_path TEXT NOT NULL,
    document_type TEXT NOT NULL DEFAULT 'unknown'
        CHECK (document_type IN ('tender', 'corrigendum', 'unrelated', 'unknown')),
    tender_id INTEGER REFERENCES tenders(id),
    uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (id, tender_id)
);
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    model_name TEXT NOT NULL,
    classification TEXT NOT NULL CHECK (classification IN ('tender', 'corrigendum', 'unrelated', 'unknown')),
    extraction_json TEXT NOT NULL CHECK (json_valid(extraction_json)),
    verification_status TEXT NOT NULL
        CHECK (verification_status IN ('verified', 'manual_review', 'no_changes', 'not_applicable')),
    analyzed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    run_id TEXT NOT NULL UNIQUE,
    UNIQUE (id, document_id)
);
CREATE TABLE IF NOT EXISTS amendments ({AMENDMENT_DEFINITION});
CREATE TABLE IF NOT EXISTS amendment_history (
    id INTEGER PRIMARY KEY,
    tender_id INTEGER REFERENCES tenders(id),
    document_id INTEGER NOT NULL,
    amendment_id INTEGER NOT NULL UNIQUE,
    field_name TEXT,
    previous_value TEXT,
    revised_value TEXT,
    source_page INTEGER,
    evidence_quote TEXT,
    action TEXT NOT NULL CHECK (action IN ('applied', 'rejected')),
    action_timestamp TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    rejection_reason TEXT,
    CHECK (action = 'rejected' OR (tender_id IS NOT NULL AND rejection_reason IS NULL)),
    FOREIGN KEY (amendment_id, document_id) REFERENCES amendments(id, document_id)
);
CREATE INDEX IF NOT EXISTS documents_by_tender ON documents(tender_id);
CREATE INDEX IF NOT EXISTS analyses_by_document ON analyses(document_id, id);
CREATE INDEX IF NOT EXISTS amendments_by_tender ON amendments(tender_id);
CREATE INDEX IF NOT EXISTS amendments_by_analysis ON amendments(analysis_id, document_id);
CREATE INDEX IF NOT EXISTS history_by_tender ON amendment_history(tender_id, id);
CREATE INDEX IF NOT EXISTS history_by_document ON amendment_history(document_id, action);
CREATE INDEX IF NOT EXISTS amendments_by_status ON amendments(application_status, id);
"""

HISTORY_TRIGGERS = (
    """CREATE TRIGGER IF NOT EXISTS amendment_history_no_update
       BEFORE UPDATE ON amendment_history
       BEGIN SELECT RAISE(ABORT, 'Amendment history is immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS amendment_history_no_delete
       BEFORE DELETE ON amendment_history
       BEGIN SELECT RAISE(ABORT, 'Amendment history is immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS amendment_history_no_replace
       BEFORE INSERT ON amendment_history WHEN EXISTS (
           SELECT 1 FROM amendment_history WHERE id = NEW.id OR amendment_id = NEW.amendment_id
       )
       BEGIN SELECT RAISE(ABORT, 'An amendment decision already exists'); END""",
)


DOCUMENT_QUERY = """
SELECT d.*, t.tender_id AS linked_tender_id, t.title AS linked_tender_title,
       a.classification AS latest_classification, a.verification_status,
       a.analyzed_at, a.id AS latest_analysis_id,
       (SELECT count(*) FROM analyses WHERE document_id = d.id) AS analysis_count,
       json_extract(a.extraction_json, '$.diagnostics.analysis_seconds') AS processing_seconds
FROM documents AS d
LEFT JOIN tenders AS t ON t.id = d.tender_id
LEFT JOIN analyses AS a ON a.id = (
    SELECT id FROM analyses WHERE document_id = d.id AND (review_required = 0 OR accepted_at IS NOT NULL)
    ORDER BY id DESC LIMIT 1
)
"""

AMENDMENT_QUERY = """
SELECT a.*, d.original_filename, d.sha256 AS document_sha256, d.document_type, d.tender_id AS document_tender_id,
       run.classification AS analysis_classification, run.extraction_json, t.tender_id AS registered_tender_id,
       t.title AS tender_title, t.submission_deadline AS current_value,
       (SELECT json_group_array(json_array(h.previous_value, h.revised_value))
        FROM amendment_history AS h WHERE h.document_id = a.document_id AND h.action = 'applied') AS applied_transitions
FROM amendments AS a
JOIN documents AS d ON d.id = a.document_id
JOIN analyses AS run ON run.id = a.analysis_id AND run.document_id = a.document_id
LEFT JOIN tenders AS t ON t.id = a.tender_id
"""


class RegistrationError(ValueError):
    """A registration or link could not be safely completed."""


class AmendmentDecisionError(ValueError):
    """An amendment decision is blocked by the current database state."""


class AmendmentNotFoundError(AmendmentDecisionError):
    """The requested amendment identifier does not exist."""


def compare_candidate(candidate: sqlite3.Row) -> Comparison:
    """Use the same comparison for the review screen and the write transaction."""
    source_page = candidate["source_page"]
    comparison = compare_amendment(
        linked=(
            candidate["registered_tender_id"] is not None
            and candidate["document_tender_id"] == candidate["tender_id"]
        ),
        corrigendum=candidate["document_type"] == candidate["analysis_classification"] == "corrigendum",
        change_type="deadline" if canonical_field(candidate["field_name"]) else candidate["change_type"],
        field_name=candidate["canonical_field"] or candidate["field_name"],
        verified=(
            candidate["verification_status"] == "verified"
            and bool((candidate["evidence_quote"] or "").strip())
            and isinstance(source_page, int) and source_page > 0
        ),
        current_value=candidate["current_value"],
        previous_value=candidate["previous_value"],
        revised_value=candidate["revised_value"],
    )
    if comparison.outcome == "ready_to_apply":
        transition = (normalize_deadline(candidate["previous_value"]), normalize_deadline(candidate["revised_value"]))
        for previous, revised in json.loads(candidate["applied_transitions"]):
            if transition == (normalize_deadline(previous), normalize_deadline(revised)):
                return Comparison("insufficient_evidence", "This source document's deadline change was already applied.")
    return comparison


def _clean_id(value: str) -> str:
    value = value.strip()
    if not value.isprintable() or not any(character.isalnum() for character in value):
        raise RegistrationError("Enter a valid tender ID containing a letter or number.")
    return value


def _optional(value: str | None) -> str | None:
    return (value or "").strip() or None


def _candidate_key(change: DocumentChange) -> str:
    fields = [change.change_type, change.field_name, change.previous_value, change.revised_value]
    identity = [" ".join((field or "").split()) for field in fields]
    identity[1] = label_key(change.field_name)
    field = canonical_field(change.field_name)
    if field:
        previous = normalize_deadline(change.previous_value)
        revised = normalize_deadline(change.revised_value)
        if previous is not None and revised is not None:
            identity = ["deadline", field, previous.isoformat(), revised.isoformat()]
    else:
        from requirement_amendments import parse
        if proposed := parse(change.evidence_quote):
            identity.extend([proposed["operation"], proposed["clause"] or "", proposed["revised_clause"] or "",
                             proposed["effective_date"] or ""])
    # An incomplete change needs its citation to distinguish it from other incomplete changes.
    if not all(identity):
        identity.extend([str(change.source_page), " ".join((change.evidence_quote or "").split())])
    return sha256(json.dumps(identity).encode("utf-8")).hexdigest()


class TenderDatabase:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                if write:
                    connection.execute("BEGIN IMMEDIATE")
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            if connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
                return
        with self.connect(write=True) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == SCHEMA_VERSION:
                return
            if version not in (0, 1, 2, 3, 4, 5, 6, 7):
                raise sqlite3.DatabaseError(f"Unsupported TenderLens schema version: {version}")
            if version == 0:
                self._initialize_amendment_history(connection)
            for statement in WORKFLOW_SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            if version < 3:
                connection.execute("ALTER TABLE analyses ADD COLUMN review_required INTEGER NOT NULL DEFAULT 0 CHECK (review_required IN (0, 1))")
                connection.execute("ALTER TABLE analyses ADD COLUMN accepted_at TEXT")
                connection.execute("ALTER TABLE amendments ADD COLUMN canonical_field TEXT")
                connection.execute("ALTER TABLE amendments ADD COLUMN superseded_by_analysis_id INTEGER REFERENCES analyses(id)")
            from eligibility_store import SCHEMA as ELIGIBILITY_SCHEMA
            for statement in ELIGIBILITY_SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            from company_store import SCHEMA as COMPANY_SCHEMA
            for statement in COMPANY_SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            from assessment_store import SCHEMA as ASSESSMENT_SCHEMA, TRIGGERS as ASSESSMENT_TRIGGERS
            for statement in ASSESSMENT_SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            for trigger in ASSESSMENT_TRIGGERS:
                connection.execute(trigger)
            from readiness_store import SCHEMA as READINESS_SCHEMA, TRIGGERS as READINESS_TRIGGERS
            for statement in READINESS_SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            for trigger in READINESS_TRIGGERS:
                connection.execute(trigger)
            from amendment_impact import SCHEMA as IMPACT_SCHEMA, TRIGGERS as IMPACT_TRIGGERS
            for statement in IMPACT_SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            for trigger in IMPACT_TRIGGERS:
                connection.execute(trigger)
            connection.execute("""CREATE INDEX IF NOT EXISTS active_amendments_by_tender
                                  ON amendments(tender_id, application_status) WHERE superseded_by_analysis_id IS NULL""")
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError("Foreign key check failed during TenderLens migration")
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @staticmethod
    def _initialize_amendment_history(connection: sqlite3.Connection) -> None:
        legacy = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'amendments'"
        ).fetchone()
        if legacy:
            # SQLite cannot alter the old pending-only CHECK constraint in place.
            connection.execute(f"CREATE TABLE amendments_next ({AMENDMENT_DEFINITION})")
            connection.execute(
                f"INSERT INTO amendments_next ({AMENDMENT_COLUMNS}) SELECT {AMENDMENT_COLUMNS} FROM amendments"
            )
            connection.execute("DROP TABLE amendments")
            connection.execute("ALTER TABLE amendments_next RENAME TO amendments")
        for statement in SCHEMA.split(";"):
            if statement.strip():
                connection.execute(statement)
        for trigger in HISTORY_TRIGGERS:
            connection.execute(trigger)

    def save_document(self, digest: str, filename: str, file_path: Path) -> int:
        with self.connect(write=True) as connection:
            connection.execute(
                """INSERT INTO documents (sha256, original_filename, file_path)
                   VALUES (?, ?, ?) ON CONFLICT (sha256) DO NOTHING""",
                (digest, filename, str(file_path)),
            )
            return connection.execute("SELECT id FROM documents WHERE sha256 = ?", (digest,)).fetchone()["id"]

    def register_tender(
        self,
        tender_id: str,
        title: str | None = None,
        issuing_organization: str | None = None,
        submission_deadline: str | None = None,
        *,
        analysis_id: int | None = None,
    ) -> int:
        tender_id = _clean_id(tender_id)
        with self.connect(write=True) as connection:
            document = None
            if analysis_id is not None:
                document = connection.execute(
                    """SELECT d.id, d.tender_id FROM analyses AS a
                       JOIN documents AS d ON d.id = a.document_id
                       WHERE a.id = ? AND a.classification = 'tender' AND d.document_type = 'tender'
                         AND a.id = (SELECT max(id) FROM analyses WHERE document_id = d.id
                                     AND (review_required = 0 OR accepted_at IS NOT NULL))""",
                    (analysis_id,),
                ).fetchone()
                if document is None:
                    raise RegistrationError("Registration requires the latest tender analysis for this document.")
                if document["tender_id"] is not None:
                    raise RegistrationError("This document is already linked to a registered tender.")
            inserted = connection.execute(
                """INSERT INTO tenders
                       (tender_id, title, issuing_organization, submission_deadline, registration_source)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT (tender_id) DO NOTHING RETURNING id""",
                (tender_id, _optional(title), _optional(issuing_organization), _optional(submission_deadline),
                 "ai_reviewed" if analysis_id is not None else "manual"),
            ).fetchone()
            if inserted is None:
                raise RegistrationError(f"Tender {tender_id} is already registered.")
            if document is not None:
                self._link(connection, document["id"], inserted["id"])
            return inserted["id"]

    @staticmethod
    def _link(connection: sqlite3.Connection, document_id: int, tender_id: int) -> None:
        connection.execute("UPDATE documents SET tender_id = ? WHERE id = ?", (tender_id, document_id))
        connection.execute("UPDATE amendments SET tender_id = ? WHERE document_id = ?", (tender_id, document_id))

    def link_corrigendum(self, document_id: int, tender_id: int) -> None:
        """Link after an explicit user action. Existing links cannot be overwritten."""
        with self.connect(write=True) as connection:
            document = connection.execute(
                "SELECT document_type, tender_id FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
            if document is None or document["document_type"] != "corrigendum":
                raise RegistrationError("Only a classified corrigendum can be linked here.")
            if document["tender_id"] == tender_id:
                return
            if document["tender_id"] is not None:
                raise RegistrationError("This corrigendum is already linked to a tender.")
            if connection.execute("SELECT id FROM tenders WHERE id = ?", (tender_id,)).fetchone() is None:
                raise RegistrationError("The selected tender no longer exists.")
            self._link(connection, document_id, tender_id)

    def save_analysis(
        self, document_id: int, model_name: str, analysis: ValidatedExtraction, *, run_id: str | None = None,
        review_required: bool = False,
    ) -> int:
        """Store one inference run and stage its corrigendum candidates atomically."""
        classification = analysis.metadata.document_type or "unknown"
        payload = analysis.model_dump(mode="json")
        if classification != "corrigendum":
            payload["verified_changes"] = []
            payload["unverified_changes"] = []
        if classification in {"unknown", "unrelated"}:
            payload["metadata"] = {key: None for key in payload["metadata"]}
            payload["metadata"]["document_type"] = classification
        extraction_json = json.dumps(payload, ensure_ascii=False)
        if classification == "unknown" or payload["unverified_changes"]:
            status = "manual_review"
        elif classification in {"tender", "unrelated"}:
            status = "not_applicable"
        elif payload["verified_changes"]:
            status = "verified"
        else:
            status = "no_changes"

        with self.connect(write=True) as connection:
            inserted = connection.execute(
                """INSERT INTO analyses
                       (document_id, model_name, classification, extraction_json, verification_status, run_id, review_required)
                   VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (run_id) DO NOTHING RETURNING id""",
                (document_id, model_name, classification, extraction_json, status, run_id or uuid4().hex, review_required),
            ).fetchone()
            if inserted is None:
                prior = connection.execute(
                    "SELECT * FROM analyses WHERE run_id = ?", (run_id,)
                ).fetchone()
                if (prior["document_id"], prior["model_name"], prior["extraction_json"], prior["review_required"]) != (
                    document_id, model_name, extraction_json, review_required,
                ):
                    raise RegistrationError("This analysis run was already saved with different data.")
                return prior["id"]

            analysis_id = inserted["id"]
            if not review_required:
                self._activate_analysis(connection, document_id, analysis_id, analysis, classification)
            return analysis_id

    def _activate_analysis(
        self, connection: sqlite3.Connection, document_id: int, analysis_id: int,
        analysis: ValidatedExtraction, classification: str, *, replace_pending: bool = False,
    ) -> None:
        connection.execute("UPDATE documents SET document_type = ? WHERE id = ?", (classification, document_id))
        if classification != "corrigendum":
            return
        document = connection.execute("SELECT tender_id FROM documents WHERE id = ?", (document_id,)).fetchone()
        tender_key = document["tender_id"]
        extracted_id = _optional(analysis.metadata.tender_id)
        if tender_key is None and extracted_id:
            match = connection.execute("SELECT id FROM tenders WHERE tender_id = ?", (extracted_id,)).fetchone()
            if match is not None:
                tender_key = match["id"]
                self._link(connection, document_id, tender_key)
        self._save_candidates(connection, document_id, analysis_id, tender_key, analysis, replace_pending=replace_pending)

    def accept_reprocessing(self, document_id: int, analysis_id: int) -> bool:
        """Activate a reviewed result and supersede obsolete pending rows atomically."""
        with self.connect(write=True) as connection:
            run = connection.execute(
                "SELECT * FROM analyses WHERE id = ? AND document_id = ? AND review_required = 1",
                (analysis_id, document_id),
            ).fetchone()
            if run is None:
                raise RegistrationError("No corrected analysis was found for this document.")
            if run["accepted_at"]:
                return False
            latest = connection.execute("SELECT max(id) FROM analyses WHERE document_id = ?", (document_id,)).fetchone()[0]
            if latest != analysis_id or run["classification"] != "corrigendum":
                raise RegistrationError("Review and accept the latest corrected corrigendum analysis.")
            analysis = ValidatedExtraction.model_validate_json(run["extraction_json"])
            if not analysis.verified_changes:
                raise RegistrationError("Corrected analysis needs verified evidence before it can replace pending candidates.")
            document = self._get_document(connection, document_id)
            linked = document["linked_tender_id"]
            extracted = _optional(analysis.metadata.tender_id)
            if linked and extracted and linked.casefold() != extracted.casefold():
                raise RegistrationError("The corrected tender ID differs from the document's registered tender.")
            connection.execute(
                """UPDATE amendments SET superseded_by_analysis_id = ?
                   WHERE document_id = ? AND application_status = 'pending' AND superseded_by_analysis_id IS NULL""",
                (analysis_id, document_id),
            )
            self._activate_analysis(connection, document_id, analysis_id, analysis, "corrigendum", replace_pending=True)
            connection.execute("UPDATE analyses SET accepted_at = CURRENT_TIMESTAMP WHERE id = ?", (analysis_id,))
            return True

    @staticmethod
    def _save_candidates(
        connection: sqlite3.Connection, document_id: int, analysis_id: int,
        tender_id: int | None, analysis: ValidatedExtraction, *, replace_pending: bool = False,
    ) -> None:
        candidates = [(change, "verified") for change in analysis.verified_changes]
        candidates.extend((item.change, "manual_review") for item in analysis.unverified_changes)
        existing = connection.execute(
            """SELECT * FROM amendments WHERE document_id = ?
               ORDER BY application_status = 'pending', verification_status = 'manual_review', id""",
            (document_id,),
        )
        known = {}
        for row in existing:
            saved_change = DocumentChange(**{
                field: row[field] for field in DocumentChange.model_fields if field in row.keys()
            })
            known.setdefault(_candidate_key(saved_change), row)
        rows = []
        for change, status in candidates:
            field = canonical_field(change.field_name)
            category = "deadline" if field else change.change_type
            key = _candidate_key(change)
            if key not in known:
                known[key] = None
                rows.append((
                    tender_id, document_id, analysis_id, category, change.field_name,
                    change.previous_value, change.revised_value, change.source_page, change.evidence_quote,
                    status, key, field,
                ))
            else:
                prior = known[key]
                if (
                    prior is not None and prior["application_status"] == "pending" and (
                        replace_pending or (
                            prior["superseded_by_analysis_id"] is None and status == "verified"
                            and prior["verification_status"] == "manual_review"
                        )
                    )
                ):
                    connection.execute(
                        """UPDATE amendments SET analysis_id = ?, field_name = ?, previous_value = ?,
                               revised_value = ?, source_page = ?, evidence_quote = ?, verification_status = ?,
                               canonical_field = ?, change_type = ?, superseded_by_analysis_id = NULL
                           WHERE id = ?""",
                        (analysis_id, change.field_name, change.previous_value, change.revised_value,
                         change.source_page, change.evidence_quote, status, field, category, prior["id"]),
                    )
                    known[key] = None
        connection.executemany(
            """INSERT INTO amendments (
                   tender_id, document_id, analysis_id, change_type, field_name, previous_value,
                   revised_value, source_page, evidence_quote, verification_status, candidate_key, canonical_field
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (document_id, candidate_key) DO NOTHING""",
            rows,
        )

    @staticmethod
    def _get_document(connection: sqlite3.Connection, document_id: int) -> sqlite3.Row | None:
        return connection.execute(DOCUMENT_QUERY + " WHERE d.id = ?", (document_id,)).fetchone()

    def get_document(self, document_id: int) -> sqlite3.Row | None:
        with self.connect() as connection:
            return self._get_document(connection, document_id)

    def list_documents(self, *, tender_id: int | None = None) -> list[sqlite3.Row]:
        with self.connect() as connection:
            if tender_id is not None:
                return connection.execute(DOCUMENT_QUERY + " WHERE d.tender_id = ? ORDER BY d.id DESC", (tender_id,)).fetchall()
            return connection.execute(DOCUMENT_QUERY + " ORDER BY d.id DESC").fetchall()

    def list_tenders(self) -> list[sqlite3.Row]:
        with self.connect() as connection:
            return connection.execute(
                """SELECT t.*, count(d.id) AS linked_document_count
                   FROM tenders AS t LEFT JOIN documents AS d ON d.tender_id = t.id
                   GROUP BY t.id ORDER BY t.tender_id"""
            ).fetchall()

    def list_analyses(self, document_id: int) -> list[sqlite3.Row]:
        with self.connect() as connection:
            return connection.execute(
                "SELECT * FROM analyses WHERE document_id = ? ORDER BY id DESC", (document_id,)
            ).fetchall()

    def list_recent_analyses(self, limit: int = 12) -> list[sqlite3.Row]:
        with self.connect() as connection:
            return connection.execute(
                """SELECT a.id, a.document_id, a.analyzed_at, d.original_filename
                   FROM analyses a JOIN documents d ON d.id = a.document_id
                   ORDER BY a.analyzed_at DESC, a.id DESC LIMIT ?""", (limit,),
            ).fetchall()

    def get_amendment(self, amendment_id: int) -> sqlite3.Row:
        with self.connect() as connection:
            return self._get_amendment(connection, amendment_id)

    @staticmethod
    def _get_amendment(connection: sqlite3.Connection, amendment_id: int) -> sqlite3.Row:
        candidate = connection.execute(AMENDMENT_QUERY + " WHERE a.id = ?", (amendment_id,)).fetchone()
        if candidate is None:
            raise AmendmentNotFoundError("The amendment could not be found.")
        return candidate

    def list_pending_amendments(self) -> list[sqlite3.Row]:
        with self.connect() as connection:
            return connection.execute(
                AMENDMENT_QUERY + " WHERE a.application_status = 'pending' AND a.superseded_by_analysis_id IS NULL ORDER BY a.id DESC"
            ).fetchall()

    def apply_amendment(self, amendment_id: int, preview_token: str | None = None) -> bool:
        """Apply one eligible amendment after explicit user confirmation."""
        from amendment_impact import preview, record

        with self.connect(write=True) as connection:
            candidate = self._get_amendment(connection, amendment_id)
            if candidate["application_status"] == "applied":
                return False
            if candidate["application_status"] != "pending" or candidate["superseded_by_analysis_id"] is not None:
                raise AmendmentDecisionError("Only pending amendments can be applied.")
            change = preview(connection, candidate)
            if change["outcome"] != "ready_to_apply":
                raise AmendmentDecisionError(change["reason"])
            deadline = change["domain"] == "reference"
            if (not deadline or preview_token) and preview_token != change["preview_token"]:
                raise AmendmentDecisionError("The impact preview is missing or outdated. Review the current proposed changes again.")
            if deadline:
                cursor = connection.execute(
                    """UPDATE tenders SET submission_deadline = ?,
                           updated_at = strftime('%Y-%m-%d %H:%M:%f', 'now')
                       WHERE id = ? AND submission_deadline = ?""",
                    (candidate["revised_value"], candidate["tender_id"], candidate["current_value"]),
                )
                if cursor.rowcount != 1:
                    raise AmendmentDecisionError("The registered deadline changed. Review the amendment again.")
            history_id = self._record_decision(connection, candidate, "applied",
                                               candidate["current_value"] if deadline else candidate["previous_value"])
            if deadline:
                record_deadline_followups(connection, candidate, history_id)
            record(connection, candidate, history_id, change)
            return True

    def reject_amendment(self, amendment_id: int, reason: str | None = None) -> bool:
        """Record an explicit rejection without changing tender details."""
        with self.connect(write=True) as connection:
            candidate = self._get_amendment(connection, amendment_id)
            if candidate["application_status"] == "rejected":
                return False
            if candidate["application_status"] != "pending" or candidate["superseded_by_analysis_id"] is not None:
                raise AmendmentDecisionError("Only pending amendments can be rejected.")
            self._record_decision(connection, candidate, "rejected", candidate["previous_value"], _optional(reason))
            return True

    @staticmethod
    def _record_decision(
        connection: sqlite3.Connection, candidate: sqlite3.Row, action: str,
        previous_value: str | None, reason: str | None = None,
    ) -> int:
        cursor = connection.execute(
            "UPDATE amendments SET application_status = ? WHERE id = ? AND application_status = 'pending'",
            (action, candidate["id"]),
        )
        if cursor.rowcount != 1:
            raise AmendmentDecisionError("The amendment has already been decided.")
        history = connection.execute(
            """INSERT INTO amendment_history (
                   tender_id, amendment_id, document_id, field_name, previous_value,
                   revised_value, source_page, evidence_quote, action, rejection_reason
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id""",
            (
                candidate["tender_id"], candidate["id"], candidate["document_id"], candidate["field_name"],
                previous_value, candidate["revised_value"], candidate["source_page"],
                candidate["evidence_quote"], action, reason,
            ),
        ).fetchone()
        return history["id"]

    def list_amendment_history(self, tender_id: int | None = None) -> list[sqlite3.Row]:
        query = """
            SELECT h.*, t.tender_id AS registered_tender_id, t.title AS tender_title, d.original_filename
            FROM amendment_history AS h
            JOIN documents AS d ON d.id = h.document_id
            LEFT JOIN tenders AS t ON t.id = h.tender_id
        """
        with self.connect() as connection:
            if tender_id is None:
                return connection.execute(query + " ORDER BY h.id DESC").fetchall()
            return connection.execute(query + " WHERE h.tender_id = ? ORDER BY h.id DESC", (tender_id,)).fetchall()

    def list_watchlist(self) -> list[sqlite3.Row]:
        with self.connect() as connection:
            return connection.execute(
                """SELECT t.*,
                       (SELECT count(*) FROM amendments a WHERE a.tender_id = t.id
                        AND a.application_status = 'pending' AND a.superseded_by_analysis_id IS NULL) AS pending_count,
                       (SELECT count(*) FROM amendments a WHERE a.tender_id = t.id
                        AND a.application_status = 'applied') AS applied_count,
                       (SELECT count(*) FROM checklist_tasks c WHERE c.tender_id = t.id
                        AND c.status != 'completed' AND c.superseded_at IS NULL) AS open_task_count,
                       ((SELECT count(*) FROM alerts a WHERE a.tender_id = t.id AND a.is_read = 0) +
                        (SELECT count(*) FROM reassessment_alerts a WHERE a.tender_id = t.id AND a.is_read = 0)) AS unread_count
                   FROM tenders t ORDER BY t.tender_id"""
            ).fetchall()

    def navigation_counts(self) -> tuple[int, int]:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT (SELECT count(*) FROM amendments WHERE application_status = 'pending'
                           AND superseded_by_analysis_id IS NULL) AS pending,
                           ((SELECT count(*) FROM alerts WHERE is_read = 0) +
                            (SELECT count(*) FROM reassessment_alerts WHERE is_read = 0)) AS unread"""
            ).fetchone()
            return row["pending"], row["unread"]

    def list_alerts(self, *, tender_id: int | None = None, unread_only: bool = False) -> list[sqlite3.Row]:
        with self.connect() as connection:
            args = (tender_id, tender_id, unread_only)
            deadline = connection.execute(
                """SELECT a.*, h.previous_value, h.revised_value, h.document_id, d.original_filename, t.tender_id AS tender_code
                   FROM alerts a JOIN amendment_history h ON h.id = a.history_id
                   JOIN documents d ON d.id = h.document_id JOIN tenders t ON t.id = a.tender_id
                   WHERE (? IS NULL OR a.tender_id = ?) AND (? = 0 OR a.is_read = 0)
                   ORDER BY a.id DESC""",
                args,
            ).fetchall()
            impact = connection.execute(
                """SELECT -r.id AS id,r.tender_id,r.amendment_id,j.history_id,r.alert_type,r.title,r.message,r.severity,
                          a.source_page,a.evidence_quote,r.is_read,r.created_at,r.read_at,r.deduplication_key,
                          r.previous_value,r.revised_value,a.document_id,d.original_filename,t.tender_id AS tender_code
                   FROM reassessment_alerts r JOIN amendment_reassessments j ON j.id=r.reassessment_id
                   JOIN amendments a ON a.id=r.amendment_id JOIN documents d ON d.id=a.document_id JOIN tenders t ON t.id=r.tender_id
                   WHERE (? IS NULL OR r.tender_id=?) AND (?=0 OR r.is_read=0) ORDER BY r.id DESC""", args,
            ).fetchall()
            return sorted([*deadline, *impact], key=lambda row: (row["created_at"], abs(row["id"])), reverse=True)

    def mark_alerts_read(self, *, alert_id: int | None = None) -> int:
        with self.connect(write=True) as connection:
            targets = (("alerts", None), ("reassessment_alerts", None)) if alert_id is None else (
                (("reassessment_alerts", -alert_id),) if alert_id < 0 else (("alerts", alert_id),)
            )
            return sum(connection.execute(
                f"""UPDATE {table} SET is_read=1,read_at=CURRENT_TIMESTAMP
                    WHERE is_read=0 AND (? IS NULL OR id=?)""", (identifier, identifier),
            ).rowcount for table, identifier in targets)

    def list_checklist(self, *, tender_id: int | None = None) -> list[sqlite3.Row]:
        with self.connect() as connection:
            return connection.execute(
                """SELECT c.*, t.tender_id AS tender_code, COALESCE(a.evidence_quote, rt.evidence_quote) AS evidence_quote,
                          COALESCE(a.source_page, rt.source_page) AS source_page,
                          COALESCE(d.original_filename, rd.original_filename) AS original_filename,
                          COALESCE(a.document_id, rr.document_id) AS document_id, rt.requirement_id,
                          EXISTS(SELECT 1 FROM amendment_history newer WHERE newer.tender_id = c.tender_id
                                 AND newer.action = 'applied' AND newer.id > h.id) AS newer_deadline
                   FROM checklist_tasks c JOIN tenders t ON t.id = c.tender_id
                   LEFT JOIN amendments a ON a.id = c.amendment_id
                   LEFT JOIN documents d ON d.id = a.document_id
                   LEFT JOIN amendment_history h ON h.amendment_id = c.amendment_id
                   LEFT JOIN requirement_tasks rt ON rt.task_id = c.id
                   LEFT JOIN document_requirements rq ON rq.id = rt.requirement_id
                   LEFT JOIN requirement_runs rr ON rr.id = rq.run_id
                   LEFT JOIN documents rd ON rd.id = rr.document_id
                   WHERE (? IS NULL OR c.tender_id = ?)
                   ORDER BY t.tender_id, c.id DESC""",
                (tender_id, tender_id),
            ).fetchall()

    def update_checklist_task(self, task_id: int, *, status: str, due_date: date | None) -> None:
        if status not in {"pending", "in_progress", "completed"}:
            raise ValueError("Invalid checklist status.")
        if due_date is not None and type(due_date) is not date:
            raise ValueError("Use a calendar date for the task due date.")
        with self.connect(write=True) as connection:
            task = connection.execute(
                """SELECT c.*, EXISTS(SELECT 1 FROM amendment_history newer
                       WHERE newer.tender_id = c.tender_id AND newer.action = 'applied' AND newer.id > h.id) AS newer_deadline
                   FROM checklist_tasks c LEFT JOIN amendment_history h ON h.amendment_id = c.amendment_id
                   WHERE c.id = ?""", (task_id,),
            ).fetchone()
            if task is None or task["superseded_at"] is not None:
                raise ValueError("The task is missing or has been superseded.")
            if task["newer_deadline"] and task["status"] == "completed" and status != "completed":
                raise ValueError("This completed task belongs to an older deadline. Use the latest checklist.")
            connection.execute(
                """UPDATE checklist_tasks SET status = ?, due_date = ?, updated_at = CURRENT_TIMESTAMP,
                       completed_at = CASE WHEN ? = 'completed' THEN coalesce(completed_at, CURRENT_TIMESTAMP) END
                   WHERE id = ?""",
                (status, due_date.isoformat() if due_date else None, status, task_id),
            )
