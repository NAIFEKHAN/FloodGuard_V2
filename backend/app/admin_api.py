"""Protected Super Admin authentication, resident user management, and email alerts API."""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from backend.app import admin_store, notification_service, sensor_api, sensor_store


logger = logging.getLogger("floodguard.admin")
ADMIN_SESSION_COOKIE = "floodguard_admin_session"
router = APIRouter(prefix="/api/admin", tags=["admin"])


class AdminLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class ResidentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    phone_number: str | None = Field(default=None, max_length=32)
    village_lgd_code: str = Field(min_length=1, max_length=32)
    email_notifications_enabled: bool = True
    email_verified: bool = False
    account_status: Literal["active", "inactive"] = "active"


class ResidentUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, min_length=1, max_length=120)
    email: str | None = Field(default=None, min_length=3, max_length=254)
    phone_number: str | None = Field(default=None, max_length=32)
    village_lgd_code: str | None = Field(default=None, min_length=1, max_length=32)
    email_notifications_enabled: bool | None = None
    email_verified: bool | None = None
    account_status: Literal["active", "inactive"] | None = None


class TestEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipient_email: str = Field(min_length=3, max_length=254)
    recipient_name: str | None = Field(default=None, max_length=120)
    village_lgd_code: str = Field(min_length=1, max_length=32)
    stage: Literal["green", "yellow", "orange", "red"] = "orange"


class EvaluateNotificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    village_lgd_code: str = Field(min_length=1, max_length=32)
    mode: Literal["current", "scenario"] = "current"
    scenario: str = "baseline"
    multiplier: float | None = Field(default=None, ge=0.1, le=5.0)


class DemoScenarioRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    village_lgd_code: str = Field(min_length=1, max_length=32)
    demo_level: Literal[
        "low", "medium", "high", "critical", "green", "yellow", "orange", "red"
    ] | None = None
    rainfall_scenario: Literal[
        "moderate", "baseline", "heavy", "extreme", "custom"
    ] = "heavy"
    multiplier: float | None = Field(default=None, ge=0.1, le=5.0)
    send_emails: bool = False
    reset_demo_baseline: bool = False


class SensorAssignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sensor_name: str | None = Field(default=None, min_length=1, max_length=120)
    village_lgd_code: str | None = Field(default=None, max_length=32)
    latitude: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    longitude: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)
    is_test: bool | None = None


def _extract_token(
    authorization: str | None,
    cookie_token: str | None,
) -> str | None:
    if authorization:
        scheme, _, value = authorization.strip().partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
    if cookie_token and cookie_token.strip():
        return cookie_token.strip()
    return None


def require_super_admin(
    authorization: str | None = Header(default=None, alias="Authorization"),
    cookie_token: str | None = Cookie(default=None, alias=ADMIN_SESSION_COOKIE),
) -> dict[str, Any]:
    token = _extract_token(authorization, cookie_token)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Super Admin authentication is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    admin = admin_store.get_session_admin(token)
    if admin is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired Super Admin session.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if admin.get("role") != "SUPER_ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="SUPER_ADMIN role is required.",
        )
    return admin


@router.post("/auth/login")
def admin_login(
    payload: AdminLoginRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    admin = admin_store.authenticate_super_admin(
        email=payload.email,
        password=payload.password,
    )
    if admin is None:
        logger.warning("Failed Super Admin login attempt for email=%s", payload.email)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Super Admin email or password.",
        )
    session = admin_store.create_session(str(admin["admin_id"]))
    logger.info("Super Admin login succeeded admin_id=%s", admin["admin_id"])
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=ADMIN_SESSION_COOKIE,
        value=session["token"],
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
        max_age=admin_store.session_ttl_minutes() * 60,
    )
    return {
        "access_token": session["token"],
        "token_type": "bearer",
        "expires_at": session["expires_at"],
        "admin": admin,
    }


@router.post("/auth/logout")
def admin_logout(
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None, alias="Authorization"),
    cookie_token: str | None = Cookie(default=None, alias=ADMIN_SESSION_COOKIE),
) -> dict[str, Any]:
    token = _extract_token(authorization, cookie_token)
    revoked = admin_store.revoke_session(token) if token else False
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.delete_cookie(
        key=ADMIN_SESSION_COOKIE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=is_https,
    )
    return {"status": "logged_out", "revoked": revoked}


@router.get("/auth/me")
def admin_me(admin: dict[str, Any] = Depends(require_super_admin)) -> dict[str, Any]:
    return {"admin": admin}


