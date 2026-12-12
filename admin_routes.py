"""FastAPI router for HA's /admin user-management, session, and activity log page."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import secrets
import time
from typing import Any, Callable
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from auth import AuthDB, MIN_PASSWORD_LENGTH
from mailer import send_password_reset_email, smtp_is_configured

logger = logging.getLogger("ha.admin")

LOG_FILTERS: tuple[tuple[str, str], ...] = (
    ("", "All"),
    ("auth.", "Auth"),
    ("user.", "Users"),
    ("session.", "Sessions"),
    ("admin.", "Admin"),
    ("bar.", "Bar Lights"),
    ("plug.", "Plugs"),
    ("ac.", "A/C"),
    ("scene.", "Scenes"),
    ("lightning.", "Lightning"),
    ("hook.", "Webhooks"),
    ("ws.", "WebSocket"),
    ("system.", "System"),
)
ALLOWED_FILTER_KEYS = {key for key, _ in LOG_FILTERS}
LOG_LIMITS: tuple[int, ...] = (25, 50, 100, 200)
FLASH_TTL_SECONDS = 60.0
FLASH_MAX_ITEMS = 200


def _load_tz(name: str) -> tuple[Any, str]:
    try:
        return ZoneInfo(name), name
    except Exception:
        return timezone.utc, "UTC"


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _format_ts(raw: str | None, tz: Any, with_seconds: bool = False) -> str:
    dt = _parse_iso(raw)
    if dt is None:
        return "Never" if raw is None else str(raw)
    fmt = "%d %b %H:%M:%S" if with_seconds else "%d %b %H:%M"
    return dt.astimezone(tz).strftime(fmt)


def _format_age(raw: str | None) -> str:
    dt = _parse_iso(raw)
    if dt is None:
        return "-"
    secs = max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    if secs < 60:
        return f"{secs}s"
    mins, _ = divmod(secs, 60)
    hours, mins = divmod(mins, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {mins}m"
    return f"{mins}m"


def _format_ua(ua: str | None) -> str:
    text = (ua or "").strip()
    if not text:
        return "-"
    low = text.lower()
    browser = next(
        (
            label
            for needle, label in (
                ("edg/", "Edge"),
                ("firefox/", "Firefox"),
                ("crios/", "Chrome"),
                ("chrome/", "Chrome"),
                ("safari/", "Safari"),
            )
            if needle in low
        ),
        "",
    )
    os_name = next(
        (
            label
            for needle, label in (
                ("iphone", "iPhone"),
                ("ipad", "iPad"),
                ("android", "Android"),
                ("windows", "Windows"),
                ("mac os", "macOS"),
                ("linux", "Linux"),
            )
            if needle in low
        ),
        "",
    )
    if browser and os_name:
        return f"{browser} on {os_name}"
    return text if len(text) <= 38 else f"{text[:35]}..."


def _validate_email(raw: str) -> str:
    clean = raw.strip()
    if not clean:
        return ""
    if "\r" in clean or "\n" in clean or any(ch.isspace() for ch in clean):
        raise ValueError("Email address cannot contain spaces or line breaks.")
    local_part, sep, domain = clean.partition("@")
    if not sep or not local_part or "." not in domain or "@" in domain:
        raise ValueError("Enter a valid email address or leave it blank.")
    return clean


def build_admin_router(
    *,
    scope: str,
    settings: Any,
    db: AuthDB,
    session_cookie: str,
    current_user: Callable[[Request], dict[str, Any] | None],
    client_ip: Callable[[Request], str],
    check_csrf: Callable[[Request, str], bool],
    render: Callable[..., Any],
) -> APIRouter:
    """Create the scoped /admin APIRouter bound to app.py's shared helpers."""
    router = APIRouter(prefix="/admin")
    tz, tz_label = _load_tz(str(getattr(settings, "timezone", "Australia/Brisbane")))
    # Single-use flash store: token -> (expires_monotonic, owner_user_id, kind, text)
    flashes: dict[str, tuple[float, int, str, str]] = {}

    def _flash_redirect(owner_id: int, kind: str, text: str) -> RedirectResponse:
        now = time.monotonic()
        expired = [k for k, v in flashes.items() if v[0] <= now]
        for key in expired:
            flashes.pop(key, None)
        while len(flashes) >= FLASH_MAX_ITEMS:
            flashes.pop(next(iter(flashes)))
        token = secrets.token_urlsafe(16)
        flashes[token] = (now + FLASH_TTL_SECONDS, owner_id, kind, text)
        return RedirectResponse(url=f"/admin?f={token}", status_code=303)

    def _pop_flash(token: str, owner_id: int) -> tuple[str, str]:
        clean = token.strip()
        entry = flashes.get(clean)
        if not entry:
            return "", ""
        expires_at, expected_owner, kind, text = entry
        if expires_at <= time.monotonic():
            flashes.pop(clean, None)
            return "", ""
        if expected_owner != owner_id:
            return "", ""
        flashes.pop(clean, None)
        return kind, text

    def _logout_redirect(msg: str) -> RedirectResponse:
        resp = RedirectResponse(url=f"/login?msg={msg}", status_code=303)
        resp.delete_cookie(session_cookie, path="/")
        return resp

    def _require_admin(request: Request):
        user = current_user(request)
        if not user:
            return None, RedirectResponse(url="/login?next=/admin", status_code=303)
        if user["role"] != "admin" or user["is_local_only"]:
            db.log_event(
                user["username"],
                scope,
                "admin.denied",
                target=request.url.path,
                client_ip=client_ip(request),
            )
            return None, PlainTextResponse("Admin access required.", status_code=403)
        return user, None

    def _require_admin_post(request: Request, csrf_token: str):
        admin, err = _require_admin(request)
        if err is not None:
            return None, err
        if not check_csrf(request, csrf_token):
            return None, PlainTextResponse(
                "Invalid or expired CSRF token. Refresh /admin and try again.",
                status_code=403,
            )
        return admin, None

    @router.get("", response_class=HTMLResponse)
    async def admin_index(
        request: Request,
        log_filter: str = "",
        log_limit: int = 50,
        f: str = "",
    ):
        admin, err = _require_admin(request)
        if err is not None:
            return err

        clean_filter = log_filter if log_filter in ALLOWED_FILTER_KEYS else ""
        clean_limit = log_limit if log_limit in LOG_LIMITS else 50
        flash_kind, flash_text = _pop_flash(f, admin["id"])

        raw_users = db.list_users()
        users = [
            {
                **u,
                "created_fmt": _format_ts(u.get("created_at"), tz),
                "last_login_fmt": _format_ts(u.get("last_login_at"), tz),
            }
            for u in raw_users
        ]
        active_admin_count = sum(
            1 for u in raw_users if u["role"] == "admin" and u["is_active"] and not u["is_local_only"]
        )

        raw_sessions = db.list_active_sessions(current_raw_token=request.cookies.get(session_cookie))
        sessions = [
            {
                **s,
                "created_fmt": _format_ts(s.get("created_at"), tz),
                "expires_fmt": _format_ts(s.get("expires_at"), tz),
                "age_fmt": _format_age(s.get("created_at")),
                "ua_short": _format_ua(s.get("user_agent")),
            }
            for s in raw_sessions
        ]

        raw_events = db.recent_events(limit=clean_limit, action_prefix=clean_filter)
        events = [{**ev, "ts_fmt": _format_ts(ev.get("ts_utc"), tz, with_seconds=True)} for ev in raw_events]

        return render(
            request,
            "admin.html",
            {
                "user": admin,
                "client_ip": client_ip(request),
                "users": users,
                "active_admin_count": active_admin_count,
                "sessions": sessions,
                "events": events,
                "log_filters": LOG_FILTERS,
                "log_filter": clean_filter,
                "log_limits": LOG_LIMITS,
                "log_limit": clean_limit,
                "smtp_configured": smtp_is_configured(),
                "min_password_length": MIN_PASSWORD_LENGTH,
                "tz_label": tz_label,
                "flash_kind": flash_kind,
                "flash_text": flash_text,
            },
        )

    @router.post("/users/create")
    async def create_user_route(
        request: Request,
        username: str = Form(""),
        display_name: str = Form(""),
        email: str = Form(""),
        role: str = Form("user"),
        password: str = Form(""),
        csrf_token: str = Form(""),
    ):
        admin, err = _require_admin_post(request, csrf_token)
        if err is not None:
            return err
        try:
            clean_email = _validate_email(email)
            created = await asyncio.to_thread(
                db.create_user,
                username,
                display_name,
                password,
                role,
                clean_email,
                admin["username"],
                scope,
            )
        except ValueError as exc:
            return _flash_redirect(admin["id"], "error", str(exc))
        return _flash_redirect(admin["id"], "ok", f"Created {created['role']} account '{created['username']}'.")

    @router.post("/users/{user_id}/profile")
    async def update_profile_route(
        request: Request,
        user_id: int,
        display_name: str = Form(""),
        email: str = Form(""),
        csrf_token: str = Form(""),
    ):
        admin, err = _require_admin_post(request, csrf_token)
        if err is not None:
            return err
        target = db.get_user_by_id(user_id)
        if target is None:
            return _flash_redirect(admin["id"], "error", "User not found.")
        try:
            clean_email = "" if target["is_local_only"] else _validate_email(email)
            db.update_profile(user_id, display_name, clean_email)
        except ValueError as exc:
            return _flash_redirect(admin["id"], "error", str(exc))
        db.log_event(admin["username"], scope, "user.update_profile", target=target["username"], client_ip=client_ip(request))
        return _flash_redirect(admin["id"], "ok", f"Updated profile for '{target['username']}'.")

    @router.post("/users/{user_id}/role")
    async def change_role_route(
        request: Request,
        user_id: int,
        role: str = Form(""),
        csrf_token: str = Form(""),
    ):
        admin, err = _require_admin_post(request, csrf_token)
        if err is not None:
            return err
        target = db.get_user_by_id(user_id)
        if target is None:
            return _flash_redirect(admin["id"], "error", "User not found.")
        if target["id"] == admin["id"] and role != "admin":
            return _flash_redirect(admin["id"], "error", "You cannot demote your own account while signed in.")
        try:
            db.set_user_role(user_id, role)
        except ValueError as exc:
            return _flash_redirect(admin["id"], "error", str(exc))
        db.log_event(
            admin["username"],
            scope,
            "user.role_change",
            target=target["username"],
            detail=f"{target['role']}->{role}",
            client_ip=client_ip(request),
        )
        return _flash_redirect(admin["id"], "ok", f"Changed '{target['username']}' role to {role}.")

    @router.post("/users/{user_id}/toggle")
    async def toggle_user_route(
        request: Request,
        user_id: int,
        active: str = Form(""),
        csrf_token: str = Form(""),
    ):
        admin, err = _require_admin_post(request, csrf_token)
        if err is not None:
            return err
        if active not in ("0", "1"):
            return _flash_redirect(admin["id"], "error", "Invalid status value.")
        want_active = active == "1"
        target = db.get_user_by_id(user_id)
        if target is None:
            return _flash_redirect(admin["id"], "error", "User not found.")
        if target["id"] == admin["id"] and not want_active:
            return _flash_redirect(admin["id"], "error", "You cannot disable your own account while signed in.")
        try:
            db.set_user_active(user_id, want_active)
        except ValueError as exc:
            return _flash_redirect(admin["id"], "error", str(exc))
        action = "user.enable" if want_active else "user.disable"
        db.log_event(admin["username"], scope, action, target=target["username"], client_ip=client_ip(request))
        verb = "Enabled" if want_active else "Disabled"
        return _flash_redirect(admin["id"], "ok", f"{verb} account '{target['username']}'.")

    @router.post("/users/{user_id}/password")
    async def set_password_route(
        request: Request,
        user_id: int,
        new_password: str = Form(""),
        confirm_password: str = Form(""),
        csrf_token: str = Form(""),
    ):
        admin, err = _require_admin_post(request, csrf_token)
        if err is not None:
            return err
        target = db.get_user_by_id(user_id)
        if target is None:
            return _flash_redirect(admin["id"], "error", "User not found.")
        if new_password != confirm_password:
            return _flash_redirect(admin["id"], "error", "Passwords did not match.")
        try:
            await asyncio.to_thread(db.set_password, user_id, new_password, True)
        except ValueError as exc:
            return _flash_redirect(admin["id"], "error", str(exc))
        db.log_event(admin["username"], scope, "user.password_set", target=target["username"], client_ip=client_ip(request))
        if target["id"] == admin["id"]:
            return _logout_redirect("reset")
        return _flash_redirect(
            admin["id"],
            "ok",
            f"Updated password for '{target['username']}' and cleared their existing sessions.",
        )

    @router.post("/users/{user_id}/send-reset")
    async def send_reset_route(
        request: Request,
        user_id: int,
        csrf_token: str = Form(""),
    ):
        admin, err = _require_admin_post(request, csrf_token)
        if err is not None:
            return err
        if not smtp_is_configured():
            return _flash_redirect(admin["id"], "error", "SMTP email is not configured in .env.")
        target = db.get_user_by_id(user_id)
        if target is None:
            return _flash_redirect(admin["id"], "error", "User not found.")
        if target["is_local_only"] or not target["is_active"]:
            return _flash_redirect(admin["id"], "error", "Password reset is only available for active named accounts.")
        if not target["email"]:
            return _flash_redirect(admin["id"], "error", f"No email address saved for '{target['username']}'.")

        raw_token = db.create_reset_token(user_id, minutes=settings.reset_token_minutes)
        base_url = settings.public_url if scope == "ext" else str(request.base_url).rstrip("/")
        reset_url = f"{base_url}/reset?token={quote(raw_token, safe='')}"
        try:
            sent = await asyncio.to_thread(
                send_password_reset_email,
                target["email"],
                target["username"],
                reset_url,
                settings.reset_token_minutes,
                settings.app_name,
            )
        except Exception as exc:
            logger.exception("Admin reset email failed for %s", target["username"])
            db.log_event(
                admin["username"],
                scope,
                "user.reset_email_failed",
                target=target["username"],
                detail=type(exc).__name__,
                client_ip=client_ip(request),
            )
            return _flash_redirect(admin["id"], "error", f"Failed to send reset email ({type(exc).__name__}).")
        if not sent:
            return _flash_redirect(admin["id"], "error", "Reset email was not sent — check SMTP settings.")

        db.log_event(admin["username"], scope, "user.reset_sent", target=target["username"], client_ip=client_ip(request))
        return _flash_redirect(admin["id"], "ok", f"Sent password-reset link to {target['email']}.")

    @router.post("/users/{user_id}/revoke-sessions")
    async def revoke_user_sessions_route(
        request: Request,
        user_id: int,
        csrf_token: str = Form(""),
    ):
        admin, err = _require_admin_post(request, csrf_token)
        if err is not None:
            return err
        target = db.get_user_by_id(user_id)
        if target is None:
            return _flash_redirect(admin["id"], "error", "User not found.")
        db.delete_user_sessions(user_id)
        db.log_event(admin["username"], scope, "session.revoke_all", target=target["username"], client_ip=client_ip(request))
        if target["id"] == admin["id"]:
            return _logout_redirect("logged_out")
        return _flash_redirect(admin["id"], "ok", f"Signed out all sessions for '{target['username']}'.")

    @router.post("/sessions/{session_id}/revoke")
    async def revoke_single_session_route(
        request: Request,
        session_id: int,
        csrf_token: str = Form(""),
    ):
        admin, err = _require_admin_post(request, csrf_token)
        if err is not None:
            return err
        revoked = db.delete_session_by_id(session_id)
        if revoked is None:
            return _flash_redirect(admin["id"], "error", "Session was already closed or expired.")
        db.log_event(
            admin["username"],
            scope,
            "session.revoke",
            target=revoked["username"],
            detail=f"id={session_id} scope={revoked['scope']}",
            client_ip=client_ip(request),
        )
        if current_user(request) is None:
            return _logout_redirect("logged_out")
        return _flash_redirect(
            admin["id"],
            "ok",
            f"Revoked {revoked['scope'].upper()} session for '{revoked['username']}'.",
        )

    return router
