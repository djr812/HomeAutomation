"""LAN-only lightning strike webhook and authenticated /ws live state stream for HA."""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import math
import re
from typing import Any, Callable
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from starlette.requests import HTTPConnection

from api_routes import build_full_state
from auth import AuthDB, is_ip_in_lan
from drivers.base import utc_now_iso
from drivers.manager import HardwareManager
from effects import LightningChaser
from scenes import SceneEngine

MAX_HOOK_BODY_BYTES = 4_096
MAX_WS_TEXT_BYTES = 1_024
DEFAULT_HEARTBEAT_SECONDS = 30.0
DEFAULT_MAX_WS_CONNECTIONS = 32
HOOK_ALLOWED_KEYS = frozenset({"distance_km", "profile", "source", "strike_time"})
HOOK_AUTH_FAIL_LIMIT = 10
HOOK_AUTH_FAIL_WINDOW_S = 300
_SAFE_META_RE = re.compile(r"[^A-Za-z0-9._:/+-]+")


def _err(message: str, status_code: int, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message}, status_code=status_code, headers=headers)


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


def _is_webhook_peer_allowed(peer: str, lan_cidr: str) -> bool:
    clean = _normalize_ip(peer)
    if not clean:
        return False
    try:
        if ipaddress.ip_address(clean).is_loopback:
            return True
    except ValueError:
        return False
    return is_ip_in_lan(clean, lan_cidr)


def _normalize_origin(raw: str) -> tuple[str, str, int] | None:
    text = raw.strip()
    if not text:
        return None
    parsed = urlsplit(text)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return None
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        return None
    return scheme, parsed.hostname.lower(), port


def _normalize_host_header(raw: str, default_scheme: str) -> tuple[str, int] | None:
    text = raw.strip().split(",")[0].strip()
    if not text or "/" in text or "@" in text:
        return None
    parsed = urlsplit(f"{default_scheme}://{text}")
    if not parsed.hostname:
        return None
    try:
        port = parsed.port or (443 if default_scheme == "https" else 80)
    except ValueError:
        return None
    return parsed.hostname.lower(), port


def _is_origin_allowed(websocket: WebSocket, scope: str, settings: Any, raw_peer: str) -> bool:
    raw_origin = websocket.headers.get("origin")
    if raw_origin is None:
        return True
    origin = _normalize_origin(raw_origin)
    if origin is None:
        return False

    trusted_proxies = getattr(settings, "trusted_proxies", frozenset())
    from_trusted_proxy = scope == "ext" and raw_peer in trusted_proxies
    proto = "https" if websocket.url.scheme == "wss" else "http"
    if from_trusted_proxy:
        xf_proto = websocket.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        if xf_proto in ("http", "https"):
            proto = xf_proto

    allowed: set[tuple[str, str, int]] = set()
    host = _normalize_host_header(websocket.headers.get("host", ""), proto)
    if host is not None:
        allowed.add((proto, host[0], host[1]))
    if from_trusted_proxy:
        xf_host = _normalize_host_header(websocket.headers.get("x-forwarded-host", ""), proto)
        if xf_host is not None:
            allowed.add((proto, xf_host[0], xf_host[1]))
    if scope == "ext":
        pub = _normalize_origin(str(getattr(settings, "public_url", "") or ""))
        if pub is not None:
            allowed.add(pub)
    return origin in allowed


def _extract_bearer(header_value: str | None) -> str:
    text = (header_value or "").strip()
    scheme, sep, token = text.partition(" ")
    if not sep or scheme.lower() != "bearer":
        return ""
    return token.strip()


def _sanitize_text(raw: Any, field: str, default: str, max_len: int) -> str:
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise ValueError(f"'{field}' must be a string.")
    cleaned = _SAFE_META_RE.sub("_", raw.strip()).strip("_")
    return cleaned[:max_len] or default


def _parse_strike_time(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bool):
        raise ValueError("'strike_time' must be a string or number.")
    if isinstance(raw, (int, float)):
        if math.isnan(raw) or math.isinf(raw):
            raise ValueError("'strike_time' must be finite.")
        raw = str(raw)
    return _sanitize_text(raw, "strike_time", "", 40)


