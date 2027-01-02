#!/usr/bin/env python3
"""Dual-port FastAPI server for HA (port 8020 LAN-only, port 8021 external proxy)."""

import asyncio
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import ipaddress
import logging
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import sys
import time
from urllib.parse import quote

from dotenv import load_dotenv
from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import uvicorn
import yaml

from admin_routes import build_admin_router
from api_routes import build_api_router
from darts_routes import build_darts_router
from auth import AuthDB, MIN_PASSWORD_LENGTH, is_ip_in_lan, resolve_db_path
from drivers.manager import HardwareManager
from bar_autofan import BarAutoFan
from media_autoclimate import MediaAutoClimate
from drivers.network_monitor import NetworkMonitor
from drivers.front_door_light import FrontDoorLightAutomation
from effects import LightningChaser
from mailer import send_password_reset_email, smtp_is_configured
from scenes import SceneEngine
from webhook_ws import build_webhook_ws_router
from google_home import build_google_home_router

PROJECT_ROOT = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_ROOT / "config.yaml"
ADMIN_ENABLED = True

LOGIN_MESSAGES = {
    "logged_out": "You have been signed out.",
    "reset": "Password updated. Sign in with your new password.",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("ha.app")


@dataclass(frozen=True)
class Settings:
    app_name: str
    timezone: str
    bind_host: str
    lan_port: int
    ext_port: int
    lan_cidr: str
    public_url: str
    trusted_proxies: frozenset[str]
    db_path: Path
    local_username: str
    session_days: int
    reset_token_minutes: int
    ac_name: str
    bulb_count: int
    active_plug_count: int
    spare_plug_count: int
    webhook_token: str = ""
    mock_hardware: bool = False


class RateLimiter:
    """In-memory sliding-window limiter for login and password-reset endpoints."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, bucket: str, window_s: int, now: float) -> deque[float]:
        q = self._hits[bucket]
        cutoff = now - window_s
        while q and q[0] <= cutoff:
            q.popleft()
        return q

    def is_limited(self, bucket: str, limit: int, window_s: int) -> bool:
        return len(self._prune(bucket, window_s, time.monotonic())) >= limit

    def record(self, bucket: str, window_s: int) -> None:
        now = time.monotonic()
        self._prune(bucket, window_s, now).append(now)

    def clear(self, bucket: str) -> None:
        self._hits.pop(bucket, None)


class ManagedServer(uvicorn.Server):
    """Uvicorn server whose shutdown is coordinated externally for dual ports."""

    def install_signal_handlers(self) -> None:
        return


def _normalize_ip(raw: str | None) -> str:
    if not raw:
        return ""
    text = raw.strip()
    try:
        addr = ipaddress.ip_address(text)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(addr)
    except ValueError:
        return ""


def load_settings() -> Settings:
    load_dotenv(PROJECT_ROOT / ".env")
    if not os.getenv("HA_SECRET_KEY", "").strip():
        raise RuntimeError("HA_SECRET_KEY is missing from ~/ha/.env.")

    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
    app_cfg = cfg.get("app", {})
    auth_cfg = cfg.get("auth", {})
    bulbs = cfg.get("bar_lights", {}).get("bulbs", [])
    plugs = cfg.get("plugs", {}).values()
    active_plugs = sum(1 for p in plugs if isinstance(p, dict) and p.get("enabled"))
    raw_proxies = os.getenv("HA_TRUSTED_PROXIES", "10.8.6.5,127.0.0.1,::1")
    proxies = frozenset(ip for part in raw_proxies.split(",") if (ip := _normalize_ip(part)))

    return Settings(
        app_name=str(app_cfg.get("name") or "HA"),
        timezone=str(app_cfg.get("timezone") or "Australia/Brisbane").strip() or "Australia/Brisbane",
        bind_host=os.getenv("HA_BIND_HOST", "0.0.0.0").strip() or "0.0.0.0",
        lan_port=int(os.getenv("HA_LAN_PORT", "8020")),
        ext_port=int(os.getenv("HA_EXT_PORT", "8021")),
        lan_cidr=os.getenv("HA_LAN_CIDR", "10.1.1.0/24").strip() or "10.1.1.0/24",
        public_url=os.getenv("HA_PUBLIC_URL", "https://ha.djrogers.net.au").strip().rstrip("/"),
        trusted_proxies=proxies,
        db_path=resolve_db_path(),
        local_username=str(auth_cfg.get("local_username") or "local").strip().lower(),
        session_days=int(auth_cfg.get("session_days") or 30),
        reset_token_minutes=int(auth_cfg.get("reset_token_minutes") or 30),
        ac_name=str(cfg.get("aircon", {}).get("name") or "Living/Media Room A/C"),
        bulb_count=len(bulbs),
        active_plug_count=active_plugs,
        spare_plug_count=max(0, len(plugs) - active_plugs),
        webhook_token=os.getenv("HA_LIGHTNING_WEBHOOK_TOKEN", "").strip(),
        mock_hardware=os.getenv("HA_MOCK_HARDWARE", "").strip().lower() in ("1", "true", "yes"),
    )


def safe_next_url(raw: str | None) -> str:
    target = (raw or "").strip()
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


def is_reset_token_valid(db: AuthDB, raw_token: str) -> bool:
    token = raw_token.strip()
    if not token or not db.db_path.exists():
        return False
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    with sqlite3.connect(db.db_path, timeout=5.0) as conn:
        row = conn.execute(
            """
            SELECT 1 FROM password_resets r
            JOIN users u ON u.id = r.user_id
            WHERE r.token_hash = ? AND r.used_at IS NULL
              AND r.expires_at > ? AND u.is_active = 1 AND u.is_local_only = 0
            """,
            (digest, now_iso),
        ).fetchone()
    return row is not None


def create_app(
    scope: str,
    settings: Settings,
    db: AuthDB,
    limiter: RateLimiter,
    hw: HardwareManager,
    chaser: LightningChaser,
    scenes: SceneEngine,
    shutdown_event: asyncio.Event | None = None,
) -> FastAPI:
    if scope not in ("lan", "ext"):
        raise ValueError("scope must be 'lan' or 'ext'.")

    session_cookie = f"ha_{scope}_session"
    csrf_cookie = f"ha_{scope}_csrf"
    app = FastAPI(title=f"{settings.app_name} ({scope.upper()})", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=str(PROJECT_ROOT / "static")), name="static")

    @app.get("/sw.js", include_in_schema=False)
    async def service_worker() -> FileResponse:
        return FileResponse(
            path=PROJECT_ROOT / "static" / "sw.js",
            media_type="text/javascript; charset=utf-8",
            headers={
                "Cache-Control": "no-cache",
                "Service-Worker-Allowed": "/",
            },
        )
    templates = Jinja2Templates(directory=str(PROJECT_ROOT / "templates"))

    def peer_ip(request: Request) -> str:
        return _normalize_ip(request.client.host if request.client else "")

    def client_ip(request: Request) -> str:
        peer = peer_ip(request)
        if scope == "ext" and peer in settings.trusted_proxies:
            cf_ip = _normalize_ip(request.headers.get("cf-connecting-ip"))
            if cf_ip:
                return cf_ip
            xff = request.headers.get("x-forwarded-for", "")
            first = _normalize_ip(xff.split(",")[0]) if xff else ""
            if first:
                return first
        return peer

    def is_https(request: Request) -> bool:
        if scope == "ext" and peer_ip(request) in settings.trusted_proxies:
            proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
            if proto in ("http", "https"):
                return proto == "https"
        return request.url.scheme == "https"

    def local_allowed(request: Request) -> bool:
        return scope == "lan" and is_ip_in_lan(peer_ip(request), settings.lan_cidr)

    def current_user(request: Request) -> dict | None:
        return db.get_session_user(request.cookies.get(session_cookie), required_scope=scope)

    def set_cookie(resp, name: str, value: str, request: Request, max_age: int) -> None:
        resp.set_cookie(
            key=name,
            value=value,
            max_age=max_age,
            path="/",
            httponly=True,
            samesite="lax",
            secure=is_https(request),
        )

    def check_csrf(request: Request, form_token: str) -> bool:
        cookie_token = request.cookies.get(csrf_cookie, "")
        return bool(cookie_token and form_token and hmac.compare_digest(cookie_token, form_token))

    def render(request: Request, name: str, ctx: dict, status_code: int = 200, rotate_csrf: bool = False):
        token = "" if rotate_csrf else request.cookies.get(csrf_cookie, "")
        needs_cookie = len(token) < 32
        if needs_cookie:
            token = secrets.token_urlsafe(32)
        payload = {
            "app_name": settings.app_name,
            "scope": scope,
            "admin_enabled": ADMIN_ENABLED,
            "csrf_token": token,
            **ctx,
        }
        resp = templates.TemplateResponse(request=request, name=name, context=payload, status_code=status_code)
        if needs_cookie:
            set_cookie(resp, csrf_cookie, token, request, max_age=86400 * 7)
        return resp

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/health")
    async def health():
        payload = {"status": "ok", "scope": scope, "app": settings.app_name}
        if scope == "lan":
            payload["hardware"] = hw.get_health()
        return payload

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request):
        user = current_user(request)
        if not user:
            return RedirectResponse(url="/login", status_code=303)
        return render(
            request,
            "dashboard.html",
            {
                "user": user,
                "client_ip": client_ip(request),
                "ac_name": settings.ac_name,
                "bulb_count": settings.bulb_count,
                "active_plug_count": settings.active_plug_count,
                "spare_plug_count": settings.spare_plug_count,
            },
        )

    @app.get("/audio", response_class=HTMLResponse)
    async def audio_blueprint(request: Request):
        user = current_user(request)
        if not user:
            return RedirectResponse(url="/login?next=/audio", status_code=303)
        return render(
            request,
            "audio.html",
            {
                "user": user,
                "client_ip": client_ip(request),
            },
        )

    @app.get("/spectrum", response_class=HTMLResponse)
    async def spectrum_page(request: Request):
        user = current_user(request)
        if not user:
            return RedirectResponse(url="/login?next=/spectrum", status_code=303)
        return render(
            request,
            "spectrum.html",
            {
                "user": user,
                "client_ip": client_ip(request),
            },
        )

    @app.get("/scenes", response_class=HTMLResponse)
    async def scenes_studio(request: Request):
        user = current_user(request)
        if not user:
            return RedirectResponse(url="/login?next=/scenes", status_code=303)
        return render(
            request,
            "scenes.html",
            {
                "user": user,
                "client_ip": client_ip(request),
            },
        )

    @app.get("/login", response_class=HTMLResponse)
    async def login_get(request: Request, next: str = "/", msg: str = ""):
        dest = safe_next_url(next)
        if current_user(request):
            return RedirectResponse(url=dest, status_code=303)
        return render(
            request,
            "login.html",
            {"allow_local": local_allowed(request), "next_url": dest, "message": LOGIN_MESSAGES.get(msg, "")},
        )

    @app.post("/login", response_class=HTMLResponse)
    async def login_post(
        request: Request,
        username: str = Form(""),
        password: str = Form(""),
        next: str = Form("/"),
        csrf_token: str = Form(""),
    ):
        dest = safe_next_url(next)
        clean_user = username.strip()
        ip = client_ip(request)
        allow_loc = local_allowed(request)

        if not check_csrf(request, csrf_token):
            return render(
                request,
                "login.html",
                {"allow_local": allow_loc, "next_url": dest, "username": clean_user, "error": "Session expired — please try signing in again."},
                status_code=403,
                rotate_csrf=True,
            )

        user_bucket = f"login:{scope}:{ip}:u:{clean_user.lower()}"
        ip_bucket = f"login:{scope}:{ip}:all"
        if limiter.is_limited(user_bucket, 5, 900) or limiter.is_limited(ip_bucket, 25, 900):
            db.log_event(clean_user or "unknown", scope, "auth.rate_limited", client_ip=ip)
            return render(
                request,
                "login.html",
                {"allow_local": allow_loc, "next_url": dest, "username": clean_user, "error": "Too many failed attempts. Try again in 15 minutes."},
                status_code=429,
            )

        user = await asyncio.to_thread(db.authenticate_password, clean_user, password)
        if not user:
            limiter.record(user_bucket, 900)
            limiter.record(ip_bucket, 900)
            db.log_event(clean_user or "unknown", scope, "auth.login_failed", client_ip=ip)
            return render(
                request,
                "login.html",
                {"allow_local": allow_loc, "next_url": dest, "username": clean_user, "error": "Invalid username or password."},
                status_code=401,
            )

        limiter.clear(user_bucket)
        raw_token = db.create_session(
            user["id"],
            scope=scope,
            days=settings.session_days,
            client_ip=ip,
            user_agent=request.headers.get("user-agent", ""),
        )
        db.log_event(user["username"], scope, "auth.login_ok", client_ip=ip)
        resp = RedirectResponse(url=dest, status_code=303)
        set_cookie(resp, session_cookie, raw_token, request, max_age=settings.session_days * 86400)
        set_cookie(resp, csrf_cookie, secrets.token_urlsafe(32), request, max_age=86400 * 7)
        return resp

    @app.post("/login/local")
    async def login_local_post(request: Request, next: str = Form("/"), csrf_token: str = Form("")):
        ip = client_ip(request)
        if scope != "lan":
            db.log_event(settings.local_username, scope, "auth.local_blocked", detail="external_port", client_ip=ip)
            return PlainTextResponse("Local login is disabled on the external port.", status_code=403)

        dest = safe_next_url(next)
        if not check_csrf(request, csrf_token):
            return render(
                request,
                "login.html",
                {"allow_local": local_allowed(request), "next_url": dest, "error": "Session expired — please tap Continue as Local again."},
                status_code=403,
                rotate_csrf=True,
            )

        raw_peer = peer_ip(request)
        user = db.authenticate_local(raw_peer, settings.lan_cidr, username=settings.local_username)
        if not user:
            db.log_event(settings.local_username, scope, "auth.local_blocked", detail="outside_lan_cidr", client_ip=raw_peer)
            return render(
                request,
                "login.html",
                {"allow_local": False, "next_url": dest, "error": "Local access is only allowed from your home LAN."},
                status_code=403,
            )

        raw_token = db.create_session(
            user["id"],
            scope="lan",
            days=settings.session_days,
            client_ip=raw_peer,
            user_agent=request.headers.get("user-agent", ""),
        )
        db.log_event(user["username"], "lan", "auth.login_ok", detail="local_passwordless", client_ip=raw_peer)
        resp = RedirectResponse(url=dest, status_code=303)
        set_cookie(resp, session_cookie, raw_token, request, max_age=settings.session_days * 86400)
        set_cookie(resp, csrf_cookie, secrets.token_urlsafe(32), request, max_age=86400 * 7)
        return resp

    @app.post("/logout")
    async def logout_post(request: Request, csrf_token: str = Form("")):
        if not check_csrf(request, csrf_token):
            return PlainTextResponse("Invalid CSRF token.", status_code=403)
        user = current_user(request)
        db.delete_session(request.cookies.get(session_cookie))
        if user:
            db.log_event(user["username"], scope, "auth.logout", client_ip=client_ip(request))
        resp = RedirectResponse(url="/login?msg=logged_out", status_code=303)
        resp.delete_cookie(session_cookie, path="/")
        return resp

    @app.get("/forgot", response_class=HTMLResponse)
    async def forgot_get(request: Request):
        return render(request, "forgot.html", {"smtp_configured": smtp_is_configured()})

    @app.post("/forgot", response_class=HTMLResponse)
    async def forgot_post(request: Request, identifier: str = Form(""), csrf_token: str = Form("")):
        has_smtp = smtp_is_configured()
        ident = identifier.strip()
        ip = client_ip(request)
        if not check_csrf(request, csrf_token):
            return render(
                request,
                "forgot.html",
                {"smtp_configured": has_smtp, "identifier": ident, "error": "Session expired — please submit again."},
                status_code=403,
                rotate_csrf=True,
            )
        if not has_smtp:
            return render(request, "forgot.html", {"smtp_configured": False}, status_code=503)

        bucket = f"forgot:{scope}:{ip}"
        if limiter.is_limited(bucket, 5, 900):
            return render(
                request,
                "forgot.html",
                {"smtp_configured": True, "error": "Too many reset requests. Try again in 15 minutes."},
                status_code=429,
            )
        limiter.record(bucket, 900)

        user = db.get_user_by_email(ident) if "@" in ident else db.get_user_by_username(ident)
        if user and user["is_active"] and not user["is_local_only"] and user["email"]:
            raw_token = db.create_reset_token(user["id"], minutes=settings.reset_token_minutes)
            base_url = settings.public_url if scope == "ext" else str(request.base_url).rstrip("/")
            reset_url = f"{base_url}/reset?token={quote(raw_token, safe='')}"
            try:
                await asyncio.to_thread(
                    send_password_reset_email,
                    user["email"],
                    user["username"],
                    reset_url,
                    settings.reset_token_minutes,
                    settings.app_name,
                )
                db.log_event(user["username"], scope, "auth.reset_requested", client_ip=ip)
            except Exception as exc:
                logger.exception("Failed sending password reset email for %s", user["username"])
                db.log_event(user["username"], scope, "auth.reset_email_failed", detail=type(exc).__name__, client_ip=ip)

        return render(
            request,
            "forgot.html",
            {
                "smtp_configured": True,
                "message": "If a matching account has an email on file, a single-use reset link has been sent.",
            },
        )

    @app.get("/reset", response_class=HTMLResponse)
    async def reset_get(request: Request, token: str = ""):
        clean = token.strip()
        return render(
            request,
            "reset.html",
            {"token": clean, "token_valid": is_reset_token_valid(db, clean), "min_password_length": MIN_PASSWORD_LENGTH},
        )

    @app.post("/reset", response_class=HTMLResponse)
    async def reset_post(
        request: Request,
        token: str = Form(""),
        password: str = Form(""),
        confirm_password: str = Form(""),
        csrf_token: str = Form(""),
    ):
        clean = token.strip()
        base_ctx = {"token": clean, "min_password_length": MIN_PASSWORD_LENGTH}
        if not check_csrf(request, csrf_token):
            return render(
                request,
                "reset.html",
                {**base_ctx, "token_valid": is_reset_token_valid(db, clean), "error": "Session expired — please submit again."},
                status_code=403,
                rotate_csrf=True,
            )
        if password != confirm_password:
            return render(
                request,
                "reset.html",
                {**base_ctx, "token_valid": is_reset_token_valid(db, clean), "error": "Passwords do not match."},
                status_code=400,
            )
        try:
            user = await asyncio.to_thread(db.consume_reset_token, clean, password)
        except ValueError as exc:
            return render(
                request,
                "reset.html",
                {**base_ctx, "token_valid": is_reset_token_valid(db, clean), "error": str(exc)},
                status_code=400,
            )
        if not user:
            return render(
                request,
                "reset.html",
                {**base_ctx, "token_valid": False, "error": "This password-reset link is invalid or has expired."},
                status_code=400,
            )

        db.log_event(user["username"], scope, "auth.password_reset", client_ip=client_ip(request))
        resp = RedirectResponse(url="/login?msg=reset", status_code=303)
        resp.delete_cookie(session_cookie, path="/")
        return resp

    app.include_router(
        build_admin_router(
            scope=scope,
            settings=settings,
            db=db,
            session_cookie=session_cookie,
            current_user=current_user,
            client_ip=client_ip,
            check_csrf=check_csrf,
            render=render,
        )
    )
    app.include_router(
        build_api_router(
            scope=scope,
            db=db,
            hw=hw,
            chaser=chaser,
            scenes=scenes,
            current_user=current_user,
            client_ip=client_ip,
            check_csrf=check_csrf,
        )
    )
    app.include_router(
        build_webhook_ws_router(
            scope=scope,
            settings=settings,
            db=db,
            hw=hw,
            chaser=chaser,
            scenes=scenes,
            session_cookie=session_cookie,
            peer_ip=peer_ip,
            client_ip=client_ip,
            webhook_token=settings.webhook_token,
            limiter=limiter,
            shutdown_event=shutdown_event,
        )
    )
    app.include_router(
        build_google_home_router(
            scope=scope,
            db=db,
            scenes=scenes,
            current_user=current_user,
            client_ip=client_ip,
        )
    )
    if scope == "lan":
        app.include_router(
            build_darts_router(
                scope=scope,
                lan_cidr=settings.lan_cidr,
                peer_ip=peer_ip,
                is_ip_in_lan=is_ip_in_lan,
            )
        )

    return app


async def serve_both() -> None:
    settings = load_settings()
    db = AuthDB(settings.db_path)
    db.init_db(local_username=settings.local_username)
    limiter = RateLimiter()
    shutdown_event = asyncio.Event()

    if not settings.webhook_token:
        logger.warning("HA_LIGHTNING_WEBHOOK_TOKEN is not set — /api/hooks/lightning will return 503.")

    hw = HardwareManager(
        CONFIG_PATH,
        force_mock=settings.mock_hardware,
        on_event=lambda action, target, detail: db.log_event(
            "automation", "system", action, target=target, detail=detail or None
        ),
    )
    chaser = LightningChaser(hw.bar_lights, hub=hw.hub)
    scenes = SceneEngine(
        hw,
        chaser,
        on_event=lambda action, target, detail: db.log_event(
            "scheduler", "system", action, target=target, detail=detail or None
        ),
    )

    lan_app = create_app("lan", settings, db, limiter, hw, chaser, scenes, shutdown_event)
    ext_app = create_app("ext", settings, db, limiter, hw, chaser, scenes, shutdown_event)
    lan_cfg = uvicorn.Config(
        lan_app, host=settings.bind_host, port=settings.lan_port, log_level="info", timeout_graceful_shutdown=5
    )
    ext_cfg = uvicorn.Config(
        ext_app, host=settings.bind_host, port=settings.ext_port, log_level="info", timeout_graceful_shutdown=5
    )
    lan_srv = ManagedServer(lan_cfg)
    ext_srv = ManagedServer(ext_cfg)

    loop = asyncio.get_running_loop()

    def _shutdown() -> None:
        logger.info("Shutdown signal received — stopping WebSockets, LAN, and external listeners.")
        shutdown_event.set()
        lan_srv.should_exit = True
        ext_srv.should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _shutdown)
        except NotImplementedError:
            pass

    hw.bar_autofan = BarAutoFan(hw)
    hw.media_autoclimate = MediaAutoClimate(hw)
    hw.network_monitor = NetworkMonitor(hw)
    hw.front_door_light = FrontDoorLightAutomation(__import__("yaml").safe_load(Path("config.yaml").read_text(encoding="utf-8")).get("front_door_light", {}))
    await hw.start(connect_now=True)
    await hw.bar_autofan.start()
    await hw.media_autoclimate.start()
    await hw.network_monitor.start()
    hw.front_door_light.start()
    try:
        mode = "MOCK" if settings.mock_hardware else "LIVE"
        logger.info(
            "Starting %s [%s] — LAN on %s:%s, EXT on %s:%s",
            settings.app_name,
            mode,
            settings.bind_host,
            settings.lan_port,
            settings.bind_host,
            settings.ext_port,
        )
        await asyncio.gather(lan_srv.serve(), ext_srv.serve())
    finally:
        shutdown_event.set()
        await scenes.stop()
        await asyncio.to_thread(chaser.stop, 5.0)
        await hw.network_monitor.stop()
        hw.front_door_light.stop()
        await hw.media_autoclimate.stop()
        await hw.bar_autofan.stop()
        await hw.stop()


def main() -> int:
    try:
        asyncio.run(serve_both())
        return 0
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
