"""Safe warning-stage increase detection, email rendering, and SMTP delivery."""

from __future__ import annotations

import logging
import os
import smtplib
import time
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import parseaddr
from html import escape
from typing import Any, Callable

from backend.app import admin_store
from backend.app.warning_config import WARNING_DISCLAIMER, WARNING_STAGES


logger = logging.getLogger("floodguard.notifications")

STAGE_RANK: dict[str, int] = {
    "green": 0,
    "yellow": 1,
    "orange": 2,
    "red": 3,
}

DEMO_LEVEL_TO_STAGE: dict[str, str] = {
    "low": "green",
    "medium": "yellow",
    "high": "orange",
    "critical": "red",
    "green": "green",
    "yellow": "yellow",
    "orange": "orange",
    "red": "red",
}

STAGE_TO_DEMO_LEVEL: dict[str, str] = {
    "green": "Low",
    "yellow": "Medium",
    "orange": "High",
    "red": "Critical",
}

STAGE_SUBJECT_LABELS: dict[str, str] = {
    "green": "Normal Status Update",
    "yellow": "Watch Risk Alert",
    "orange": "Prepare Risk Alert",
    "red": "High Risk Alert",
}


class NotificationSafetyBlockedError(Exception):
    """Raised when a warning is ineligible for real emergency email delivery."""


@dataclass(frozen=True)
class EmailConfig:
    provider: str
    smtp_host: str | None
    smtp_port: int
    smtp_username: str | None
    smtp_password: str | None
    smtp_use_tls: bool
    smtp_use_ssl: bool
    email_from: str | None
    public_dashboard_url: str
    max_retries: int
    retry_backoff_seconds: float


EmailSender = Callable[[EmailConfig, str, str, str, str], str]


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def real_warning_emails_enabled() -> bool:
    return _env_bool("FLOODGUARD_REAL_WARNING_EMAILS_ENABLED", default=False)


def verified_current_warning_source_configured() -> bool:
    return _env_bool(
        "FLOODGUARD_VERIFIED_CURRENT_WARNING_SOURCE_CONFIGURED",
        default=False,
    )


def load_email_config() -> EmailConfig:
    provider = os.environ.get("EMAIL_PROVIDER", "disabled").strip().lower() or "disabled"
    if provider not in {"disabled", "smtp"}:
        provider = "disabled"
    try:
        port = int(os.environ.get("SMTP_PORT", "587"))
    except ValueError:
        port = 587
    try:
        max_retries = max(0, min(int(os.environ.get("EMAIL_MAX_RETRIES", "2")), 5))
    except ValueError:
        max_retries = 2
    try:
        backoff = max(
            0.0, min(float(os.environ.get("EMAIL_RETRY_BACKOFF_SECONDS", "0.2")), 5.0)
        )
    except ValueError:
        backoff = 0.2
    return EmailConfig(
        provider=provider,
        smtp_host=(os.environ.get("SMTP_HOST") or "").strip() or None,
        smtp_port=port,
        smtp_username=(os.environ.get("SMTP_USERNAME") or "").strip() or None,
        smtp_password=os.environ.get("SMTP_PASSWORD") or None,
        smtp_use_tls=_env_bool("SMTP_USE_TLS", default=True),
        smtp_use_ssl=_env_bool("SMTP_USE_SSL", default=False),
        email_from=(os.environ.get("EMAIL_FROM") or "").strip() or None,
        public_dashboard_url=(
            os.environ.get("FLOODGUARD_PUBLIC_URL") or "http://127.0.0.1:8000"
        )
        .strip()
        .rstrip("/"),
        max_retries=max_retries,
        retry_backoff_seconds=backoff,
    )


def email_safety_status() -> dict[str, Any]:
    config = load_email_config()
    smtp_ready = bool(
        config.provider == "smtp" and config.smtp_host and config.email_from
    )
    real_enabled = real_warning_emails_enabled()
    verified_source = verified_current_warning_source_configured()
    return {
        "provider": config.provider,
        "provider_configured": smtp_ready,
        "smtp_host": config.smtp_host,
        "smtp_port": config.smtp_port,
        "email_from": config.email_from,
        "real_warning_emails_enabled": real_enabled,
        "verified_current_warning_source_configured": verified_source,
        "automatic_real_alerts_active": bool(
            real_enabled and verified_source and smtp_ready
        ),
        "simulated_scenarios_blocked": True,
        "safety_note": (
            "Simulated rainfall scenarios never trigger real emergency emails. "
            "Automatic real notifications remain disabled until a verified current "
            "warning source is configured."
        ),
    }


