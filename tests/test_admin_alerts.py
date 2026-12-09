"""Tests for Super Admin auth, resident user management, and safe warning email alerts."""

from __future__ import annotations

import smtplib
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import admin_store, notification_service
from backend.app.main import app


ADMIN_EMAIL = "superadmin@floodguard.local"
ADMIN_PASSWORD = "StrongAdminPassword!2026"
VILLAGE_KODANAD = "635099"
VILLAGE_SHOLUR = "932021"


@pytest.fixture
def admin_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    db_path = tmp_path / "floodguard-admin-test.sqlite3"
    monkeypatch.setenv("SENSOR_DATABASE_PATH", str(db_path))
    monkeypatch.setenv("FLOODGUARD_DATABASE_PATH", str(db_path))
    monkeypatch.setenv("FLOODGUARD_REAL_WARNING_EMAILS_ENABLED", "false")
    monkeypatch.setenv("FLOODGUARD_VERIFIED_CURRENT_WARNING_SOURCE_CONFIGURED", "false")
    monkeypatch.setenv("EMAIL_PROVIDER", "disabled")
    admin_store.village_master_map.cache_clear()
    admin_store.create_super_admin(
        email=ADMIN_EMAIL,
        full_name="FloodGuard Super Admin",
        password=ADMIN_PASSWORD,
    )
    with TestClient(app) as client:
        yield client
    admin_store.village_master_map.cache_clear()


