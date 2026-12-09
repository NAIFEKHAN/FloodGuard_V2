"""SQLite persistence and migrations for Super Admin auth, resident users, and warning emails."""

from __future__ import annotations

import csv
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

from backend.app import sensor_store


ROOT = Path(__file__).resolve().parents[2]
VILLAGE_MASTER = ROOT / "data" / "processed" / "nilgiris_villages.csv"
PASSWORD_ITERATIONS = 600_000
DEFAULT_SESSION_TTL_MINUTES = 480
EMAIL_REGEX = re.compile(
    r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
PHONE_REGEX = re.compile(r"^[0-9+\-\s().]{7,20}$")
ROLES = ("SUPER_ADMIN", "USER")


class DuplicateEmailError(Exception):
    """Raised when an email address is already registered."""


class DuplicateEventError(Exception):
    """Raised when a notification event key was already recorded."""


class AdminNotFoundError(Exception):
    """Raised when a Super Admin account does not exist."""


class UserNotFoundError(Exception):
    """Raised when a resident user account does not exist."""


class InvalidVillageError(Exception):
    """Raised when a village LGD code does not exist in Village Master."""


def database_path() -> Path:
    configured = os.environ.get("FLOODGUARD_DATABASE_PATH")
    if configured:
        return Path(configured).expanduser()
    return sensor_store.database_path()


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def normalize_email(email: str) -> str:
    cleaned = email.strip().lower()
    if (
        not cleaned
        or len(cleaned) > 254
        or any(ord(ch) < 32 for ch in cleaned)
        or not EMAIL_REGEX.match(cleaned)
    ):
        raise ValueError("Invalid email address.")
    local, _, domain = cleaned.partition("@")
    if not local or len(local) > 64 or ".." in cleaned or "." not in domain:
        raise ValueError("Invalid email address.")
    return cleaned


def normalize_phone(phone: str | None) -> str | None:
    if phone is None:
        return None
    cleaned = phone.strip()
    if not cleaned:
        return None
    if not PHONE_REGEX.match(cleaned):
        raise ValueError("Invalid phone number format.")
    return cleaned


def hash_password(password: str) -> str:
    if len(password) < 10:
        raise ValueError("Password must be at least 10 characters long.")
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PASSWORD_ITERATIONS,
    )
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algorithm, iter_text, salt_hex, digest_hex = stored_hash.split("$", 3)
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    try:
        iterations = int(iter_text)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except ValueError:
        return False
    computed = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
    )
    return hmac.compare_digest(computed, expected)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_ttl_minutes() -> int:
    raw = os.environ.get("ADMIN_SESSION_TTL_MINUTES", str(DEFAULT_SESSION_TTL_MINUTES))
    try:
        minutes = int(raw)
    except ValueError:
        return DEFAULT_SESSION_TTL_MINUTES
    return max(5, min(minutes, 7 * 24 * 60))


@lru_cache(maxsize=1)
def village_master_map() -> dict[str, dict[str, str]]:
    with VILLAGE_MASTER.open("r", encoding="utf-8-sig", newline="") as handle:
        return {
            row["village_lgd_code"].strip(): row
            for row in csv.DictReader(handle)
            if row.get("village_lgd_code", "").strip()
        }


def resolve_village(village_lgd_code: str) -> dict[str, str]:
    code = village_lgd_code.strip()
    village = village_master_map().get(code)
    if village is None:
        raise InvalidVillageError(f"Village LGD code {code!r} was not found in Village Master.")
    return village