def is_material_stage_increase(previous_stage: str | None, current_stage: str) -> bool:
    if current_stage not in STAGE_RANK:
        return False
    prev_rank = STAGE_RANK.get(previous_stage, 0) if previous_stage else 0
    return STAGE_RANK[current_stage] > prev_rank


def _sanitize_error(error: Exception, config: EmailConfig) -> str:
    message = f"{type(error).__name__}: {error}"
    if config.smtp_password:
        message = message.replace(config.smtp_password, "[REDACTED]")
    return message[:500]


def send_via_smtp(
    config: EmailConfig,
    recipient_email: str,
    subject: str,
    text_body: str,
    html_body: str,
) -> str:
    if config.provider != "smtp":
        raise RuntimeError(
            "Email provider is disabled. Set EMAIL_PROVIDER=smtp and SMTP settings."
        )
    if not config.smtp_host or not config.email_from:
        raise RuntimeError(
            "SMTP configuration is incomplete (SMTP_HOST and EMAIL_FROM are required)."
        )
    _, from_addr = parseaddr(config.email_from)
    try:
        admin_store.normalize_email(from_addr)
    except ValueError as exc:
        raise RuntimeError(
            "EMAIL_FROM must contain a valid sender email address."
        ) from exc

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = config.email_from
    msg["To"] = recipient_email
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    if config.smtp_use_ssl:
        with smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=15) as server:
            if config.smtp_username and config.smtp_password:
                server.login(config.smtp_username, config.smtp_password)
            refused = server.send_message(msg)
    else:
        with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=15) as server:
            server.ehlo()
            if config.smtp_use_tls:
                server.starttls()
                server.ehlo()
            if config.smtp_username and config.smtp_password:
                server.login(config.smtp_username, config.smtp_password)
            refused = server.send_message(msg)

    if refused:
        raise smtplib.SMTPRecipientsRefused(refused)
    return (
        f"Accepted by SMTP relay {config.smtp_host}:{config.smtp_port} "
        "(queued; verify provider logs for final delivery)"
    )