def _login(client: TestClient) -> str:
    response = client.post(
        "/api/admin/auth/login",
        json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["admin"]["role"] == "SUPER_ADMIN"
    assert "password_hash" not in payload["admin"]
    return str(payload["access_token"])


def test_super_admin_login_logout_expiration_and_unauthorized_rejection(
    admin_client: TestClient,
) -> None:
    # Protected endpoints reject unauthenticated requests
    assert admin_client.get("/api/admin/users").status_code == 401
    assert admin_client.get("/api/admin/overview").status_code == 401
    assert admin_client.post("/api/admin/users", json={}).status_code == 401
    assert admin_client.get("/api/admin/notifications").status_code == 401
    assert admin_client.post("/api/admin/auth/register", json={}).status_code == 404

    # Invalid password rejected
    bad = admin_client.post(
        "/api/admin/auth/login",
        json={"email": ADMIN_EMAIL, "password": "wrong-password"},
    )
    assert bad.status_code == 401

    # Valid login sets cookie and returns bearer token
    token = _login(admin_client)
    me = admin_client.get("/api/admin/auth/me")
    assert me.status_code == 200
    assert me.json()["admin"]["email"] == ADMIN_EMAIL

    # Admin dashboard HTML and assets load with proper hidden attribute enforcement
    page = admin_client.get("/admin")
    assert page.status_code == 200
    assert "FloodGuard | Super Admin Console" in page.text
    assert 'id="login-view" hidden' in page.text
    assert 'id="dashboard-view" hidden' in page.text
    assert "admin.css?v=20261209-admin-ui-3" in page.text
    assert "admin.js?v=20261209-admin-ui-3" in page.text
    assert "admin-brand-mark" not in page.text
    assert "admin-identity" not in page.text
    assert "safety-banner" not in page.text
    assert "Warning Data Safety Gate" not in page.text

    css_resp = admin_client.get("/assets/css/admin.css")
    assert css_resp.status_code == 200
    assert "[hidden]" in css_resp.text
    assert "display: none !important;" in css_resp.text

    js_resp = admin_client.get("/assets/js/admin.js")
    assert js_resp.status_code == 200
    assert "setAuthState" in js_resp.text

    # Logout revokes session
    logout = admin_client.post("/api/admin/auth/logout")
    assert logout.status_code == 200
    assert logout.json()["revoked"] is True
    assert admin_client.get("/api/admin/auth/me").status_code == 401
    assert admin_client.get(
        "/api/admin/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    ).status_code == 401

    # Expired session token is rejected
    admin = admin_store.authenticate_super_admin(
        email=ADMIN_EMAIL,
        password=ADMIN_PASSWORD,
    )
    assert admin is not None
    expired = admin_store.create_session(
        admin["admin_id"],
        ttl_minutes=1,
        now=datetime.now(UTC) - timedelta(minutes=10),
    )
    assert admin_store.get_session_admin(expired["token"]) is None
    assert (
        admin_client.get(
            "/api/admin/users",
            headers={"Authorization": f"Bearer {expired['token']}"},
        ).status_code
        == 401
    )


def test_user_crud_duplicate_email_village_filter_and_deactivation(
    admin_client: TestClient,
) -> None:
    token = _login(admin_client)
    headers = {"Authorization": f"Bearer {token}"}

    # Create resident in Kodanad
    created = admin_client.post(
        "/api/admin/users",
        headers=headers,
        json={
            "full_name": "Asha Devi",
            "email": "Asha.Devi@Example.com",
            "phone_number": "+91 98765 43210",
            "village_lgd_code": VILLAGE_KODANAD,
            "email_notifications_enabled": True,
            "email_verified": True,
        },
    )
    assert created.status_code == 201, created.text
    asha = created.json()
    assert asha["role"] == "USER"
    assert asha["email"] == "asha.devi@example.com"
    assert asha["village_name"] == "Kodanad"
    assert asha["account_status"] == "active"

    # Duplicate email (case-insensitive) is rejected
    duplicate = admin_client.post(
        "/api/admin/users",
        headers=headers,
        json={
            "full_name": "Another Person",
            "email": "asha.devi@example.com",
            "village_lgd_code": VILLAGE_SHOLUR,
        },
    )
    assert duplicate.status_code == 409

    # Invalid email and invalid village rejected
    assert (
        admin_client.post(
            "/api/admin/users",
            headers=headers,
            json={
                "full_name": "Bad Email",
                "email": "not-an-email",
                "village_lgd_code": VILLAGE_KODANAD,
            },
        ).status_code
        == 422
    )
    assert (
        admin_client.post(
            "/api/admin/users",
            headers=headers,
            json={
                "full_name": "Unknown Village",
                "email": "valid@example.org",
                "village_lgd_code": "000000",
            },
        ).status_code
        == 404
    )

    # Create second resident in Sholur
    second = admin_client.post(
        "/api/admin/users",
        headers=headers,
        json={
            "full_name": "Ravi Kumar",
            "email": "ravi@example.org",
            "village_lgd_code": VILLAGE_SHOLUR,
            "email_notifications_enabled": True,
            "email_verified": True,
        },
    )
    assert second.status_code == 201

    # Village filter & search
    kodanad_only = admin_client.get(
        f"/api/admin/users?village_lgd_code={VILLAGE_KODANAD}",
        headers=headers,
    ).json()
    assert kodanad_only["record_count"] == 1
    assert kodanad_only["records"][0]["user_id"] == asha["user_id"]

    search_sholur = admin_client.get(
        "/api/admin/users?search=sholur",
        headers=headers,
    ).json()
    assert search_sholur["record_count"] == 1
    assert search_sholur["records"][0]["email"] == "ravi@example.org"

    # Edit resident
    updated = admin_client.patch(
        f"/api/admin/users/{asha['user_id']}",
        headers=headers,
        json={"full_name": "Asha Krishnan", "phone_number": ""},
    )
    assert updated.status_code == 200
    assert updated.json()["full_name"] == "Asha Krishnan"
    assert updated.json()["phone_number"] is None

    # Deactivate & reactivate resident
    deactivated = admin_client.post(
        f"/api/admin/users/{asha['user_id']}/deactivate",
        headers=headers,
    )
    assert deactivated.status_code == 200
    assert deactivated.json()["account_status"] == "inactive"

    overview = admin_client.get("/api/admin/overview", headers=headers).json()
    assert overview["users"]["total_users"] == 2
    assert overview["users"]["active_users"] == 1
    assert overview["users"]["email_eligible_users"] == 1
    assert overview["users"]["active_villages_with_users"] == 1
    assert overview["users"]["total_villages_with_users"] == 2
    assert overview["warning_summary"]["coverage"]["total_village_master_count"] == 102
    assert overview["email_safety"]["provider"] == "disabled"
    assert overview["email_safety"]["real_warning_emails_enabled"] is False
    assert overview["email_safety"]["verified_current_warning_source_configured"] is False

    deleted = admin_client.delete(
        f"/api/admin/users/{asha['user_id']}",
        headers=headers,
    )
    assert deleted.status_code == 200
    assert (
        admin_client.get("/api/admin/users", headers=headers).json()["record_count"]
        == 1
    )


def _sample_warning(
    *,
    village_code: str = VILLAGE_KODANAD,
    village_name: str = "Kodanad",
    stage: str = "red",
    mode: str = "current_conditions",
    simulated: bool = False,
    is_test: bool = False,
) -> dict[str, object]:
    return {
        "status": "available",
        "village_lgd_code": village_code,
        "village_name": village_name,
        "stage": stage,
        "reason": "Observed current conditions threshold exceeded.",
        "baseline_score": 82.5,
        "rainfall_mode": mode,
        "scenario_is_simulated": simulated,
        "is_test": is_test,
        "generated_at": "2026-12-09T10:00:00+00:00",
    }


def test_stage_increase_detection_recipient_selection_and_duplicate_prevention(
    admin_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FLOODGUARD_REAL_WARNING_EMAILS_ENABLED", "true")
    monkeypatch.setenv("FLOODGUARD_VERIFIED_CURRENT_WARNING_SOURCE_CONFIGURED", "true")
    monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.org")
    monkeypatch.setenv("EMAIL_FROM", "alerts@floodguard.local")

    # Eligible resident in Kodanad
    eligible = admin_store.create_resident_user(
        full_name="Eligible Resident",
        email="eligible@example.org",
        village_lgd_code=VILLAGE_KODANAD,
        email_notifications_enabled=True,
        email_verified=True,
        account_status="active",
    )
    # Ineligible: unverified email
    admin_store.create_resident_user(
        full_name="Unverified Resident",
        email="unverified@example.org",
        village_lgd_code=VILLAGE_KODANAD,
        email_notifications_enabled=True,
        email_verified=False,
        account_status="active",
    )
    # Ineligible: opted out
    admin_store.create_resident_user(
        full_name="Opted Out Resident",
        email="optedout@example.org",
        village_lgd_code=VILLAGE_KODANAD,
        email_notifications_enabled=False,
        email_verified=True,
        account_status="active",
    )
    # Ineligible: inactive
    admin_store.create_resident_user(
        full_name="Inactive Resident",
        email="inactive@example.org",
        village_lgd_code=VILLAGE_KODANAD,
        email_notifications_enabled=True,
        email_verified=True,
        account_status="inactive",
    )
    # Ineligible: different village
    admin_store.create_resident_user(
        full_name="Sholur Resident",
        email="sholur@example.org",
        village_lgd_code=VILLAGE_SHOLUR,
        email_notifications_enabled=True,
        email_verified=True,
        account_status="active",
    )

    sent_messages: list[tuple[str, str, str]] = []

    def fake_sender(config, recipient, subject, text_body, html_body):
        sent_messages.append((recipient, subject, text_body))
        return "250 OK"

    # Initial green warning does not trigger emails
    green_result = notification_service.dispatch_real_warning_notifications(
        _sample_warning(stage="green"),
        sender=fake_sender,
    )
    assert green_result["status"] == "no_stage_increase"
    assert sent_messages == []

    # Escalation to orange sends to ONLY the eligible Kodanad resident
    orange_result = notification_service.dispatch_real_warning_notifications(
        _sample_warning(stage="orange"),
        warning_history_id=10,
        sender=fake_sender,
    )
    assert orange_result["status"] == "processed"
    assert orange_result["recipient_count"] == 1
    assert orange_result["sent_count"] == 1
    assert len(sent_messages) == 1
    assert sent_messages[0][0] == eligible["email"]
    assert "Kodanad" in sent_messages[0][1]
    assert "Official instructions from government and local disaster-management authorities" in sent_messages[0][2]

    # Repeated evaluation at same stage does NOT send duplicates
    repeat_orange = notification_service.dispatch_real_warning_notifications(
        _sample_warning(stage="orange"),
        warning_history_id=11,
        sender=fake_sender,
    )
    assert repeat_orange["status"] == "no_stage_increase"
    assert len(sent_messages) == 1

    # Explicit duplicate event_key is also blocked even if previous_stage passed
    dup_event = notification_service.dispatch_real_warning_notifications(
        _sample_warning(stage="red"),
        previous_stage="orange",
        warning_history_id=10,
        event_key="real:635099:orange->red:wh:10",
        sender=fake_sender,
    )
    assert dup_event["status"] == "processed"
    assert len(sent_messages) == 2
    assert "FloodGuard Warning — High Risk Alert for Kodanad" == sent_messages[1][1]

    dup_again = notification_service.dispatch_real_warning_notifications(
        _sample_warning(stage="red"),
        previous_stage="orange",
        warning_history_id=10,
        event_key="real:635099:orange->red:wh:10",
        sender=fake_sender,
    )
    assert dup_again["status"] == "duplicate_prevented"
    assert len(sent_messages) == 2


def test_simulated_warnings_and_disabled_gate_never_send_real_emails(
    admin_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_store.create_resident_user(
        full_name="Kodanad User",
        email="kodanad@example.org",
        village_lgd_code=VILLAGE_KODANAD,
        email_notifications_enabled=True,
        email_verified=True,
    )

    # Default safety gate keeps automatic real emails disabled
    disabled = notification_service.dispatch_real_warning_notifications(
        _sample_warning(stage="red"),
    )
    assert disabled["status"] == "disabled_pending_verified_source"
    assert disabled["sent_count"] == 0

    # Even when real emails are enabled, simulated scenario warnings MUST be rejected
    monkeypatch.setenv("FLOODGUARD_REAL_WARNING_EMAILS_ENABLED", "true")
    monkeypatch.setenv("FLOODGUARD_VERIFIED_CURRENT_WARNING_SOURCE_CONFIGURED", "true")
    with pytest.raises(notification_service.NotificationSafetyBlockedError):
        notification_service.dispatch_real_warning_notifications(
            _sample_warning(stage="red", mode="scenario", simulated=True),
        )
    with pytest.raises(notification_service.NotificationSafetyBlockedError):
        notification_service.dispatch_real_warning_notifications(
            _sample_warning(stage="red", is_test=True),
        )

    token = _login(admin_client)
    api_blocked = admin_client.post(
        "/api/admin/notifications/evaluate",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "village_lgd_code": VILLAGE_KODANAD,
            "mode": "scenario",
            "scenario": "extreme",
        },
    )
    assert api_blocked.status_code == 400
    assert "Simulated rainfall scenarios" in api_blocked.json()["detail"]


def test_email_success_failure_retry_and_test_email_mode(
    admin_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.org")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "alerts@example.org")
    monkeypatch.setenv("SMTP_PASSWORD", "super-secret-smtp-pw")
    monkeypatch.setenv("EMAIL_FROM", "alerts@example.org")
    monkeypatch.setenv("EMAIL_MAX_RETRIES", "1")
    monkeypatch.setenv("EMAIL_RETRY_BACKOFF_SECONDS", "0")

    sent_payloads: list[dict[str, str]] = []
    should_fail = {"flag": True}

    class FakeSMTP:
        def __init__(self, host, port, timeout=15):
            self.host = host
            self.port = port

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def ehlo(self):
            return (250, b"OK")

        def starttls(self):
            return (220, b"TLS")

        def login(self, user, password):
            return (235, b"OK")

        def send_message(self, msg):
            if should_fail["flag"]:
                raise smtplib.SMTPServerDisconnected(
                    "Transient failure with super-secret-smtp-pw"
                )
            sent_payloads.append(
                {
                    "to": str(msg["To"]),
                    "subject": str(msg["Subject"]),
                    "body": msg.get_body(preferencelist=("plain",)).get_content(),
                }
            )
            return {}

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)

    token = _login(admin_client)
    headers = {"Authorization": f"Bearer {token}"}

    # Failed delivery records status='failed' with sanitized error (no SMTP password)
    failed_resp = admin_client.post(
        "/api/admin/notifications/test-email",
        headers=headers,
        json={
            "recipient_email": "dev-check@example.org",
            "recipient_name": "Dev Tester",
            "village_lgd_code": VILLAGE_KODANAD,
            "stage": "red",
        },
    )
    assert failed_resp.status_code == 200, failed_resp.text
    notif = failed_resp.json()["notification"]
    assert notif["status"] == "failed"
    assert notif["is_test"] is True
    assert notif["attempt_count"] == 2
    assert "super-secret-smtp-pw" not in (notif["error_message"] or "")
    assert "[REDACTED]" in (notif["error_message"] or "")

    # Retry succeeds and marks sent
    should_fail["flag"] = False
    retried = admin_client.post(
        f"/api/admin/notifications/{notif['notification_id']}/retry",
        headers=headers,
    )
    assert retried.status_code == 200, retried.text
    retried_notif = retried.json()
    assert retried_notif["status"] == "sent"
    assert retried_notif["is_test"] is True
    assert retried_notif["sent_at"] is not None
    assert "Accepted by SMTP relay" in (retried_notif["provider_response"] or "")
    assert "verify provider logs for final delivery" in (retried_notif["provider_response"] or "")
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["subject"].startswith("[TEST EMAIL] FloodGuard Warning")
    assert "Kodanad" in sent_payloads[0]["body"]

    # Display-name EMAIL_FROM passes validation; malformed EMAIL_FROM fails cleanly
    monkeypatch.setenv("EMAIL_FROM", "college <portfoliog16@gmail.com>")
    display_resp = admin_client.post(
        "/api/admin/notifications/test-email",
        headers=headers,
        json={
            "recipient_email": "dev-check@example.org",
            "village_lgd_code": VILLAGE_KODANAD,
            "stage": "orange",
        },
    )
    assert display_resp.status_code == 200
    assert display_resp.json()["notification"]["status"] == "sent"

    monkeypatch.setenv("EMAIL_FROM", "not-an-email-address")
    bad_from_resp = admin_client.post(
        "/api/admin/notifications/test-email",
        headers=headers,
        json={
            "recipient_email": "dev-check@example.org",
            "village_lgd_code": VILLAGE_KODANAD,
            "stage": "orange",
        },
    )
    assert bad_from_resp.status_code == 200
    bad_notif = bad_from_resp.json()["notification"]
    assert bad_notif["status"] == "failed"
    assert "EMAIL_FROM must contain a valid sender email address" in (
        bad_notif["error_message"] or ""
    )


def test_migration_preserves_existing_sensor_and_warning_history_data(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "existing.sqlite3"
    with sqlite3.connect(db_path) as connection:
        connection.executescript(
            """
            CREATE TABLE sensors (
                sensor_id TEXT PRIMARY KEY,
                sensor_name TEXT NOT NULL,
                village_lgd_code TEXT,
                latitude REAL,
                longitude REAL,
                sensor_type TEXT NOT NULL,
                installed_at TEXT,
                registered_at TEXT NOT NULL,
                is_test INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO sensors VALUES (
                'FG-BENCH-001', 'Bench', NULL, NULL, NULL,
                'soil_moisture', NULL, '2026-10-05T00:00:00+00:00', 1
            );
            """
        )
    monkeypatch.setenv("SENSOR_DATABASE_PATH", str(db_path))
    monkeypatch.setenv("FLOODGUARD_DATABASE_PATH", str(db_path))
    admin_store.ensure_schema()

    with sqlite3.connect(db_path) as connection:
        sensors = connection.execute("SELECT sensor_id FROM sensors").fetchall()
        migrations = connection.execute(
            "SELECT version FROM schema_migrations"
        ).fetchall()
    assert sensors == [("FG-BENCH-001",)]
    assert ("001_admin_users_and_email_alerts",) in migrations


def test_create_super_admin_cli_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import sys
    from tools import create_super_admin

    db_path = tmp_path / "cli-bootstrap.sqlite3"
    monkeypatch.setenv("SENSOR_DATABASE_PATH", str(db_path))
    monkeypatch.setenv("FLOODGUARD_DATABASE_PATH", str(db_path))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "create_super_admin",
            "--email",
            "cli-admin@floodguard.local",
            "--name",
            "CLI Super Admin",
            "--password",
            "CliBootstrap!2026",
        ],
    )
    assert create_super_admin.main() == 0
    assert admin_store.count_super_admins() == 1
    assert admin_store.authenticate_super_admin(
        email="cli-admin@floodguard.local",
        password="CliBootstrap!2026",
    ) is not None
    # Duplicate bootstrap without --reset-password returns non-zero
    assert create_super_admin.main() == 1


def test_demo_scenario_progression_and_backup_helper(
    admin_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from tools.backup_database import create_backup

    monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.org")
    monkeypatch.setenv("EMAIL_FROM", "alerts@floodguard.local")

    sent_demo: list[tuple[str, str, str]] = []

    class DemoSMTP:
        def __init__(self, host, port, timeout=15):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def ehlo(self):
            return (250, b"OK")

        def starttls(self):
            return (220, b"TLS")

        def send_message(self, msg):
            sent_demo.append(
                (
                    str(msg["To"]),
                    str(msg["Subject"]),
                    msg.get_body(preferencelist=("plain",)).get_content(),
                )
            )
            return {}

    monkeypatch.setattr(smtplib, "SMTP", DemoSMTP)

    admin_store.create_resident_user(
        full_name="Demo Kodanad Resident",
        email="demo-resident@example.org",
        village_lgd_code=VILLAGE_KODANAD,
        email_notifications_enabled=True,
        email_verified=True,
    )

    token = _login(admin_client)
    headers = {"Authorization": f"Bearer {token}"}

    # Low (green) is baseline -> no escalation
    low = admin_client.post(
        "/api/admin/notifications/demo-scenario",
        headers=headers,
        json={
            "village_lgd_code": VILLAGE_KODANAD,
            "demo_level": "low",
            "send_emails": True,
        },
    )
    assert low.status_code == 200
    assert low.json()["status"] == "no_stage_increase"
    assert sent_demo == []

    # Medium -> High -> Critical progression sends clearly labelled [DEMO SCENARIO] emails
    for level, expected_stage in (("medium", "yellow"), ("high", "orange"), ("critical", "red")):
        resp = admin_client.post(
            "/api/admin/notifications/demo-scenario",
            headers=headers,
            json={
                "village_lgd_code": VILLAGE_KODANAD,
                "demo_level": level,
                "send_emails": True,
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["is_demo"] is True
        assert data["is_test"] is True
        assert data["warning"]["stage"] == expected_stage
        assert data["sent_count"] == 1
        assert data["notifications"][0]["is_test"] is True

        # Repeating the same demo level without reset does not duplicate emails
        repeat = admin_client.post(
            "/api/admin/notifications/demo-scenario",
            headers=headers,
            json={
                "village_lgd_code": VILLAGE_KODANAD,
                "demo_level": level,
                "send_emails": True,
            },
        )
        assert repeat.status_code == 200
        assert repeat.json()["status"] == "no_stage_increase"

    assert len(sent_demo) == 3
    for _, subject, body in sent_demo:
        assert subject.startswith("[DEMO SCENARIO] FloodGuard Warning")
        assert "PROTOTYPE DEMONSTRATION SCENARIO" in body
        assert "NOT a real-world emergency alert" in body

    # Backup helper produces a valid SQLite copy preserving records
    db_file = admin_store.database_path()
    backup_file = create_backup(db_file, tmp_path / "backups")
    assert backup_file.is_file()
    with sqlite3.connect(backup_file) as conn:
        assert conn.execute("SELECT COUNT(*) FROM email_notifications WHERE is_test = 1").fetchone()[0] == 3