def _apply_migrations(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
        """
    )
    applied = {
        row["version"]
        for row in connection.execute("SELECT version FROM schema_migrations")
    }
    if "001_admin_users_and_email_alerts" not in applied:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS super_admins (
                admin_id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                full_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'SUPER_ADMIN'
                    CHECK (role = 'SUPER_ADMIN'),
                is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                created_at TEXT NOT NULL,
                last_login_at TEXT
            );

            CREATE TABLE IF NOT EXISTS admin_sessions (
                session_id TEXT PRIMARY KEY,
                admin_id TEXT NOT NULL REFERENCES super_admins(admin_id) ON DELETE CASCADE,
                token_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                revoked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS admin_sessions_token_idx
                ON admin_sessions(token_hash);

            CREATE TABLE IF NOT EXISTS resident_users (
                user_id TEXT PRIMARY KEY,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                phone_number TEXT,
                village_lgd_code TEXT NOT NULL,
                village_name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'USER' CHECK (role = 'USER'),
                email_notifications_enabled INTEGER NOT NULL DEFAULT 1
                    CHECK (email_notifications_enabled IN (0, 1)),
                email_verified INTEGER NOT NULL DEFAULT 0
                    CHECK (email_verified IN (0, 1)),
                account_status TEXT NOT NULL DEFAULT 'active'
                    CHECK (account_status IN ('active', 'inactive')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS resident_users_village_idx
                ON resident_users(village_lgd_code, account_status);

            CREATE TABLE IF NOT EXISTS notification_events (
                event_id TEXT PRIMARY KEY,
                event_key TEXT NOT NULL UNIQUE,
                village_lgd_code TEXT NOT NULL,
                village_name TEXT NOT NULL,
                previous_stage TEXT,
                warning_stage TEXT NOT NULL
                    CHECK (warning_stage IN ('green', 'yellow', 'orange', 'red')),
                warning_history_id INTEGER,
                rainfall_mode TEXT NOT NULL,
                is_test INTEGER NOT NULL DEFAULT 0 CHECK (is_test IN (0, 1)),
                trigger_reason TEXT NOT NULL,
                issued_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS notification_events_village_idx
                ON notification_events(village_lgd_code, created_at DESC);

            CREATE TABLE IF NOT EXISTS email_notifications (
                notification_id TEXT PRIMARY KEY,
                event_id TEXT NOT NULL REFERENCES notification_events(event_id) ON DELETE CASCADE,
                user_id TEXT REFERENCES resident_users(user_id) ON DELETE SET NULL,
                recipient_email TEXT NOT NULL,
                recipient_name TEXT,
                village_lgd_code TEXT NOT NULL,
                village_name TEXT NOT NULL,
                warning_stage TEXT NOT NULL,
                subject TEXT NOT NULL,
                status TEXT NOT NULL
                    CHECK (status IN ('pending', 'sent', 'failed', 'skipped')),
                is_test INTEGER NOT NULL DEFAULT 0 CHECK (is_test IN (0, 1)),
                attempt_count INTEGER NOT NULL DEFAULT 0,
                provider TEXT NOT NULL,
                provider_response TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL,
                sent_at TEXT,
                updated_at TEXT NOT NULL,
                UNIQUE(event_id, recipient_email)
            );
            CREATE INDEX IF NOT EXISTS email_notifications_created_idx
                ON email_notifications(created_at DESC);
            """
        )
        connection.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            ("001_admin_users_and_email_alerts", iso_utc(utc_now())),
        )
        connection.commit()


@contextmanager
def _connection() -> Iterator[sqlite3.Connection]:
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        _apply_migrations(connection)
        yield connection
    finally:
        connection.close()


def ensure_schema() -> None:
    with _connection():
        pass


def _admin_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "admin_id": row["admin_id"],
        "email": row["email"],
        "full_name": row["full_name"],
        "role": row["role"],
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
        "last_login_at": row["last_login_at"],
    }