def build_warning_email(
    warning: dict[str, Any],
    *,
    recipient_name: str | None,
    dashboard_url: str,
    is_test: bool,
    demo_scenario_label: str | None = None,
) -> tuple[str, str, str]:
    stage = str(warning.get("stage", "yellow")).lower()
    stage_meta = WARNING_STAGES.get(stage, WARNING_STAGES["yellow"])
    stage_label = str(stage_meta["label"])
    demo_level = STAGE_TO_DEMO_LEVEL.get(stage, stage_label)
    guidance = str(stage_meta["guidance"])
    village_name = str(warning.get("village_name") or warning.get("village_lgd_code"))
    village_code = str(warning.get("village_lgd_code") or "")
    issued_at = str(warning.get("generated_at") or admin_store.iso_utc(admin_store.utc_now()))
    reason = str(warning.get("reason") or "Decision-support threshold reached.")
    baseline_score = warning.get("baseline_score")
    soil_moisture = warning.get("soil_moisture")
    sensor_status = warning.get("sensor_status")

    subject_label = STAGE_SUBJECT_LABELS.get(stage, f"{stage_label} Risk Alert")
    if demo_scenario_label:
        prefix = "[DEMO SCENARIO] "
    elif is_test:
        prefix = "[TEST EMAIL] "
    else:
        prefix = ""
    subject = f"{prefix}FloodGuard Warning — {subject_label} for {village_name}"

    greeting = f"Hello {recipient_name}," if recipient_name else "Hello,"
    if demo_scenario_label:
        test_notice = (
            f"\n[PROTOTYPE DEMONSTRATION SCENARIO — {demo_scenario_label}]\n"
            "This is a simulated demonstration email from FloodGuard. "
            "It is NOT a real-world emergency alert or official government warning.\n"
        )
    elif is_test:
        test_notice = (
            "\n[TEST EMAIL — DEVELOPMENT CHECK ONLY]\n"
            "This is a test notification from FloodGuard. It does NOT represent a live emergency.\n"
        )
    else:
        test_notice = ""

    info_lines = [
        f"Village: {village_name} (LGD {village_code})",
        f"Warning Stage: {stage.upper()} ({stage_label} / {demo_level})",
        f"Warning Issue Time (UTC): {issued_at}",
        f"Summary: {reason}",
    ]
    if baseline_score is not None:
        info_lines.append(f"Baseline Modeled Susceptibility: {baseline_score}/100")
    if soil_moisture is not None:
        info_lines.append(
            f"Observed Soil Moisture: {soil_moisture}% (sensor status: {sensor_status or 'unknown'})"
        )

    dashboard_link = f"{dashboard_url}/"
    text_body = (
        f"{greeting}\n"
        f"{test_notice}\n"
        + "\n".join(info_lines)
        + "\n\nRecommended Precautionary Actions:\n"
        f"{guidance}\n\n"
        f"FloodGuard Dashboard: {dashboard_link}\n\n"
        "IMPORTANT NOTICE:\n"
        "Official instructions from government and local disaster-management authorities "
        "always take priority. "
        f"{WARNING_DISCLAIMER}\n"
    )

    if demo_scenario_label:
        test_banner_html = (
            '<div style="padding:12px 14px;margin-bottom:16px;border-radius:8px;'
            'background:#fef3c7;border:1px solid #f59e0b;color:#78350f;font-weight:700;">'
            f"DEMONSTRATION SCENARIO ({escape(demo_scenario_label)}) — SIMULATED PROTOTYPE OUTPUT, NOT A REAL EMERGENCY ALERT"
            "</div>"
        )
    elif is_test:
        test_banner_html = (
            '<div style="padding:12px 14px;margin-bottom:16px;border-radius:8px;'
            'background:#eff6ff;border:1px solid #93c5fd;color:#1e3a8a;font-weight:700;">'
            "TEST EMAIL — DEVELOPMENT CHECK ONLY (Not a live emergency alert)"
            "</div>"
        )
    else:
        test_banner_html = ""
    stage_color = str(stage_meta["color"])
    info_html = "".join(
        f"<li>{escape(line)}</li>" for line in info_lines
    )
    html_body = f"""<!doctype html>
<html>
<body style="font-family:Segoe UI,Arial,sans-serif;color:#0f172a;background:#f8fafc;padding:20px;">
  <div style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:24px;">
    {test_banner_html}
    <p style="margin:0 0 8px;font-size:12px;font-weight:700;letter-spacing:.06em;color:{escape(stage_color)};">
      FLOODGUARD DECISION-SUPPORT ALERT · {escape(stage.upper())} ({escape(stage_label.upper())})
    </p>
    <h1 style="margin:0 0 14px;font-size:20px;">{escape(village_name)}</h1>
    <p style="margin:0 0 14px;">{escape(greeting)}</p>
    <ul style="margin:0 0 18px;padding-left:20px;line-height:1.6;">{info_html}</ul>
    <div style="padding:14px;border-radius:8px;background:#fff7ed;border-left:4px solid {escape(stage_color)};margin-bottom:18px;">
      <strong style="display:block;margin-bottom:4px;">Recommended Precautionary Actions</strong>
      <span>{escape(guidance)}</span>
    </div>
    <p style="margin:0 0 18px;">
      <a href="{escape(dashboard_link)}" style="display:inline-block;padding:10px 16px;border-radius:8px;background:#166534;color:#ffffff;text-decoration:none;font-weight:700;">
        Open FloodGuard Dashboard
      </a>
    </p>
    <p style="margin:0;font-size:12px;color:#475569;line-height:1.5;border-top:1px solid #e2e8f0;padding-top:14px;">
      <strong>Official local authority instructions take priority.</strong>
      {escape(WARNING_DISCLAIMER)}
    </p>
  </div>
</body>
</html>"""
    return subject, text_body, html_body