async def _read_hook_payload(request: Request) -> tuple[float | None, str | None, str, str]:
    raw = await request.body()
    if len(raw) > MAX_HOOK_BODY_BYTES:
        raise ValueError("Request body is too large.")
    if not raw.strip():
        raise ValueError("JSON request body is required.")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid JSON request body.") from exc
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object.")
    unknown = sorted(set(data.keys()) - HOOK_ALLOWED_KEYS)
    if unknown:
        raise ValueError(f"Unknown field(s): {', '.join(unknown)}.")

    raw_dist = data.get("distance_km")
    distance_km: float | None = None
    if raw_dist is not None:
        if isinstance(raw_dist, bool) or not isinstance(raw_dist, (int, float)):
            raise ValueError("'distance_km' must be a number.")
        distance_km = float(raw_dist)
        if math.isnan(distance_km) or math.isinf(distance_km) or distance_km < 0:
            raise ValueError("'distance_km' must be a finite number 0 or greater.")

    raw_profile = data.get("profile")
    profile: str | None = None
    if raw_profile is not None:
        if not isinstance(raw_profile, str) or not raw_profile.strip():
            raise ValueError("'profile' must be a non-empty string.")
        profile = raw_profile.strip().lower()

    if distance_km is None and profile is None:
        raise ValueError("Provide 'distance_km' or 'profile'.")

    source_label = _sanitize_text(data.get("source"), "source", "weatherwall", 32)
    strike_time = _parse_strike_time(data.get("strike_time"))
    return distance_km, profile, source_label, strike_time


def _fmt_detail(pairs: dict[str, Any]) -> str:
    parts = [f"{k}={v}" for k, v in pairs.items() if v is not None and v != ""]
    joined = " ".join(parts)
    return joined if len(joined) <= 220 else f"{joined[:217]}..."