def _user_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "user_id": row["user_id"],
        "full_name": row["full_name"],
        "email": row["email"],
        "phone_number": row["phone_number"],
        "village_lgd_code": row["village_lgd_code"],
        "village_name": row["village_name"],
        "role": row["role"],
        "email_notifications_enabled": bool(row["email_notifications_enabled"]),
        "email_verified": bool(row["email_verified"]),
        "account_status": row["account_status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _event_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "event_id": row["event_id"],
        "event_key": row["event_key"],
        "village_lgd_code": row["village_lgd_code"],
        "village_name": row["village_name"],
        "previous_stage": row["previous_stage"],
        "warning_stage": row["warning_stage"],
        "warning_history_id": row["warning_history_id"],
        "rainfall_mode": row["rainfall_mode"],
        "is_test": bool(row["is_test"]),
        "trigger_reason": row["trigger_reason"],
        "issued_at": row["issued_at"],
        "created_at": row["created_at"],
    }


def _notification_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "notification_id": row["notification_id"],
        "event_id": row["event_id"],
        "user_id": row["user_id"],
        "recipient_email": row["recipient_email"],
        "recipient_name": row["recipient_name"],
        "village_lgd_code": row["village_lgd_code"],
        "village_name": row["village_name"],
        "warning_stage": row["warning_stage"],
        "subject": row["subject"],
        "status": row["status"],
        "is_test": bool(row["is_test"]),
        "attempt_count": row["attempt_count"],
        "provider": row["provider"],
        "provider_response": row["provider_response"],
        "error_message": row["error_message"],
        "created_at": row["created_at"],
        "sent_at": row["sent_at"],
        "updated_at": row["updated_at"],
    }


# ---------------------------------------------------------------------------
# Super Admin accounts & sessions
# ---------------------------------------------------------------------------


def count_super_admins() -> int:
    with _connection() as connection:
        return int(connection.execute("SELECT COUNT(*) FROM super_admins").fetchone()[0])


def create_super_admin(
    *,
    email: str,
    full_name: str,
    password: str,
) -> dict[str, Any]:
    cleaned_email = normalize_email(email)
    cleaned_name = full_name.strip()
    if not cleaned_name:
        raise ValueError("Full name is required.")
    pw_hash = hash_password(password)
    admin_id = f"ADM-{uuid.uuid4().hex[:12]}"
    now = iso_utc(utc_now())
    try:
        with _connection() as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO super_admins (
                        admin_id, email, full_name, password_hash, role, is_active, created_at
                    ) VALUES (?, ?, ?, ?, 'SUPER_ADMIN', 1, ?)
                    """,
                    (admin_id, cleaned_email, cleaned_name, pw_hash, now),
                )
                row = connection.execute(
                    "SELECT * FROM super_admins WHERE admin_id = ?", (admin_id,)
                ).fetchone()
    except sqlite3.IntegrityError as error:
        raise DuplicateEmailError("A Super Admin with that email already exists.") from error
    assert row is not None
    return _admin_dict(row)


def update_super_admin_password(*, email: str, password: str) -> dict[str, Any]:
    cleaned_email = normalize_email(email)
    pw_hash = hash_password(password)
    with _connection() as connection:
        with connection:
            cursor = connection.execute(
                "UPDATE super_admins SET password_hash = ? WHERE email = ?",
                (pw_hash, cleaned_email),
            )
            if cursor.rowcount == 0:
                raise AdminNotFoundError(cleaned_email)
            row = connection.execute(
                "SELECT * FROM super_admins WHERE email = ?", (cleaned_email,)
            ).fetchone()
    assert row is not None
    return _admin_dict(row)


def authenticate_super_admin(*, email: str, password: str) -> dict[str, Any] | None:
    try:
        cleaned_email = normalize_email(email)
    except ValueError:
        return None
    with _connection() as connection:
        row = connection.execute(
            "SELECT * FROM super_admins WHERE email = ?", (cleaned_email,)
        ).fetchone()
        if row is None or not bool(row["is_active"]) or row["role"] != "SUPER_ADMIN":
            return None
        if not verify_password(password, str(row["password_hash"])):
            return None
        now = iso_utc(utc_now())
        with connection:
            connection.execute(
                "UPDATE super_admins SET last_login_at = ? WHERE admin_id = ?",
                (now, row["admin_id"]),
            )
        updated = connection.execute(
            "SELECT * FROM super_admins WHERE admin_id = ?", (row["admin_id"],)
        ).fetchone()
        assert updated is not None
        return _admin_dict(updated)


def create_session(
    admin_id: str,
    *,
    ttl_minutes: int | None = None,
    now: datetime | None = None,
) -> dict[str, str]:
    token = secrets.token_urlsafe(32)
    token_hash = _hash_token(token)
    session_id = f"SES-{uuid.uuid4().hex[:12]}"
    created = now or utc_now()
    ttl = ttl_minutes if ttl_minutes is not None else session_ttl_minutes()
    expires = created + timedelta(minutes=ttl)
    with _connection() as connection:
        with connection:
            connection.execute(
                """
                INSERT INTO admin_sessions (
                    session_id, admin_id, token_hash, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, admin_id, token_hash, iso_utc(created), iso_utc(expires)),
            )
    return {
        "session_id": session_id,
        "token": token,
        "created_at": iso_utc(created),
        "expires_at": iso_utc(expires),
    }