def _deliver_notification_record(
    notification: dict[str, Any],
    *,
    subject: str,
    text_body: str,
    html_body: str,
    config: EmailConfig,
    sender: EmailSender,
) -> dict[str, Any]:
    attempts = int(notification.get("attempt_count") or 0)
    max_attempts = 1 + config.max_retries
    last_error: str | None = None

    for attempt_index in range(max_attempts):
        attempts += 1
        try:
            response = sender(
                config,
                str(notification["recipient_email"]),
                subject,
                text_body,
                html_body,
            )
            logger.info(
                "Email delivered id=%s recipient=%s village=%s stage=%s is_test=%s",
                notification["notification_id"],
                notification["recipient_email"],
                notification["village_lgd_code"],
                notification["warning_stage"],
                notification["is_test"],
            )
            return admin_store.update_email_notification(
                str(notification["notification_id"]),
                status="sent",
                attempt_count=attempts,
                provider=config.provider,
                provider_response=str(response)[:500],
                error_message=None,
                sent_at=admin_store.iso_utc(admin_store.utc_now()),
            )
        except Exception as error:  # noqa: BLE001 — record exact provider failure safely
            last_error = _sanitize_error(error, config)
            logger.warning(
                "Email attempt %s/%s failed id=%s recipient=%s error=%s",
                attempts,
                max_attempts,
                notification["notification_id"],
                notification["recipient_email"],
                last_error,
            )
            if attempt_index < max_attempts - 1 and config.retry_backoff_seconds > 0:
                time.sleep(config.retry_backoff_seconds * (attempt_index + 1))

    return admin_store.update_email_notification(
        str(notification["notification_id"]),
        status="failed",
        attempt_count=attempts,
        provider=config.provider,
        provider_response=None,
        error_message=last_error,
        sent_at=None,
    )


def trigger_demo_scenario_notifications(
    warning: dict[str, Any],
    *,
    demo_label: str,
    send_emails: bool = False,
    reset_demo_baseline: bool = False,
    event_key: str | None = None,
    sender: EmailSender | None = None,
) -> dict[str, Any]:
    """Run a clearly labelled prototype demonstration scenario without issuing real alerts."""
    village_code = str(warning["village_lgd_code"])
    village_name = str(warning["village_name"])
    current_stage = str(warning["stage"]).lower()
    demo_level = STAGE_TO_DEMO_LEVEL.get(current_stage, current_stage)

    latest_demo = (
        None
        if reset_demo_baseline
        else admin_store.get_latest_notification_event_for_village(
            village_code,
            include_test=True,
        )
    )
    prior_stage = (
        str(latest_demo["warning_stage"])
        if latest_demo and latest_demo.get("rainfall_mode") == "demo_scenario"
        else None
    )
    stage_increased = is_material_stage_increase(prior_stage, current_stage)
    issued_at = str(warning.get("generated_at") or admin_store.iso_utc(admin_store.utc_now()))
    resolved_key = event_key or (
        f"demo:{village_code}:{prior_stage or 'none'}->{current_stage}:{demo_label}:{issued_at}"
    )

    if not stage_increased and not reset_demo_baseline:
        return {
            "status": "no_stage_increase",
            "is_demo": True,
            "is_test": True,
            "previous_stage": prior_stage,
            "current_stage": current_stage,
            "demo_level": demo_level,
            "warning": warning,
            "sent_count": 0,
            "failed_count": 0,
            "notifications": [],
        }

    try:
        event = admin_store.create_notification_event(
            event_key=resolved_key,
            village_lgd_code=village_code,
            village_name=village_name,
            previous_stage=prior_stage,
            warning_stage=current_stage,
            warning_history_id=None,
            rainfall_mode="demo_scenario",
            is_test=True,
            trigger_reason=f"DEMO SCENARIO ({demo_label}): {warning.get('reason', '')}",
            issued_at=issued_at,
        )
    except admin_store.DuplicateEventError:
        existing = admin_store.get_notification_event_by_key(resolved_key)
        return {
            "status": "duplicate_prevented",
            "is_demo": True,
            "is_test": True,
            "event_id": existing["event_id"] if existing else None,
            "event_key": resolved_key,
            "warning": warning,
            "sent_count": 0,
            "failed_count": 0,
            "notifications": [],
        }

    recipients = admin_store.eligible_residents_for_village(village_code)
    logger.info(
        "Demo scenario triggered village=%s stage=%s (%s) recipients=%s send_emails=%s",
        village_code,
        current_stage,
        demo_level,
        len(recipients),
        send_emails,
    )
    if not send_emails:
        return {
            "status": "demo_evaluated_preview_only",
            "is_demo": True,
            "is_test": True,
            "demo_level": demo_level,
            "event": event,
            "warning": warning,
            "recipient_count": len(recipients),
            "sent_count": 0,
            "failed_count": 0,
            "notifications": [],
        }

    config = load_email_config()
    deliver = sender or send_via_smtp
    results: list[dict[str, Any]] = []
    for resident in recipients:
        subject, text_body, html_body = build_warning_email(
            warning,
            recipient_name=str(resident["full_name"]),
            dashboard_url=config.public_dashboard_url,
            is_test=True,
            demo_scenario_label=f"{demo_level} · {demo_label}",
        )
        notification = admin_store.create_email_notification(
            event_id=str(event["event_id"]),
            user_id=str(resident["user_id"]),
            recipient_email=str(resident["email"]),
            recipient_name=str(resident["full_name"]),
            village_lgd_code=village_code,
            village_name=village_name,
            warning_stage=current_stage,
            subject=subject,
            is_test=True,
            provider=config.provider,
        )
        if notification is None:
            continue
        results.append(
            _deliver_notification_record(
                notification,
                subject=subject,
                text_body=text_body,
                html_body=html_body,
                config=config,
                sender=deliver,
            )
        )

    return {
        "status": "demo_processed" if recipients else "no_eligible_recipients",
        "is_demo": True,
        "is_test": True,
        "demo_level": demo_level,
        "event": event,
        "warning": warning,
        "recipient_count": len(recipients),
        "sent_count": sum(1 for item in results if item["status"] == "sent"),
        "failed_count": sum(1 for item in results if item["status"] == "failed"),
        "notifications": results,
    }