def build_webhook_ws_router(
    *,
    scope: str,
    settings: Any,
    db: AuthDB,
    hw: HardwareManager,
    chaser: LightningChaser,
    scenes: SceneEngine,
    session_cookie: str,
    peer_ip: Callable[[HTTPConnection], str],
    client_ip: Callable[[HTTPConnection], str],
    webhook_token: str = "",
    limiter: Any = None,
    shutdown_event: asyncio.Event | None = None,
    heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
    max_ws_connections: int = DEFAULT_MAX_WS_CONNECTIONS,
) -> APIRouter:
    """Create the scoped APIRouter hosting POST /api/hooks/lightning and WS /ws."""
    router = APIRouter()
    expected_token = webhook_token.strip()
    hb_s = max(0.05, float(heartbeat_seconds))
    max_conn = max(1, int(max_ws_connections))
    active_ws = 0

    @router.post("/api/hooks/lightning")
    async def lightning_webhook(request: Request):
        raw_peer = _normalize_ip(peer_ip(request))
        if scope != "lan":
            db.log_event(
                "webhook",
                scope,
                "hook.lightning_blocked",
                target="bar_lights",
                detail="external_port",
                client_ip=client_ip(request),
            )
            return _err("Lightning webhook is disabled on the external port.", 403)

        lan_cidr = str(getattr(settings, "lan_cidr", "10.1.1.0/24"))
        if not _is_webhook_peer_allowed(raw_peer, lan_cidr):
            db.log_event(
                "webhook",
                scope,
                "hook.lightning_blocked",
                target="bar_lights",
                detail="outside_lan",
                client_ip=raw_peer,
            )
            return _err("Lightning webhook is only allowed from loopback or your home LAN.", 403)

        if not expected_token:
            db.log_event(
                "webhook",
                scope,
                "hook.lightning_unconfigured",
                target="bar_lights",
                client_ip=raw_peer,
            )
            return _err("Lightning webhook token is not configured.", 503)

        fail_bucket = f"hook:lightning:{raw_peer}"
        if limiter is not None and limiter.is_limited(fail_bucket, HOOK_AUTH_FAIL_LIMIT, HOOK_AUTH_FAIL_WINDOW_S):
            db.log_event(
                "webhook",
                scope,
                "hook.lightning_rate_limited",
                target="bar_lights",
                client_ip=raw_peer,
            )
            return _err(
                "Too many invalid webhook tokens. Try again later.",
                429,
                headers={"Retry-After": str(HOOK_AUTH_FAIL_WINDOW_S)},
            )

        supplied = _extract_bearer(request.headers.get("authorization"))
        if not supplied or not hmac.compare_digest(supplied, expected_token):
            if limiter is not None:
                limiter.record(fail_bucket, HOOK_AUTH_FAIL_WINDOW_S)
            db.log_event(
                "webhook",
                scope,
                "hook.lightning_auth_failed",
                target="bar_lights",
                client_ip=raw_peer,
            )
            return _err("Invalid or missing bearer token.", 401, headers={"WWW-Authenticate": "Bearer"})

        if limiter is not None:
            limiter.clear(fail_bucket)

        try:
            distance_km, profile, source_label, strike_time = await _read_hook_payload(request)
            res = await asyncio.to_thread(
                chaser.trigger,
                profile=profile,
                distance_km=distance_km,
                source=f"hook:{source_label}",
                force=False,
                blocking=False,
            )
        except ValueError as exc:
            return _err(str(exc), 400)

        target = str(res.get("profile") or (f"{distance_km}km" if distance_km is not None else "bar_lights"))
        db.log_event(
            f"hook:{source_label}",
            scope,
            "hook.lightning_strike",
            target=target,
            detail=_fmt_detail(
                {
                    "accepted": res["accepted"],
                    "km": res.get("distance_km", distance_km),
                    "reason": res.get("reason"),
                    "strike_time": strike_time or None,
                }
            ),
            client_ip=raw_peer,
        )
        return JSONResponse({"ok": True, **res}, status_code=202 if res["accepted"] else 200)

    @router.websocket("/ws")
    async def state_stream(websocket: WebSocket):
        nonlocal active_ws
        if shutdown_event is not None and shutdown_event.is_set():
            await websocket.close(code=1001)
            return

        raw_peer = _normalize_ip(peer_ip(websocket))
        if not _is_origin_allowed(websocket, scope, settings, raw_peer):
            bad_origin = (websocket.headers.get("origin") or "invalid").strip()[:120]
            db.log_event(
                "unknown",
                scope,
                "ws.origin_blocked",
                target="/ws",
                detail=bad_origin,
                client_ip=client_ip(websocket),
            )
            await websocket.close(code=4403)
            return

        raw_token = websocket.cookies.get(session_cookie)
        if not db.get_session_user(raw_token, required_scope=scope):
            await websocket.close(code=4401)
            return

        if active_ws >= max_conn:
            await websocket.close(code=1013)
            return

        active_ws += 1
        queue = hw.hub.subscribe(maxsize=32)
        send_lock = asyncio.Lock()

        async def _send_json(payload: dict[str, Any]) -> None:
            async with send_lock:
                await websocket.send_json(payload)

        async def _close_quietly(code: int, reason: str = "") -> None:
            try:
                async with send_lock:
                    await websocket.close(code=code, reason=reason)
            except (WebSocketDisconnect, RuntimeError, OSError):
                pass

        def _snapshot_frame() -> dict[str, Any]:
            return {
                "type": "snapshot",
                "scope": scope,
                "ts_utc": utc_now_iso(),
                "data": build_full_state(hw, chaser, scenes),
            }

        async def _sender() -> None:
            try:
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=hb_s)
                    except asyncio.TimeoutError:
                        if db.get_session_user(raw_token, required_scope=scope) is None:
                            await _close_quietly(4401, "Session expired")
                            return
                        await _send_json({"type": "ping", "ts_utc": utc_now_iso()})
                        continue
                    await _send_json(
                        {
                            "type": "update",
                            "domain": event["domain"],
                            "ts_utc": event["ts_utc"],
                            "data": event["data"],
                        }
                    )
            except (WebSocketDisconnect, RuntimeError, OSError):
                return

        async def _receiver() -> None:
            try:
                while True:
                    try:
                        raw_msg = await websocket.receive_text()
                    except KeyError:
                        await _send_json({"type": "error", "error": "Text JSON frames only."})
                        continue
                    if len(raw_msg) > MAX_WS_TEXT_BYTES:
                        await _close_quietly(1009, "Message too large")
                        return
                    stripped = raw_msg.strip()
                    if stripped.lower() == "ping":
                        await _send_json({"type": "pong", "ts_utc": utc_now_iso()})
                        continue
                    try:
                        msg = json.loads(stripped)
                    except json.JSONDecodeError:
                        await _send_json({"type": "error", "error": "Invalid JSON message."})
                        continue
                    if not isinstance(msg, dict):
                        await _send_json({"type": "error", "error": "Message must be a JSON object."})
                        continue
                    msg_type = str(msg.get("type") or "").strip().lower()
                    if msg_type == "ping":
                        await _send_json({"type": "pong", "ts_utc": utc_now_iso()})
                    elif msg_type == "sync":
                        if db.get_session_user(raw_token, required_scope=scope) is None:
                            await _close_quietly(4401, "Session expired")
                            return
                        await _send_json(_snapshot_frame())
                    else:
                        await _send_json({"type": "error", "error": "Unsupported message type."})
            except (WebSocketDisconnect, RuntimeError, OSError):
                return

        tasks: set[asyncio.Task[Any]] = set()
        try:
            await websocket.accept()
            await _send_json(_snapshot_frame())
            tasks.add(asyncio.create_task(_sender(), name=f"ha-ws-{scope}-send"))
            tasks.add(asyncio.create_task(_receiver(), name=f"ha-ws-{scope}-recv"))
            if shutdown_event is not None:
                tasks.add(asyncio.create_task(shutdown_event.wait(), name=f"ha-ws-{scope}-stop"))

            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if shutdown_event is not None and shutdown_event.is_set():
                await _close_quietly(1001, "Server shutting down")
            for task in done:
                if not task.cancelled():
                    exc = task.exception()
                    if exc is not None and not isinstance(exc, (WebSocketDisconnect, RuntimeError, OSError)):
                        raise exc
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            hw.hub.unsubscribe(queue)
            active_ws = max(0, active_ws - 1)


    _spec_clients: dict[WebSocket, float] = {}
    _spec_task: asyncio.Task[Any] | None = None

    async def _spectrum_broadcaster() -> None:
        import os
        import time
        import logging
        import httpx
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)

        beatbox_url = (
            getattr(settings, "beatbox_url", None)
            or os.environ.get("BEATBOX_URL", "http://10.1.1.161:8090")
        ).rstrip("/")
        last_sent: dict[WebSocket, float] = {}
        async with httpx.AsyncClient(timeout=0.35) as client:
            while _spec_clients:
                if shutdown_event is not None and shutdown_event.is_set():
                    break
                t0 = time.monotonic()
                try:
                    resp = await client.get(f"{beatbox_url}/spectrum")
                    frame = {"ok": True, "spectrum": resp.json()}
                except Exception as exc:
                    frame = {
                        "ok": False,
                        "spectrum": {"running": False, "offline": True, "last_error": str(exc)},
                    }

                now = time.monotonic()
                due = [
                    ws for ws, interval_s in list(_spec_clients.items())
                    if (now - last_sent.get(ws, 0.0)) >= (interval_s * 0.85)
                ]
                if due:
                    async def _push(sock: WebSocket) -> WebSocket | None:
                        try:
                            await asyncio.wait_for(sock.send_json(frame), timeout=0.25)
                            last_sent[sock] = now
                            return None
                        except Exception:
                            return sock

                    results = await asyncio.gather(*(_push(s) for s in due))
                    for sock in results:
                        if sock is not None:
                            _spec_clients.pop(sock, None)
                            last_sent.pop(sock, None)

                elapsed = time.monotonic() - t0
                await asyncio.sleep(max(0.01, 0.04 - elapsed))

    @router.websocket("/ws/spectrum")
    async def spectrum_stream(websocket: WebSocket):
        nonlocal _spec_task
        if shutdown_event is not None and shutdown_event.is_set():
            await websocket.close(code=1001)
            return

        raw_peer = _normalize_ip(peer_ip(websocket))
        if not _is_origin_allowed(websocket, scope, settings, raw_peer):
            await websocket.close(code=4403)
            return

        raw_token = websocket.cookies.get(session_cookie)
        if not raw_token:
            await websocket.close(code=4401)
            return

        try:
            req_ms = int(websocket.query_params.get("interval", "40"))
        except ValueError:
            req_ms = 40
        interval_s = max(0.04, min(0.5, req_ms / 1000.0))

        await websocket.accept()
        _spec_clients[websocket] = interval_s
        if _spec_task is None or _spec_task.done():
            _spec_task = asyncio.create_task(_spectrum_broadcaster(), name=f"ha-ws-{scope}-spectrum")

        try:
            while True:
                await websocket.receive_text()
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass
        finally:
            _spec_clients.pop(websocket, None)

    return router

