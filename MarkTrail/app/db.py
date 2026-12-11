from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator


BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = BASE_DIR / "data" / "marktrail.db"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def hash_password(password: str, salt: bytes | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    return salt.hex(), digest.hex()


def verify_password(password: str, salt_hex: str, digest_hex: str) -> bool:
    _, candidate = hash_password(password, bytes.fromhex(salt_hex))
    return hmac.compare_digest(candidate, digest_hex)


class Database:
    def __init__(self, path: str | Path | None = None) -> None:
        raw_path = path or os.getenv("MARKTRAIL_DB_PATH") or DEFAULT_DB_PATH
        self.path = Path(raw_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _migrate_workflow_schema(self) -> None:
        conn = self.connect()
        try:
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute("BEGIN IMMEDIATE")

            users_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'users'"
            ).fetchone()
            if users_sql and (
                "'portal_operator'" not in users_sql["sql"]
                or "'senate_office'" not in users_sql["sql"]
                or "'registry'" not in users_sql["sql"]
            ):
                existing_user_columns = {
                    row["name"]
                    for row in conn.execute("PRAGMA table_info(users)").fetchall()
                }
                source_columns = [
                    "id",
                    "username",
                    "full_name",
                    "role",
                    "password_salt",
                    "password_hash",
                    "active" if "active" in existing_user_columns else "1",
                    "must_change_password" if "must_change_password" in existing_user_columns else "0",
                    "reg_number" if "reg_number" in existing_user_columns else "NULL",
                    "access_until" if "access_until" in existing_user_columns else "NULL",
                    "created_at",
                ]
                conn.execute(
                    """
                    CREATE TABLE users_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT NOT NULL UNIQUE,
                        full_name TEXT NOT NULL,
                        role TEXT NOT NULL CHECK (
                            role IN (
                                'student','lecturer','reviewer','exam_office',
                                'portal_operator','senate_office','registry','admin'
                            )
                        ),
                        password_salt TEXT NOT NULL,
                        password_hash TEXT NOT NULL,
                        active INTEGER NOT NULL DEFAULT 1,
                        must_change_password INTEGER NOT NULL DEFAULT 0,
                        reg_number TEXT,
                        access_until TEXT,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO users_new "
                    "(id, username, full_name, role, password_salt, password_hash, "
                    "active, must_change_password, reg_number, access_until, created_at) "
                    "SELECT " + ", ".join(source_columns) + " FROM users"
                )
                conn.execute("DROP TABLE users")
                conn.execute("ALTER TABLE users_new RENAME TO users")

            # Add must_change_password column to existing portal_operator-aware users tables
            users_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(users)").fetchall()
            }
            if users_cols:  # table exists
                if "must_change_password" not in users_cols:
                    conn.execute(
                        "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0"
                    )
                if "reg_number" not in users_cols:
                    conn.execute(
                        "ALTER TABLE users ADD COLUMN reg_number TEXT"
                    )
                if "access_until" not in users_cols:
                    conn.execute(
                        "ALTER TABLE users ADD COLUMN access_until TEXT"
                    )

            notification_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(notifications)").fetchall()
            }
            if notification_cols:
                for name, definition in (
                    ("lifecycle_status", "TEXT NOT NULL DEFAULT 'CREATED'"),
                    ("deduplication_key", "TEXT"),
                    ("delivered_at", "TEXT"),
                    ("acknowledged_at", "TEXT"),
                    ("failure_reason", "TEXT"),
                ):
                    if name not in notification_cols:
                        conn.execute(
                            f"ALTER TABLE notifications ADD COLUMN {name} {definition}"
                        )

            reports_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'missing_reports'"
            ).fetchone()
            if reports_sql and "'REJECTED'" not in reports_sql["sql"]:
                conn.execute(
                    """
                    CREATE TABLE missing_reports_new (
                        id TEXT PRIMARY KEY,
                        assessment_id TEXT NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
                        student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        status TEXT NOT NULL CHECK (
                            status IN ('OPEN','PENDING_REVIEW','RESOLVED','REJECTED')
                        ),
                        opened_at TEXT NOT NULL,
                        resolution_type TEXT,
                        resolution_mark REAL,
                        lecturer_note TEXT,
                        resolved_by INTEGER REFERENCES users(id),
                        resolved_at TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO missing_reports_new
                    SELECT id, assessment_id, student_id, status, opened_at,
                           resolution_type, resolution_mark, lecturer_note,
                           resolved_by, resolved_at
                    FROM missing_reports
                    """
                )
                conn.execute("DROP TABLE missing_reports")
                conn.execute("ALTER TABLE missing_reports_new RENAME TO missing_reports")

            batches_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'batches'"
            ).fetchone()
            if batches_sql and "pipeline_stage" not in batches_sql["sql"]:
                conn.execute(
                    """
                    ALTER TABLE batches
                    ADD COLUMN pipeline_stage TEXT NOT NULL DEFAULT 'PUBLISHED'
                    CHECK (
                        pipeline_stage IN (
                            'DEPARTMENT_REVIEW','EXAM_OFFICE','PORTAL_IMPORT','PUBLISHED'
                        )
                    )
                    """
                )
                conn.execute(
                    """
                    UPDATE batches
                    SET pipeline_stage = 'DEPARTMENT_REVIEW'
                    WHERE status IN ('SUBMITTED','AMENDED')
                    """
                )

            # Add submission_deadline to assessments if missing
            assess_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(assessments)").fetchall()
            }
            if assess_cols and "submission_deadline" not in assess_cols:
                conn.execute(
                    "ALTER TABLE assessments ADD COLUMN submission_deadline TEXT"
                )
            if assess_cols and "release_policy" not in assess_cols:
                conn.execute(
                    """
                    ALTER TABLE assessments
                    ADD COLUMN release_policy TEXT NOT NULL DEFAULT 'UNCLASSIFIED'
                    CHECK (release_policy IN ('DIRECT','SENATE','UNCLASSIFIED'))
                    """
                )

            batch_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(batches)").fetchall()
            }
            if batch_cols and "senate_status" not in batch_cols:
                conn.execute(
                    """
                    ALTER TABLE batches
                    ADD COLUMN senate_status TEXT NOT NULL DEFAULT 'NOT_REQUIRED'
                    CHECK (
                        senate_status IN (
                            'NOT_REQUIRED','PENDING','DEFERRED','APPROVED'
                        )
                    )
                    """
                )

            senate_columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(senate_decisions)").fetchall()
            }
            if senate_columns and "revision" not in senate_columns:
                conn.execute(
                    "ALTER TABLE senate_decisions ADD COLUMN revision INTEGER NOT NULL DEFAULT 0"
                )
                conn.execute(
                    """
                    UPDATE batches
                    SET senate_status = 'PENDING'
                    WHERE senate_status IN ('APPROVED','DEFERRED')
                      AND id IN (
                        SELECT d.batch_id
                        FROM senate_decisions d
                        WHERE d.revision = 0
                      )
                      AND EXISTS (
                        SELECT 1 FROM assessments a
                        WHERE a.id = batches.assessment_id
                          AND a.release_policy = 'SENATE'
                      )
                    """
                )

            revisions_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(batch_revisions)").fetchall()
            }
            if revisions_cols:
                if "commitment_salt" not in revisions_cols:
                    conn.execute(
                        "ALTER TABLE batch_revisions ADD COLUMN commitment_salt TEXT"
                    )
                if "canonical_marks" not in revisions_cols:
                    conn.execute(
                        "ALTER TABLE batch_revisions ADD COLUMN canonical_marks TEXT"
                    )

            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.close()

    def init(self, seed_demo: bool = False) -> None:
        self._migrate_workflow_schema()
        with self.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    full_name TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (
                        role IN (
                            'student','lecturer','reviewer','exam_office',
                            'portal_operator','senate_office','registry','admin'
                        )
                    ),
                    password_salt TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    must_change_password INTEGER NOT NULL DEFAULT 0,
                    reg_number TEXT,
                    access_until TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS courses (
                    id TEXT PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    lecturer_id INTEGER REFERENCES users(id),
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS enrollments (
                    course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                    student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (course_id, student_id)
                );

                CREATE TABLE IF NOT EXISTS assessments (
                    id TEXT PRIMARY KEY,
                    course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    max_mark REAL NOT NULL CHECK (max_mark > 0),
                    submission_deadline TEXT,
                    release_policy TEXT NOT NULL DEFAULT 'UNCLASSIFIED'
                        CHECK (release_policy IN ('DIRECT','SENATE','UNCLASSIFIED')),
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS batches (
                    id TEXT PRIMARY KEY,
                    assessment_id TEXT NOT NULL UNIQUE REFERENCES assessments(id) ON DELETE CASCADE,
                    submitted_by INTEGER NOT NULL REFERENCES users(id),
                    status TEXT NOT NULL CHECK (status IN ('SUBMITTED','VERIFIED','AMENDED')),
                    student_count INTEGER NOT NULL,
                    marks_hash TEXT NOT NULL,
                    commitment_salt TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1,
                    chain_state TEXT NOT NULL CHECK (
                        chain_state IN ('PENDING','CONFIRMED','ERROR','LOCAL_ONLY')
                    ),
                    chain_tx_hash TEXT,
                    submitted_at TEXT NOT NULL,
                    verified_by INTEGER REFERENCES users(id),
                    verified_at TEXT,
                    pipeline_stage TEXT NOT NULL CHECK (
                        pipeline_stage IN (
                            'DEPARTMENT_REVIEW','EXAM_OFFICE','PORTAL_IMPORT','PUBLISHED'
                        )
                    ),
                    senate_status TEXT NOT NULL DEFAULT 'NOT_REQUIRED' CHECK (
                        senate_status IN ('NOT_REQUIRED','PENDING','DEFERRED','APPROVED')
                    )
                );

                CREATE TABLE IF NOT EXISTS batch_revisions (
                    batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
                    revision INTEGER NOT NULL,
                    marks_hash TEXT NOT NULL,
                    reason_hash TEXT NOT NULL,
                    commitment_salt TEXT,
                    canonical_marks TEXT,
                    kind TEXT NOT NULL CHECK (kind IN ('SUBMISSION','AMENDMENT')),
                    actor_id INTEGER NOT NULL REFERENCES users(id),
                    chain_state TEXT NOT NULL,
                    chain_tx_hash TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (batch_id, revision)
                );

                CREATE TABLE IF NOT EXISTS assessment_marks (
                    assessment_id TEXT NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
                    student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    candidate_mark REAL,
                    candidate_status TEXT NOT NULL CHECK (
                        candidate_status IN ('RECORDED','MISSING','NO_MARK')
                    ),
                    published_mark REAL,
                    published_status TEXT NOT NULL CHECK (
                        published_status IN ('RECORDED','MISSING','NO_MARK')
                    ),
                    batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (assessment_id, student_id)
                );

                CREATE TABLE IF NOT EXISTS mark_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    assessment_id TEXT NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
                    student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
                    old_mark REAL,
                    new_mark REAL,
                    old_status TEXT NOT NULL,
                    new_status TEXT NOT NULL,
                    actor_id INTEGER NOT NULL REFERENCES users(id),
                    action TEXT NOT NULL,
                    reason TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS missing_reports (
                    id TEXT PRIMARY KEY,
                    assessment_id TEXT NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
                    student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    status TEXT NOT NULL CHECK (
                        status IN ('OPEN','PENDING_REVIEW','RESOLVED','REJECTED')
                    ),
                    opened_at TEXT NOT NULL,
                    resolution_type TEXT,
                    resolution_mark REAL,
                    lecturer_note TEXT,
                    resolved_by INTEGER REFERENCES users(id),
                    resolved_at TEXT
                );

                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    actor_id INTEGER REFERENCES users(id),
                    action TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    chain_tx_hash TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    event_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    read_at TEXT,
                    lifecycle_status TEXT NOT NULL DEFAULT 'CREATED',
                    deduplication_key TEXT,
                    delivered_at TEXT,
                    acknowledged_at TEXT,
                    failure_reason TEXT
                );

                CREATE TABLE IF NOT EXISTS course_lecturers (
                    course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                    lecturer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    active INTEGER NOT NULL DEFAULT 1,
                    assigned_at TEXT NOT NULL,
                    assigned_by INTEGER REFERENCES users(id),
                    PRIMARY KEY (course_id, lecturer_id)
                );

                CREATE TABLE IF NOT EXISTS assessment_components (
                    id TEXT PRIMARY KEY,
                    assessment_id TEXT NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
                    component_name TEXT NOT NULL,
                    component_type TEXT NOT NULL,
                    max_mark REAL NOT NULL CHECK (max_mark > 0),
                    weight_percent REAL NOT NULL DEFAULT 0 CHECK (weight_percent >= 0),
                    weighted INTEGER NOT NULL DEFAULT 0,
                    release_policy TEXT NOT NULL DEFAULT 'UNCLASSIFIED',
                    academic_year TEXT,
                    semester TEXT,
                    deadline TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS roster_snapshots (
                    id TEXT PRIMARY KEY,
                    course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                    assessment_id TEXT NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL,
                    source_hash TEXT NOT NULL,
                    created_by INTEGER NOT NULL REFERENCES users(id),
                    created_at TEXT NOT NULL,
                    UNIQUE (course_id, assessment_id, version)
                );

                CREATE TABLE IF NOT EXISTS roster_snapshot_candidates (
                    snapshot_id TEXT NOT NULL REFERENCES roster_snapshots(id) ON DELETE CASCADE,
                    student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    registration_number TEXT NOT NULL,
                    full_name TEXT NOT NULL,
                    PRIMARY KEY (snapshot_id, student_id)
                );

                CREATE TABLE IF NOT EXISTS workbook_templates (
                    id TEXT PRIMARY KEY,
                    assessment_id TEXT NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
                    snapshot_id TEXT NOT NULL REFERENCES roster_snapshots(id) ON DELETE RESTRICT,
                    generated_by INTEGER NOT NULL REFERENCES users(id),
                    sha256 TEXT NOT NULL,
                    generated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS workbook_upload_attempts (
                    id TEXT PRIMARY KEY,
                    template_id TEXT NOT NULL REFERENCES workbook_templates(id) ON DELETE RESTRICT,
                    uploaded_by INTEGER NOT NULL REFERENCES users(id),
                    sha256 TEXT NOT NULL,
                    valid INTEGER NOT NULL,
                    preview_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS registration_exceptions (
                    id TEXT PRIMARY KEY,
                    student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                    assessment_id TEXT REFERENCES assessments(id) ON DELETE SET NULL,
                    exception_type TEXT NOT NULL,
                    description TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (
                        status IN ('PENDING','APPROVED','REJECTED','WITHDRAWN')
                    ),
                    evidence_preserved INTEGER NOT NULL DEFAULT 1,
                    opened_by INTEGER NOT NULL REFERENCES users(id),
                    decided_by INTEGER REFERENCES users(id),
                    decision_reason TEXT,
                    created_at TEXT NOT NULL,
                    decided_at TEXT
                );

                CREATE TABLE IF NOT EXISTS examination_cases (
                    id TEXT PRIMARY KEY,
                    student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    course_id TEXT REFERENCES courses(id) ON DELETE SET NULL,
                    assessment_id TEXT REFERENCES assessments(id) ON DELETE SET NULL,
                    category TEXT NOT NULL,
                    description TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'RECEIVED',
                    owner_id INTEGER REFERENCES users(id),
                    owner_role TEXT,
                    resolution_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS examination_case_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id TEXT NOT NULL REFERENCES examination_cases(id) ON DELETE CASCADE,
                    actor_id INTEGER REFERENCES users(id),
                    action TEXT NOT NULL,
                    details TEXT NOT NULL,
                    visibility TEXT NOT NULL DEFAULT 'STUDENT',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS academic_notices (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    scope_type TEXT NOT NULL DEFAULT 'ALL',
                    scope_id TEXT,
                    academic_year TEXT,
                    semester TEXT,
                    publish_at TEXT,
                    expires_at TEXT,
                    created_by INTEGER NOT NULL REFERENCES users(id),
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS senate_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE RESTRICT,
                    decision_number INTEGER NOT NULL,
                    revision INTEGER NOT NULL CHECK (revision > 0),
                    decision TEXT NOT NULL CHECK (decision IN ('APPROVED','DEFERRED')),
                    meeting_reference TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    actor_id INTEGER NOT NULL REFERENCES users(id),
                    created_at TEXT NOT NULL,
                    UNIQUE (batch_id, decision_number)
                );

                CREATE TRIGGER IF NOT EXISTS senate_decisions_no_update
                BEFORE UPDATE ON senate_decisions
                BEGIN
                    SELECT RAISE(ABORT, 'Senate decision history is append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS senate_decisions_no_delete
                BEFORE DELETE ON senate_decisions
                BEGIN
                    SELECT RAISE(ABORT, 'Senate decision history is append-only');
                END;

                CREATE INDEX IF NOT EXISTS idx_senate_decisions_batch
                    ON senate_decisions(batch_id, decision_number);

                CREATE INDEX IF NOT EXISTS idx_assessment_marks_student
                    ON assessment_marks(student_id);

                CREATE INDEX IF NOT EXISTS idx_reports_assessment_status
                    ON missing_reports(assessment_id, status);

                CREATE INDEX IF NOT EXISTS idx_audit_entity
                    ON audit_events(entity_type, entity_id, created_at);

                CREATE INDEX IF NOT EXISTS idx_notifications_user_created
                    ON notifications(user_id, created_at);
                """
            )

        # Additive case-tracking migrations. Legacy staff notes are private by
        # default; only the original case receipt remains visible to students.
        with self.transaction() as conn:
            case_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(examination_cases)").fetchall()
            }
            if "owner_role" not in case_columns:
                conn.execute("ALTER TABLE examination_cases ADD COLUMN owner_role TEXT")
            conn.execute(
                """
                UPDATE examination_cases
                SET owner_role = (SELECT role FROM users WHERE users.id = examination_cases.owner_id)
                WHERE owner_role IS NULL AND owner_id IS NOT NULL
                """
            )
            event_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(examination_case_events)").fetchall()
            }
            if "visibility" not in event_columns:
                conn.execute(
                    "ALTER TABLE examination_case_events ADD COLUMN visibility TEXT NOT NULL DEFAULT 'STUDENT'"
                )
                conn.execute(
                    """
                    UPDATE examination_case_events SET visibility = 'STAFF'
                    WHERE action NOT IN ('RECEIVED', 'CASE_RECEIVED')
                    """
                )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_examination_cases_owner_queue
                ON examination_cases(owner_role, owner_id, status, updated_at)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_examination_case_events_visibility
                ON examination_case_events(case_id, visibility, created_at)
                """
            )

        self._backfill_current_revision_commitments()

        if seed_demo:
            self.seed_demo()

    def _backfill_current_revision_commitments(self) -> None:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """
                SELECT r.batch_id, r.revision, r.marks_hash, b.commitment_salt
                FROM batch_revisions r
                JOIN batches b ON b.id = r.batch_id AND b.revision = r.revision
                WHERE r.commitment_salt IS NULL OR r.canonical_marks IS NULL
                """
            ).fetchall()
            for revision in rows:
                marks = conn.execute(
                    """
                    SELECT m.student_id, m.candidate_mark AS mark,
                           m.candidate_status AS status, u.reg_number
                    FROM assessment_marks m
                    JOIN users u ON u.id = m.student_id
                    WHERE m.batch_id = ?
                    ORDER BY m.student_id
                    """,
                    (revision["batch_id"],),
                ).fetchall()
                candidate_snapshots = [
                    [
                        {
                            "student_id": int(mark["student_id"]),
                            "mark": mark["mark"],
                            "status": mark["status"],
                        }
                        for mark in marks
                    ],
                    [
                        {
                            "student_id": int(mark["student_id"]),
                            "registration_number": (mark["reg_number"] or "").strip().upper(),
                            "mark": mark["mark"],
                            "status": mark["status"],
                        }
                        if mark["status"] == "RECORDED"
                        else {
                            "student_id": int(mark["student_id"]),
                            "mark": mark["mark"],
                            "status": mark["status"],
                        }
                        for mark in marks
                    ],
                ]
                for candidate in candidate_snapshots:
                    canonical = json.dumps(
                        candidate,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    computed_hash = "0x" + hashlib.sha256(
                        (revision["commitment_salt"] + "|" + canonical).encode("utf-8")
                    ).hexdigest()
                    if computed_hash.lower() != revision["marks_hash"].lower():
                        continue
                    conn.execute(
                        """
                        UPDATE batch_revisions
                        SET commitment_salt = ?, canonical_marks = ?
                        WHERE batch_id = ? AND revision = ?
                        """,
                        (
                            revision["commitment_salt"],
                            canonical,
                            revision["batch_id"],
                            revision["revision"],
                        ),
                    )
                    break
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def seed_demo(self) -> None:
        with self.transaction() as conn:
            existing = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
            if existing:
                return

            def add_user(
                username: str,
                full_name: str,
                role: str,
                password: str,
                reg_number: str | None = None,
            ) -> int:
                salt, digest = hash_password(password)
                cur = conn.execute(
                    """
                    INSERT INTO users
                    (username, full_name, role, password_salt, password_hash,
                     must_change_password, reg_number, created_at)
                    VALUES (?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (username, full_name, role, salt, digest, reg_number, utc_now()),
                )
                return int(cur.lastrowid)

            admin_id = add_user("admin", "MarkTrail Admin", "admin", "admin123")
            lecturer_id = add_user("lecturer", "Dr. Alex Njoroge", "lecturer", "lecturer123")
            reviewer_id = add_user("reviewer", "Prof. Grace Wambui", "reviewer", "reviewer123")
            student_id = add_user("student", "Jane Doe", "student", "student123", "SCT/001/2025")
            add_user("student2", "Brian Otieno", "student", "student123", "SCT/002/2025")
            add_user("exam_office", "Academic Office", "exam_office", "office123")
            add_user("senate_office", "University Senate Secretariat", "senate_office", "senate123")
            add_user("portal_operator", "Portal Operator", "portal_operator", "portal123")
            add_user("registry", "Academic Registry", "registry", "registry123")

            course_id = "course-csc201"
            conn.execute(
                """
                INSERT INTO courses (id, code, title, lecturer_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (course_id, "CSC 201", "Smart Contract Fundamentals", lecturer_id, utc_now()),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO course_lecturers
                (course_id, lecturer_id, active, assigned_at)
                VALUES (?, ?, 1, ?)
                """,
                (course_id, lecturer_id, utc_now()),
            )

            conn.execute(
                """
                INSERT INTO enrollments (course_id, student_id, created_at)
                VALUES (?, ?, ?), (?, ?, ?)
                """,
                (course_id, student_id, utc_now(), course_id, student_id + 1, utc_now()),
            )

            assessments = [
                ("assessment-cat1", "CAT 1", 20, "DIRECT"),
                ("assessment-cat2", "CAT 2", 20, "DIRECT"),
                ("assessment-exam", "Final Exam", 60, "SENATE"),
                ("assessment-demo-upload", "CAT 3 (Ready to upload)", 20, "DIRECT"),
            ]

            for assessment_id, name, max_mark, release_policy in assessments:
                conn.execute(
                    """
                    INSERT INTO assessments
                    (id, course_id, name, max_mark, release_policy, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (assessment_id, course_id, name, max_mark, release_policy, utc_now()),
                )

            self._seed_verified_batch(
                conn,
                "assessment-cat1",
                lecturer_id,
                {
                    student_id: (18.0, "RECORDED"),
                    student_id + 1: (15.0, "RECORDED"),
                },
                reason="demo initial submission",
            )

            self._seed_verified_batch(
                conn,
                "assessment-cat2",
                lecturer_id,
                {
                    student_id: (None, "MISSING"),
                    student_id + 1: (16.0, "RECORDED"),
                },
                reason="demo initial submission with one missing mark",
            )

            self._seed_verified_batch(
                conn,
                "assessment-exam",
                lecturer_id,
                {
                    student_id: (47.0, "RECORDED"),
                    student_id + 1: (41.0, "RECORDED"),
                },
                reason="demo initial submission",
            )

            conn.execute(
                """
                INSERT INTO audit_events
                (entity_type, entity_id, actor_id, action, metadata_json, created_at)
                VALUES ('SYSTEM', 'seed', ?, 'DEMO_DATA_SEEDED', ?, ?)
                """,
                (
                    admin_id,
                    json.dumps({"course": "CSC 201"}),
                    utc_now(),
                ),
            )

    def _seed_verified_batch(
        self,
        conn: sqlite3.Connection,
        assessment_id: str,
        lecturer_id: int,
        marks: dict[int, tuple[float | None, str]],
        reason: str,
    ) -> None:
        batch_id = "0x" + hashlib.sha256(
            f"seed:{assessment_id}".encode("utf-8")
        ).hexdigest()
        salt = secrets.token_hex(16)

        rows = []
        for sid in sorted(marks):
            mark, status = marks[sid]
            rows.append({"student_id": sid, "mark": mark, "status": status})

        canonical = json.dumps(rows, sort_keys=True, separators=(",", ":"))
        marks_hash = "0x" + hashlib.sha256(
            (salt + "|" + canonical).encode("utf-8")
        ).hexdigest()

        now = utc_now()
        assessment_policy = conn.execute(
            "SELECT release_policy FROM assessments WHERE id = ?",
            (assessment_id,),
        ).fetchone()["release_policy"]
        senate_status = "APPROVED" if assessment_policy == "SENATE" else "NOT_REQUIRED"
        senate_actor = conn.execute(
            "SELECT id FROM users WHERE role = 'senate_office' ORDER BY id LIMIT 1"
        ).fetchone()
        conn.execute(
            """
            INSERT INTO batches
            (id, assessment_id, submitted_by, status, student_count, marks_hash,
             commitment_salt, revision, chain_state, submitted_at, verified_by,
             verified_at, pipeline_stage, senate_status)
            VALUES (?, ?, ?, 'VERIFIED', ?, ?, ?, 1, 'LOCAL_ONLY', ?, ?, ?, 'PUBLISHED', ?)
            """,
            (
                batch_id,
                assessment_id,
                lecturer_id,
                len(rows),
                marks_hash,
                salt,
                now,
                lecturer_id,
                now,
                senate_status,
            ),
        )
        if senate_status == "APPROVED":
            if not senate_actor:
                raise RuntimeError("Demo Senate account is required for Senate-gated seed assessments.")
            conn.execute(
                """
                INSERT INTO senate_decisions
                (batch_id, decision_number, revision, decision, meeting_reference, reason, actor_id, created_at)
                VALUES (?, 1, 1, 'APPROVED', 'DEMO-SENATE-MEETING-001',
                        'Synthetic demo approval for a pre-published sample result.', ?, ?)
                """,
                (batch_id, int(senate_actor["id"]), now),
            )

        reason_hash = "0x" + hashlib.sha256(reason.encode("utf-8")).hexdigest()
        conn.execute(
            """
            INSERT INTO batch_revisions
            (batch_id, revision, marks_hash, reason_hash, commitment_salt,
             canonical_marks, kind, actor_id,
             chain_state, created_at)
            VALUES (?, 1, ?, ?, ?, ?, 'SUBMISSION', ?, 'LOCAL_ONLY', ?)
            """,
            (batch_id, marks_hash, reason_hash, salt, canonical, lecturer_id, now),
        )

        for sid, (mark, status) in marks.items():
            conn.execute(
                """
                INSERT INTO assessment_marks
                (assessment_id, student_id, candidate_mark, candidate_status,
                 published_mark, published_status, batch_id, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (assessment_id, sid, mark, status, mark, status, batch_id, now),
            )

        stage_actors = {
            row["username"]: row["id"]
            for row in conn.execute(
                """
                SELECT id, username FROM users
                WHERE username IN ('reviewer', 'exam_office', 'senate_office', 'portal_operator')
                """
            ).fetchall()
        }
        seed_events = [
            (lecturer_id, "BATCH_SUBMITTED", {"reason": reason}),
            (stage_actors.get("reviewer", lecturer_id), "BATCH_VERIFIED", {"published": False}),
        ]
        if "exam_office" in stage_actors and "portal_operator" in stage_actors:
            seed_events.append((stage_actors["exam_office"], "EXAM_OFFICE_PROCESSED", {}))
            if senate_status == "APPROVED" and "senate_office" in stage_actors:
                seed_events.append((
                    stage_actors["senate_office"],
                    "SENATE_APPROVED",
                    {"meeting_reference": "DEMO-SENATE-MEETING-001"},
                ))
            seed_events.append(
                (stage_actors["portal_operator"], "PORTAL_IMPORTED", {"published": True})
            )
        for actor_id, action, metadata in seed_events:
            conn.execute(
                """
                INSERT INTO audit_events
                (entity_type, entity_id, actor_id, action, metadata_json, created_at)
                VALUES ('BATCH', ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    actor_id,
                    action,
                    json.dumps(
                        {"chain_state": "LOCAL_ONLY", **metadata},
                        sort_keys=True,
                    ),
                    now,
                ),
            )

    def cleanup_sessions(self) -> None:
        with self.transaction() as conn:
            conn.execute(
                "DELETE FROM sessions WHERE expires_at < ?",
                (utc_now(),),
            )

    def create_session(self, user_id: int, hours: int = 12) -> str:
        session_id = secrets.token_urlsafe(32)
        expires = datetime.now(timezone.utc) + timedelta(hours=hours)
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO sessions (id, user_id, expires_at) VALUES (?, ?, ?)",
                (session_id, user_id, expires.isoformat()),
            )
        return session_id

    def get_session_user(self, session_id: str) -> sqlite3.Row | None:
        self.cleanup_sessions()
        conn = self.connect()
        try:
            return conn.execute(
                """
                SELECT u.*
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.id = ? AND s.expires_at >= ? AND u.active = 1
                  AND (u.access_until IS NULL OR date(u.access_until) >= date('now'))
                """,
                (session_id, utc_now()),
            ).fetchone()
        finally:
            conn.close()

    def delete_session(self, session_id: str) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