def dispatch_real_warning_notifications(
    warning: dict[str, Any],
    *,
    previous_stage: str | None = None,
    warning_history_id: int | None = None,
    event_key: str | None = None,
    sender: EmailSender | None = None,
) -> dict[str, Any]:
    """Evaluate safety rules, stage escalation, and recipient delivery for a real warning."""
    if warning.get("status") != "available":
        return {"status": "skipped_unavailable", "sent_count": 0, "failed_count": 0}

    # Critical safety gate: NEVER send real emergency emails from simulated rainfall scenarios.
    if warning.get("scenario_is_simulated") or warning.get("rainfall_mode") != "current_conditions":
        raise NotificationSafetyBlockedError(
            "Simulated rainfall scenario warnings cannot trigger real emergency emails."
        )
    if warning.get("is_test"):
        raise NotificationSafetyBlockedError(
            "Test sensor inputs cannot trigger real emergency emails."
        )
    if not (real_warning_emails_enabled() and verified_current_warning_source_configured()):
        return {
            "status": "disabled_pending_verified_source",
            "sent_count": 0,
            "failed_count": 0,
            "reason": (
                "Automatic real warning emails are disabled until "
                "FLOODGUARD_REAL_WARNING_EMAILS_ENABLED=true and "
                "FLOODGUARD_VERIFIED_CURRENT_WARNING_SOURCE_CONFIGURED=true."
            ),
        }

    village_code = str(warning["village_lgd_code"])
    village_name = str(warning["village_name"])
    current_stage = str(warning["stage"]).lower()
    latest_event = admin_store.get_latest_notification_event_for_village(
        village_code,
        include_test=False,
    )
    prior_stage = (
        previous_stage
        if previous_stage is not None
        else (str(latest_event["warning_stage"]) if latest_event else None)
    )
    if not is_material_stage_increase(prior_stage, current_stage):
        return {
            "status": "no_stage_increase",
            "previous_stage": prior_stage,
            "current_stage": current_stage,
            "sent_count": 0,
            "failed_count": 0,
        }

    issued_at = str(warning.get("generated_at") or admin_store.iso_utc(admin_store.utc_now()))
    resolved_key = event_key or (
        f"real:{village_code}:{prior_stage or 'none'}->{current_stage}:wh:{warning_history_id}"
        if warning_history_id is not None
        else f"real:{village_code}:{prior_stage or 'none'}->{current_stage}:{issued_at}"
    )

    try:
        event = admin_store.create_notification_event(
            event_key=resolved_key,
            village_lgd_code=village_code,
            village_name=village_name,
            previous_stage=prior_stage,
            warning_stage=current_stage,
            warning_history_id=warning_history_id,
            rainfall_mode=str(warning.get("rainfall_mode") or "current_conditions"),
            is_test=False,
            trigger_reason=str(warning.get("reason") or ""),
            issued_at=issued_at,
        )
    except admin_store.DuplicateEventError:
        existing = admin_store.get_notification_event_by_key(resolved_key)
        return {
            "status": "duplicate_prevented",
            "event_id": existing["event_id"] if existing else None,
            "event_key": resolved_key,
            "sent_count": 0,
            "failed_count": 0,
        }

    recipients = admin_store.eligible_residents_for_village(village_code)
    config = load_email_config()
    deliver = sender or send_via_smtp
    results: list[dict[str, Any]] = []
    for resident in recipients:
        subject, text_body, html_body = build_warning_email(
            warning,
            recipient_name=str(resident["full_name"]),
            dashboard_url=config.public_dashboard_url,
            is_test=False,
        )
        notification = admin_store.create_email_notification(
            event_id=str(event["event_id"]),
            user_id=str(resident["user_id"]),
            recipient_email=str(resident["email"]),
            recipient_name=str(resident["full_name"]),
            village_lgd_code=village_code,
            village_name=village_name,
            warning_stage=current_stage,
            subject=subject,
            is_test=False,
            provider=config.provider,
        )
        if notification is None:
            continue
        results.append(
            _deliver_notification_record(
                notification,
                subject=subject,
                text_body=text_body,
                html_body=html_body,
                config=config,
                sender=deliver,
            )
        )

    sent_count = sum(1 for item in results if item["status"] == "sent")
    failed_count = sum(1 for item in results if item["status"] == "failed")
    return {
        "status": "processed" if recipients else "no_eligible_recipients",
        "event": event,
        "recipient_count": len(recipients),
        "sent_count": sent_count,
        "failed_count": failed_count,
        "notifications": results,
    }