@router.get("/overview")
def admin_overview(
    admin: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    from backend.app.warning_api import evaluate_all_warnings

    warnings = evaluate_all_warnings(mode="current", persist_history=False)
    return {
        "admin": admin,
        "users": admin_store.resident_summary_counts(),
        "notifications": admin_store.notification_summary_counts(),
        "email_safety": notification_service.email_safety_status(),
        "warning_summary": {
            "mode": warnings["mode"],
            "mode_label": warnings["mode_label"],
            "stage_counts": warnings["stage_counts"],
            "coverage": warnings["coverage"],
            "generated_at": warnings["generated_at"],
            "disclaimer": warnings["disclaimer"],
        },
        "recent_notifications": admin_store.list_email_notifications(limit=25),
        "recent_events": admin_store.list_notification_events(limit=25),
    }


@router.get("/users")
def list_users(
    search: str | None = Query(default=None, max_length=120),
    village_lgd_code: str | None = Query(default=None, max_length=32),
    account_status: Literal["active", "inactive"] | None = Query(default=None),
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    records = admin_store.list_resident_users(
        search=search,
        village_lgd_code=village_lgd_code,
        account_status=account_status,
    )
    return {"record_count": len(records), "records": records}


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_user(
    payload: ResidentCreateRequest,
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    try:
        return admin_store.create_resident_user(
            full_name=payload.full_name,
            email=payload.email,
            phone_number=payload.phone_number,
            village_lgd_code=payload.village_lgd_code,
            email_notifications_enabled=payload.email_notifications_enabled,
            email_verified=payload.email_verified,
            account_status=payload.account_status,
        )
    except admin_store.DuplicateEmailError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except admin_store.InvalidVillageError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.patch("/users/{user_id}")
def update_user(
    user_id: str,
    payload: ResidentUpdateRequest,
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    fields = payload.model_fields_set
    try:
        return admin_store.update_resident_user(
            user_id,
            full_name=payload.full_name if "full_name" in fields else None,
            email=payload.email if "email" in fields else None,
            phone_number=payload.phone_number if "phone_number" in fields else None,
            phone_number_set="phone_number" in fields,
            village_lgd_code=(
                payload.village_lgd_code if "village_lgd_code" in fields else None
            ),
            email_notifications_enabled=(
                payload.email_notifications_enabled
                if "email_notifications_enabled" in fields
                else None
            ),
            email_verified=(
                payload.email_verified if "email_verified" in fields else None
            ),
            account_status=(
                payload.account_status if "account_status" in fields else None
            ),
        )
    except admin_store.UserNotFoundError as error:
        raise HTTPException(status_code=404, detail="Resident user not found.") from error
    except admin_store.DuplicateEmailError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except admin_store.InvalidVillageError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/users/{user_id}/deactivate")
def deactivate_user(
    user_id: str,
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    try:
        return admin_store.set_resident_status(user_id, "inactive")
    except admin_store.UserNotFoundError as error:
        raise HTTPException(status_code=404, detail="Resident user not found.") from error


@router.post("/users/{user_id}/activate")
def activate_user(
    user_id: str,
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    try:
        return admin_store.set_resident_status(user_id, "active")
    except admin_store.UserNotFoundError as error:
        raise HTTPException(status_code=404, detail="Resident user not found.") from error


@router.delete("/users/{user_id}")
def delete_user(
    user_id: str,
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, str]:
    if not admin_store.delete_resident_user(user_id):
        raise HTTPException(status_code=404, detail="Resident user not found.")
    return {"status": "deleted", "user_id": user_id}


@router.get("/notifications")
def list_notifications(
    village_lgd_code: str | None = Query(default=None, max_length=32),
    status_filter: Literal["pending", "sent", "failed", "skipped"] | None = Query(
        default=None, alias="status"
    ),
    limit: int = Query(default=100, ge=1, le=500),
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    records = admin_store.list_email_notifications(
        village_lgd_code=village_lgd_code,
        status=status_filter,
        limit=limit,
    )
    return {"record_count": len(records), "records": records}


@router.get("/notification-events")
def list_notification_events(
    village_lgd_code: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=100, ge=1, le=500),
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    records = admin_store.list_notification_events(
        village_lgd_code=village_lgd_code,
        limit=limit,
    )
    return {"record_count": len(records), "records": records}


@router.post("/notifications/test-email")
def send_test_email(
    payload: TestEmailRequest,
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    from backend.app.warning_api import evaluate_village_warning

    try:
        village = admin_store.resolve_village(payload.village_lgd_code)
    except admin_store.InvalidVillageError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

    warning = evaluate_village_warning(
        village["village_lgd_code"],
        mode="current",
        persist_history=False,
    )
    if warning.get("status") != "available":
        warning = {
            "status": "available",
            "village_lgd_code": village["village_lgd_code"],
            "village_name": village["village_name_en"],
            "stage": payload.stage,
            "reason": "Development test-email verification (not a live observation).",
            "generated_at": admin_store.iso_utc(admin_store.utc_now()),
            "rainfall_mode": "test",
        }
    else:
        warning = {
            **warning,
            "stage": payload.stage,
            "reason": (
                f"TEST EMAIL check for {village['village_name_en']}. "
                + str(warning.get("reason") or "")
            ),
        }

    try:
        return notification_service.send_test_warning_email(
            recipient_email=payload.recipient_email,
            recipient_name=payload.recipient_name,
            village_lgd_code=village["village_lgd_code"],
            warning=warning,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/notifications/evaluate")
def evaluate_real_notifications(
    payload: EvaluateNotificationRequest,
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    from backend.app.warning_api import evaluate_village_warning

    if payload.mode == "scenario":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Simulated rainfall scenarios cannot trigger real emergency emails. "
                "Use mode='current' with a verified current warning source or use "
                "POST /api/admin/notifications/test-email."
            ),
        )
    warning = evaluate_village_warning(
        payload.village_lgd_code,
        mode="current",
        persist_history=True,
    )
    try:
        return notification_service.dispatch_real_warning_notifications(warning)
    except notification_service.NotificationSafetyBlockedError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post("/notifications/demo-scenario")
def trigger_demo_scenario(
    payload: DemoScenarioRequest,
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    from backend.app.warning_api import evaluate_village_warning
    from backend.app.warning_config import WARNING_STAGES

    try:
        village = admin_store.resolve_village(payload.village_lgd_code)
    except admin_store.InvalidVillageError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

    evaluated = evaluate_village_warning(
        village["village_lgd_code"],
        mode="scenario",
        scenario=payload.rainfall_scenario,
        multiplier=payload.multiplier,
        persist_history=False,
    )
    if payload.demo_level is not None:
        stage = notification_service.DEMO_LEVEL_TO_STAGE[payload.demo_level]
        stage_meta = WARNING_STAGES[stage]
        demo_label = (
            f"{notification_service.STAGE_TO_DEMO_LEVEL[stage]} ({stage_meta['label']})"
        )
        warning = {
            **evaluated,
            "status": "available",
            "village_lgd_code": village["village_lgd_code"],
            "village_name": village["village_name_en"],
            "stage": stage,
            "label": stage_meta["label"],
            "color": stage_meta["color"],
            "guidance": stage_meta["guidance"],
            "reason": (
                f"DEMONSTRATION SCENARIO {demo_label} (simulated evaluation; not a live observation). "
                + str(evaluated.get("reason") or "")
            ),
            "generated_at": admin_store.iso_utc(admin_store.utc_now()),
            "scenario_is_simulated": True,
            "is_test": True,
        }
    else:
        if evaluated.get("status") != "available":
            raise HTTPException(
                status_code=422,
                detail=(
                    "This village is outside the 40-village model coverage. "
                    "Select an explicit demo_level (Low/Medium/High/Critical) or a 40-village code."
                ),
            )
        demo_label = str(evaluated.get("rainfall_scenario_name") or payload.rainfall_scenario)
        warning = {
            **evaluated,
            "scenario_is_simulated": True,
            "is_test": True,
        }

    return notification_service.trigger_demo_scenario_notifications(
        warning,
        demo_label=demo_label,
        send_emails=payload.send_emails,
        reset_demo_baseline=payload.reset_demo_baseline,
    )


@router.post("/notifications/{notification_id}/retry")
def retry_notification(
    notification_id: str,
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    from backend.app.warning_api import evaluate_village_warning

    existing = admin_store.get_email_notification(notification_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Notification record not found.")
    if existing["status"] == "sent":
        return existing
    if not existing["is_test"] and not (
        notification_service.real_warning_emails_enabled()
        and notification_service.verified_current_warning_source_configured()
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "Real warning email delivery is disabled until a verified current "
                "warning source is configured."
            ),
        )

    warning = evaluate_village_warning(
        str(existing["village_lgd_code"]),
        mode="current",
        persist_history=False,
    )
    warning = {
        **warning,
        "village_lgd_code": existing["village_lgd_code"],
        "village_name": existing["village_name"],
        "stage": existing["warning_stage"],
        "generated_at": existing["created_at"],
    }
    return notification_service.retry_failed_notification(
        notification_id,
        warning=warning,
    )


@router.get("/sensors")
def admin_list_sensors(
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    records = [sensor_api._with_village(sensor) for sensor in sensor_store.list_sensors()]
    return {"record_count": len(records), "records": records}


@router.patch("/sensors/{sensor_id}")
def admin_assign_sensor(
    sensor_id: str,
    payload: SensorAssignmentRequest,
    _: dict[str, Any] = Depends(require_super_admin),
) -> dict[str, Any]:
    fields = payload.model_fields_set
    resolved_village: str | None = None
    village_set = "village_lgd_code" in fields
    if village_set and payload.village_lgd_code is not None:
        cleaned_code = payload.village_lgd_code.strip()
        if cleaned_code:
            try:
                village = admin_store.resolve_village(cleaned_code)
            except admin_store.InvalidVillageError as error:
                raise HTTPException(status_code=404, detail=str(error)) from error
            resolved_village = str(village["village_lgd_code"])
        else:
            resolved_village = None

    try:
        updated = sensor_store.update_sensor_assignment(
            sensor_id,
            sensor_name=payload.sensor_name if "sensor_name" in fields else None,
            village_lgd_code=resolved_village,
            village_lgd_code_set=village_set,
            latitude=payload.latitude if "latitude" in fields else None,
            latitude_set="latitude" in fields,
            longitude=payload.longitude if "longitude" in fields else None,
            longitude_set="longitude" in fields,
            is_test=payload.is_test if "is_test" in fields else None,
        )
    except sensor_store.SensorNotFoundError as error:
        raise HTTPException(status_code=404, detail="Sensor ID was not found.") from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return sensor_api._with_village(updated)