def get_session_admin(
    token: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    if not token:
        return None
    token_hash = _hash_token(token)
    current_time = now or utc_now()
    with _connection() as connection:
        row = connection.execute(
            """
            SELECT s.session_id, s.expires_at, s.revoked_at,
                   a.admin_id, a.email, a.full_name, a.role, a.is_active,
                   a.created_at, a.last_login_at
            FROM admin_sessions AS s
            JOIN super_admins AS a ON a.admin_id = s.admin_id
            WHERE s.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if row is None or row["revoked_at"] is not None:
            return None
        if parse_timestamp(str(row["expires_at"])) <= current_time:
            return None
        if not bool(row["is_active"]) or row["role"] != "SUPER_ADMIN":
            return None
        admin = _admin_dict(row)
        admin["session_id"] = row["session_id"]
        admin["expires_at"] = row["expires_at"]
        return admin


def revoke_session(token: str) -> bool:
    if not token:
        return False
    token_hash = _hash_token(token)
    with _connection() as connection:
        with connection:
            cursor = connection.execute(
                """
                UPDATE admin_sessions
                SET revoked_at = ?
                WHERE token_hash = ? AND revoked_at IS NULL
                """,
                (iso_utc(utc_now()), token_hash),
            )
            return cursor.rowcount > 0


# ---------------------------------------------------------------------------
# Resident user management (USER role only)
# ---------------------------------------------------------------------------


def create_resident_user(
    *,
    full_name: str,
    email: str,
    village_lgd_code: str,
    phone_number: str | None = None,
    email_notifications_enabled: bool = True,
    email_verified: bool = False,
    account_status: str = "active",
) -> dict[str, Any]:
    cleaned_name = full_name.strip()
    if not cleaned_name:
        raise ValueError("Full name is required.")
    cleaned_email = normalize_email(email)
    cleaned_phone = normalize_phone(phone_number)
    if account_status not in {"active", "inactive"}:
        raise ValueError("Account status must be 'active' or 'inactive'.")
    village = resolve_village(village_lgd_code)
    now = iso_utc(utc_now())
    user_id = f"USR-{uuid.uuid4().hex[:12]}"
    try:
        with _connection() as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO resident_users (
                        user_id, full_name, email, phone_number,
                        village_lgd_code, village_name, role,
                        email_notifications_enabled, email_verified,
                        account_status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'USER', ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        cleaned_name,
                        cleaned_email,
                        cleaned_phone,
                        village["village_lgd_code"],
                        village["village_name_en"],
                        int(bool(email_notifications_enabled)),
                        int(bool(email_verified)),
                        account_status,
                        now,
                        now,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM resident_users WHERE user_id = ?", (user_id,)
                ).fetchone()
    except sqlite3.IntegrityError as error:
        raise DuplicateEmailError("A resident with that email already exists.") from error
    assert row is not None
    return _user_dict(row)


def get_resident_user(user_id: str) -> dict[str, Any] | None:
    with _connection() as connection:
        row = connection.execute(
            "SELECT * FROM resident_users WHERE user_id = ?", (user_id,)
        ).fetchone()
        return _user_dict(row) if row else None


def list_resident_users(
    *,
    search: str | None = None,
    village_lgd_code: str | None = None,
    account_status: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if village_lgd_code:
        clauses.append("village_lgd_code = ?")
        params.append(village_lgd_code.strip())
    if account_status in {"active", "inactive"}:
        clauses.append("account_status = ?")
        params.append(account_status)
    if search and search.strip():
        needle = f"%{search.strip().lower()}%"
        clauses.append(
            "(LOWER(full_name) LIKE ? OR LOWER(email) LIKE ? OR LOWER(village_name) LIKE ? OR village_lgd_code LIKE ?)"
        )
        params.extend([needle, needle, needle, needle])
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _connection() as connection:
        rows = connection.execute(
            f"SELECT * FROM resident_users {where_sql} ORDER BY created_at DESC, full_name ASC",
            tuple(params),
        ).fetchall()
        return [_user_dict(row) for row in rows]


def update_resident_user(
    user_id: str,
    *,
    full_name: str | None = None,
    email: str | None = None,
    phone_number: str | None = None,
    phone_number_set: bool = False,
    village_lgd_code: str | None = None,
    email_notifications_enabled: bool | None = None,
    email_verified: bool | None = None,
    account_status: str | None = None,
) -> dict[str, Any]:
    existing = get_resident_user(user_id)
    if existing is None:
        raise UserNotFoundError(user_id)
    next_name = full_name.strip() if full_name is not None else existing["full_name"]
    if not next_name:
        raise ValueError("Full name is required.")
    next_email = normalize_email(email) if email is not None else existing["email"]
    if phone_number_set:
        next_phone = normalize_phone(phone_number)
    else:
        next_phone = existing["phone_number"]
    if village_lgd_code is not None:
        village = resolve_village(village_lgd_code)
        next_code = village["village_lgd_code"]
        next_village = village["village_name_en"]
    else:
        next_code = existing["village_lgd_code"]
        next_village = existing["village_name"]
    next_enabled = (
        bool(email_notifications_enabled)
        if email_notifications_enabled is not None
        else existing["email_notifications_enabled"]
    )
    next_verified = (
        bool(email_verified)
        if email_verified is not None
        else existing["email_verified"]
    )
    next_status = account_status if account_status is not None else existing["account_status"]
    if next_status not in {"active", "inactive"}:
        raise ValueError("Account status must be 'active' or 'inactive'.")

    now = iso_utc(utc_now())
    try:
        with _connection() as connection:
            with connection:
                connection.execute(
                    """
                    UPDATE resident_users
                    SET full_name = ?, email = ?, phone_number = ?,
                        village_lgd_code = ?, village_name = ?,
                        email_notifications_enabled = ?, email_verified = ?,
                        account_status = ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (
                        next_name,
                        next_email,
                        next_phone,
                        next_code,
                        next_village,
                        int(next_enabled),
                        int(next_verified),
                        next_status,
                        now,
                        user_id,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM resident_users WHERE user_id = ?", (user_id,)
                ).fetchone()
    except sqlite3.IntegrityError as error:
        raise DuplicateEmailError("A resident with that email already exists.") from error
    assert row is not None
    return _user_dict(row)


def set_resident_status(user_id: str, account_status: str) -> dict[str, Any]:
    return update_resident_user(user_id, account_status=account_status)


def delete_resident_user(user_id: str) -> bool:
    with _connection() as connection:
        with connection:
            cursor = connection.execute(
                "DELETE FROM resident_users WHERE user_id = ?", (user_id,)
            )
            return cursor.rowcount > 0


def eligible_residents_for_village(village_lgd_code: str) -> list[dict[str, Any]]:
    with _connection() as connection:
        rows = connection.execute(
            """
            SELECT * FROM resident_users
            WHERE village_lgd_code = ?
              AND account_status = 'active'
              AND email_notifications_enabled = 1
              AND email_verified = 1
            ORDER BY full_name ASC
            """,
            (village_lgd_code.strip(),),
        ).fetchall()
        eligible: list[dict[str, Any]] = []
        for row in rows:
            try:
                normalize_email(str(row["email"]))
            except ValueError:
                continue
            eligible.append(_user_dict(row))
        return eligible


def resident_summary_counts() -> dict[str, int]:
    with _connection() as connection:
        row = connection.execute(
            """
            SELECT
                COUNT(*) AS total_users,
                SUM(CASE WHEN account_status = 'active' THEN 1 ELSE 0 END) AS active_users,
                SUM(CASE WHEN account_status = 'active'
                          AND email_notifications_enabled = 1
                          AND email_verified = 1 THEN 1 ELSE 0 END) AS email_eligible_users,
                COUNT(DISTINCT CASE WHEN account_status = 'active' THEN village_lgd_code END)
                    AS active_villages_with_users,
                COUNT(DISTINCT village_lgd_code) AS total_villages_with_users
            FROM resident_users
            """
        ).fetchone()
        assert row is not None
        return {
            "total_users": int(row["total_users"] or 0),
            "active_users": int(row["active_users"] or 0),
            "email_eligible_users": int(row["email_eligible_users"] or 0),
            "active_villages_with_users": int(row["active_villages_with_users"] or 0),
            "total_villages_with_users": int(row["total_villages_with_users"] or 0),
        }


# ---------------------------------------------------------------------------
# Notification events & email delivery logs
# ---------------------------------------------------------------------------


def get_latest_notification_event_for_village(
    village_lgd_code: str,
    *,
    include_test: bool = False,
) -> dict[str, Any] | None:
    test_clause = "" if include_test else "AND is_test = 0"
    with _connection() as connection:
        row = connection.execute(
            f"""
            SELECT * FROM notification_events
            WHERE village_lgd_code = ? {test_clause}
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
            """,
            (village_lgd_code.strip(),),
        ).fetchone()
        return _event_dict(row) if row else None


def get_notification_event_by_key(event_key: str) -> dict[str, Any] | None:
    with _connection() as connection:
        row = connection.execute(
            "SELECT * FROM notification_events WHERE event_key = ?", (event_key,)
        ).fetchone()
        return _event_dict(row) if row else None


def create_notification_event(
    *,
    event_key: str,
    village_lgd_code: str,
    village_name: str,
    previous_stage: str | None,
    warning_stage: str,
    warning_history_id: int | None,
    rainfall_mode: str,
    is_test: bool,
    trigger_reason: str,
    issued_at: str,
) -> dict[str, Any]:
    event_id = f"EVT-{uuid.uuid4().hex[:12]}"
    now = iso_utc(utc_now())
    try:
        with _connection() as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO notification_events (
                        event_id, event_key, village_lgd_code, village_name,
                        previous_stage, warning_stage, warning_history_id,
                        rainfall_mode, is_test, trigger_reason, issued_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event_id,
                        event_key,
                        village_lgd_code,
                        village_name,
                        previous_stage,
                        warning_stage,
                        warning_history_id,
                        rainfall_mode,
                        int(bool(is_test)),
                        trigger_reason,
                        issued_at,
                        now,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM notification_events WHERE event_id = ?", (event_id,)
                ).fetchone()
    except sqlite3.IntegrityError as error:
        raise DuplicateEventError(event_key) from error
    assert row is not None
    return _event_dict(row)


def create_email_notification(
    *,
    event_id: str,
    user_id: str | None,
    recipient_email: str,
    recipient_name: str | None,
    village_lgd_code: str,
    village_name: str,
    warning_stage: str,
    subject: str,
    is_test: bool,
    provider: str,
    status: str = "pending",
) -> dict[str, Any] | None:
    cleaned_email = normalize_email(recipient_email)
    notification_id = f"EML-{uuid.uuid4().hex[:12]}"
    now = iso_utc(utc_now())
    try:
        with _connection() as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO email_notifications (
                        notification_id, event_id, user_id, recipient_email,
                        recipient_name, village_lgd_code, village_name,
                        warning_stage, subject, status, is_test, attempt_count,
                        provider, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                    """,
                    (
                        notification_id,
                        event_id,
                        user_id,
                        cleaned_email,
                        recipient_name,
                        village_lgd_code,
                        village_name,
                        warning_stage,
                        subject,
                        status,
                        int(bool(is_test)),
                        provider,
                        now,
                        now,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM email_notifications WHERE notification_id = ?",
                    (notification_id,),
                ).fetchone()
    except sqlite3.IntegrityError:
        return None
    return _notification_dict(row) if row else None


def update_email_notification(
    notification_id: str,
    *,
    status: str,
    attempt_count: int,
    provider: str,
    provider_response: str | None = None,
    error_message: str | None = None,
    sent_at: str | None = None,
) -> dict[str, Any]:
    now = iso_utc(utc_now())
    with _connection() as connection:
        with connection:
            connection.execute(
                """
                UPDATE email_notifications
                SET status = ?, attempt_count = ?, provider = ?,
                    provider_response = ?, error_message = ?,
                    sent_at = COALESCE(?, sent_at), updated_at = ?
                WHERE notification_id = ?
                """,
                (
                    status,
                    attempt_count,
                    provider,
                    provider_response,
                    error_message,
                    sent_at,
                    now,
                    notification_id,
                ),
            )
            row = connection.execute(
                "SELECT * FROM email_notifications WHERE notification_id = ?",
                (notification_id,),
            ).fetchone()
    assert row is not None
    return _notification_dict(row)


def get_email_notification(notification_id: str) -> dict[str, Any] | None:
    with _connection() as connection:
        row = connection.execute(
            "SELECT * FROM email_notifications WHERE notification_id = ?",
            (notification_id,),
        ).fetchone()
        return _notification_dict(row) if row else None


def list_email_notifications(
    *,
    village_lgd_code: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if village_lgd_code:
        clauses.append("village_lgd_code = ?")
        params.append(village_lgd_code.strip())
    if status in {"pending", "sent", "failed", "skipped"}:
        clauses.append("status = ?")
        params.append(status)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(limit, 500)))
    with _connection() as connection:
        rows = connection.execute(
            f"""
            SELECT * FROM email_notifications
            {where_sql}
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [_notification_dict(row) for row in rows]


def list_notification_events(
    *,
    village_lgd_code: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if village_lgd_code:
        clauses.append("village_lgd_code = ?")
        params.append(village_lgd_code.strip())
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(limit, 500)))
    with _connection() as connection:
        rows = connection.execute(
            f"""
            SELECT * FROM notification_events
            {where_sql}
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [_event_dict(row) for row in rows]


def notification_summary_counts() -> dict[str, int]:
    with _connection() as connection:
        row = connection.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'sent' THEN 1 ELSE 0 END) AS sent,
                SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN is_test = 1 THEN 1 ELSE 0 END) AS test_emails,
                SUM(CASE WHEN is_test = 0 AND status = 'sent' THEN 1 ELSE 0 END) AS real_sent
            FROM email_notifications
            """
        ).fetchone()
        assert row is not None
        return {
            "total": int(row["total"] or 0),
            "sent": int(row["sent"] or 0),
            "failed": int(row["failed"] or 0),
            "test_emails": int(row["test_emails"] or 0),
            "real_sent": int(row["real_sent"] or 0),
        }