def send_test_warning_email(
    *,
    recipient_email: str,
    village_lgd_code: str,
    warning: dict[str, Any],
    recipient_name: str | None = None,
    sender: EmailSender | None = None,
) -> dict[str, Any]:
    """Send a clearly labelled [TEST EMAIL] notification for development verification."""
    cleaned_email = admin_store.normalize_email(recipient_email)
    village = admin_store.resolve_village(village_lgd_code)
    now = admin_store.iso_utc(admin_store.utc_now())
    event = admin_store.create_notification_event(
        event_key=f"test:{village['village_lgd_code']}:{cleaned_email}:{now}:{os.urandom(4).hex()}",
        village_lgd_code=village["village_lgd_code"],
        village_name=village["village_name_en"],
        previous_stage=None,
        warning_stage=str(warning.get("stage") or "yellow"),
        warning_history_id=None,
        rainfall_mode=str(warning.get("rainfall_mode") or "test"),
        is_test=True,
        trigger_reason="Admin-initiated TEST EMAIL verification.",
        issued_at=str(warning.get("generated_at") or now),
    )
    config = load_email_config()
    deliver = sender or send_via_smtp
    subject, text_body, html_body = build_warning_email(
        warning,
        recipient_name=recipient_name,
        dashboard_url=config.public_dashboard_url,
        is_test=True,
    )
    notification = admin_store.create_email_notification(
        event_id=str(event["event_id"]),
        user_id=None,
        recipient_email=cleaned_email,
        recipient_name=recipient_name,
        village_lgd_code=village["village_lgd_code"],
        village_name=village["village_name_en"],
        warning_stage=str(warning.get("stage") or "yellow"),
        subject=subject,
        is_test=True,
        provider=config.provider,
    )
    assert notification is not None
    delivered = _deliver_notification_record(
        notification,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        config=config,
        sender=deliver,
    )
    return {"event": event, "notification": delivered}


def retry_failed_notification(
    notification_id: str,
    *,
    warning: dict[str, Any],
    sender: EmailSender | None = None,
) -> dict[str, Any]:
    existing = admin_store.get_email_notification(notification_id)
    if existing is None:
        raise KeyError(notification_id)
    if existing["status"] == "sent":
        return existing
    config = load_email_config()
    deliver = sender or send_via_smtp
    subject, text_body, html_body = build_warning_email(
        warning,
        recipient_name=existing.get("recipient_name"),
        dashboard_url=config.public_dashboard_url,
        is_test=bool(existing["is_test"]),
    )
    return _deliver_notification_record(
        existing,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        config=config,
        sender=deliver,
    )
