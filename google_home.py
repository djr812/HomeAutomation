"""Google Home Cloud-to-Cloud OAuth2 linking and Smart Home fulfillment."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import time
from typing import Any, Callable
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

log = logging.getLogger("ha.google_home")

ACCESS_TOKEN_TTL_SECONDS = 3600
AUTH_CODE_TTL_SECONDS = 300
ALLOWED_REDIRECT_PREFIXES = (
    "https://oauth-redirect.googleusercontent.com/r/",
    "https://oauth-redirect-sandbox.googleusercontent.com/r/",
)


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(val: str) -> bytes:
    pad = "=" * (-len(val) % 4)
    return base64.urlsafe_b64decode((val + pad).encode("ascii"))


def _sign_token(payload: dict[str, Any], secret: str) -> str:
    body = _b64u_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _b64u_encode(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def _verify_token(token: str, secret: str, *, expected_type: str) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    try:
        body, sig = token.split(".", 1)
        expected_sig = _b64u_encode(
            hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(sig, expected_sig):
            return None
        payload = json.loads(_b64u_decode(body).decode("utf-8"))
        if payload.get("typ") != expected_type:
            return None
        exp = payload.get("exp")
        if exp is not None and time.time() > float(exp):
            return None
        return payload
    except Exception:
        return None


def _is_valid_redirect_uri(uri: str) -> bool:
    return any(uri.startswith(prefix) for prefix in ALLOWED_REDIRECT_PREFIXES)


def _extract_client_creds(request: Request, form_data: dict[str, str]) -> tuple[str, str]:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(auth[6:].strip()).decode("utf-8")
            cid, csec = decoded.split(":", 1)
            return cid, csec
        except Exception:
            pass
    return form_data.get("client_id", ""), form_data.get("client_secret", "")


def build_google_home_router(
    *,
    scope: str,
    db: Any,
    scenes: Any,
    current_user: Callable[[Request], dict[str, Any] | None],
    client_ip: Callable[[Request], str],
) -> APIRouter:
    router = APIRouter()

    client_id = (os.getenv("GOOGLE_HOME_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("GOOGLE_HOME_CLIENT_SECRET") or "").strip()
    signing_secret = (os.getenv("HA_SECRET_KEY") or client_secret or "ha-fallback").strip()

    def _check_configured() -> JSONResponse | None:
        if not client_id or not client_secret:
            return JSONResponse(
                {"error": "server_error", "error_description": "Google Home OAuth not configured."},
                status_code=503,
            )
        return None

    @router.get("/oauth/authorize")
    async def oauth_authorize_get(request: Request):
        cfg_err = _check_configured()
        if cfg_err is not None:
            return cfg_err

        q = request.query_params
        req_cid = q.get("client_id", "")
        redirect_uri = q.get("redirect_uri", "")
        state = q.get("state", "")
        response_type = q.get("response_type", "")

        if response_type != "code":
            return HTMLResponse("<h3>Unsupported response_type (expected code).</h3>", status_code=400)
        if not hmac.compare_digest(req_cid, client_id):
            return HTMLResponse("<h3>Invalid client_id.</h3>", status_code=400)
        if not _is_valid_redirect_uri(redirect_uri):
            return HTMLResponse("<h3>Invalid redirect_uri.</h3>", status_code=400)

        user = current_user(request)
        if user is None:
            next_url = "/oauth/authorize?" + urlencode(dict(q))
            return RedirectResponse(url="/login?" + urlencode({"next": next_url}), status_code=303)

        username = html.escape(str(user.get("username") or "user"))
        page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Link Google Home — Casa Rogers</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #0b1220; color: #e2e8f0; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; padding: 1rem; }}
    .box {{ max-width: 420px; width: 100%; background: #111c30; border: 1px solid rgba(148,163,184,0.22); border-radius: 14px; padding: 1.5rem; box-shadow: 0 12px 32px rgba(0,0,0,0.45); }}
    h1 {{ margin: 0 0 0.5rem; font-size: 1.3rem; }}
    p {{ color: #94a3b8; line-height: 1.5; font-size: 0.95rem; }}
    .btns {{ display: flex; gap: 0.75rem; margin-top: 1.25rem; }}
    button {{ flex: 1; padding: 0.75rem 1rem; border-radius: 10px; border: 0; font-size: 1rem; font-weight: 600; cursor: pointer; }}
    .primary {{ background: #3b82f6; color: #fff; }}
    .ghost {{ background: rgba(148,163,184,0.16); color: #e2e8f0; }}
  </style>
</head>
<body>
  <div class="box">
    <h1>Link Google Home</h1>
    <p>Signed in as <strong>{username}</strong>. Allow Google Home to view and activate your Casa Rogers lighting scenes?</p>
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="client_id" value="{html.escape(req_cid)}" />
      <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}" />
      <input type="hidden" name="state" value="{html.escape(state)}" />
      <div class="btns">
        <button type="submit" name="decision" value="approve" class="primary">Authorize</button>
        <button type="submit" name="decision" value="deny" class="ghost">Cancel</button>
      </div>
    </form>
  </div>
</body>
</html>"""
        return HTMLResponse(page)

    @router.post("/oauth/authorize")
    async def oauth_authorize_post(request: Request):
        cfg_err = _check_configured()
        if cfg_err is not None:
            return cfg_err

        user = current_user(request)
        if user is None:
            return HTMLResponse("<h3>Session expired. Please restart linking from Google Home.</h3>", status_code=401)

        form = await request.form()
        req_cid = str(form.get("client_id") or "")
        redirect_uri = str(form.get("redirect_uri") or "")
        state = str(form.get("state") or "")
        decision = str(form.get("decision") or "")

        if not hmac.compare_digest(req_cid, client_id) or not _is_valid_redirect_uri(redirect_uri):
            return HTMLResponse("<h3>Invalid OAuth request.</h3>", status_code=400)

        sep = "&" if "?" in redirect_uri else "?"
        if decision != "approve":
            return RedirectResponse(
                url=f"{redirect_uri}{sep}{urlencode({'error': 'access_denied', 'state': state})}",
                status_code=302,
            )

        code = _sign_token(
            {
                "typ": "code",
                "sub": str(user.get("username") or "dave"),
                "cid": client_id,
                "jti": secrets.token_hex(8),
                "exp": int(time.time()) + AUTH_CODE_TTL_SECONDS,
            },
            signing_secret,
        )
        db.log_event(str(user.get("username") or "dave"), scope, "google_home.oauth_authorize", client_ip=client_ip(request))
        return RedirectResponse(
            url=f"{redirect_uri}{sep}{urlencode({'code': code, 'state': state})}",
            status_code=302,
        )

    @router.post("/oauth/token")
    async def oauth_token(request: Request):
        cfg_err = _check_configured()
        if cfg_err is not None:
            return cfg_err

        content_type = (request.headers.get("content-type") or "").lower()
        if "application/json" in content_type:
            raw = await request.json()
            data = {str(k): str(v) for k, v in (raw or {}).items()}
        else:
            form = await request.form()
            data = {str(k): str(v) for k, v in form.items()}

        req_cid, req_csec = _extract_client_creds(request, data)
        if not (hmac.compare_digest(req_cid, client_id) and hmac.compare_digest(req_csec, client_secret)):
            return JSONResponse({"error": "invalid_client"}, status_code=401)

        grant_type = data.get("grant_type", "")
        if grant_type == "authorization_code":
            payload = _verify_token(data.get("code", ""), signing_secret, expected_type="code")
            if payload is None:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            sub = str(payload.get("sub") or "dave")
            access_token = _sign_token(
                {"typ": "access", "sub": sub, "exp": int(time.time()) + ACCESS_TOKEN_TTL_SECONDS},
                signing_secret,
            )
            refresh_token = _sign_token(
                {"typ": "refresh", "sub": sub, "jti": secrets.token_hex(12)},
                signing_secret,
            )
            db.log_event(sub, scope, "google_home.oauth_token", detail="grant=authorization_code", client_ip=client_ip(request))
            return JSONResponse(
                {
                    "token_type": "Bearer",
                    "access_token": access_token,
                    "refresh_token": refresh_token,
                    "expires_in": ACCESS_TOKEN_TTL_SECONDS,
                }
            )

        if grant_type == "refresh_token":
            payload = _verify_token(data.get("refresh_token", ""), signing_secret, expected_type="refresh")
            if payload is None:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            sub = str(payload.get("sub") or "dave")
            access_token = _sign_token(
                {"typ": "access", "sub": sub, "exp": int(time.time()) + ACCESS_TOKEN_TTL_SECONDS},
                signing_secret,
            )
            return JSONResponse(
                {
                    "token_type": "Bearer",
                    "access_token": access_token,
                    "expires_in": ACCESS_TOKEN_TTL_SECONDS,
                }
            )

        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)


    @router.post("/api/google-home/fulfillment")
    async def google_home_fulfillment(request: Request):
        cfg_err = _check_configured()
        if cfg_err is not None:
            return cfg_err

        auth = request.headers.get("authorization") or ""
        if not auth.lower().startswith("bearer "):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        token = auth[7:].strip()
        token_payload = _verify_token(token, signing_secret, expected_type="access")
        if token_payload is None:
            return JSONResponse({"error": "invalid_token"}, status_code=401)

        sub = str(token_payload.get("sub") or "dave")
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "invalid_json"}, status_code=400)

        request_id = str(body.get("requestId") or "")
        inputs = body.get("inputs") or []
        if not inputs or not isinstance(inputs, list):
            return JSONResponse({"requestId": request_id, "payload": {"errorCode": "protocolError"}})

        first = inputs[0] if isinstance(inputs[0], dict) else {}
        intent = str(first.get("intent") or "")

        if intent == "action.devices.SYNC":
            scene_list = (scenes.get_state() or {}).get("scenes") or []
            devices = []
            for s in scene_list:
                slug = str(s.get("slug") or "").strip()
                label = str(s.get("label") or slug).strip()
                if not slug:
                    continue
                devices.append(
                    {
                        "id": f"scene:{slug}",
                        "type": "action.devices.types.SCENE",
                        "traits": ["action.devices.traits.Scene"],
                        "name": {
                            "defaultNames": [label],
                            "name": label,
                            "nicknames": [label],
                        },
                        "willReportState": False,
                        "attributes": {"sceneReversible": False},
                        "deviceInfo": {
                            "manufacturer": "Casa Rogers",
                            "model": "HA Scene",
                            "hwVersion": "1.0",
                            "swVersion": "1.0",
                        },
                    }
                )
            db.log_event(sub, scope, "google_home.sync", detail=f"scenes={len(devices)}", client_ip=client_ip(request))
            return JSONResponse(
                {
                    "requestId": request_id,
                    "payload": {
                        "agentUserId": f"ha-{sub}",
                        "devices": devices,
                    },
                }
            )

        if intent == "action.devices.EXECUTE":
            commands = (first.get("payload") or {}).get("commands") or []
            results = []
            for cmd in commands:
                cmd_devices = cmd.get("devices") or []
                executions = cmd.get("execution") or []
                for ex in executions:
                    if ex.get("command") != "action.devices.commands.ActivateScene":
                        continue
                    for dev in cmd_devices:
                        dev_id = str(dev.get("id") or "")
                        slug = dev_id.split("scene:", 1)[1] if dev_id.startswith("scene:") else dev_id
                        try:
                            await scenes.activate_scene(slug, source="google_home")
                            db.log_event(sub, scope, "google_home.execute", target=slug, client_ip=client_ip(request))
                            results.append({"ids": [dev_id], "status": "SUCCESS"})
                        except ValueError:
                            results.append({"ids": [dev_id], "status": "ERROR", "errorCode": "deviceNotFound"})
                        except Exception as exc:
                            log.warning("Google Home execute failed for %s: %s", slug, exc)
                            results.append({"ids": [dev_id], "status": "ERROR", "errorCode": "hardError"})
            return JSONResponse({"requestId": request_id, "payload": {"commands": results}})

        if intent == "action.devices.QUERY":
            q_devices = (first.get("payload") or {}).get("devices") or []
            dev_states = {str(d.get("id") or ""): {"online": True} for d in q_devices if d.get("id")}
            return JSONResponse({"requestId": request_id, "payload": {"devices": dev_states}})

        if intent == "action.devices.DISCONNECT":
            db.log_event(sub, scope, "google_home.disconnect", client_ip=client_ip(request))
            return JSONResponse({})

        return JSONResponse({"requestId": request_id, "payload": {"errorCode": "notSupported"}})

    return router

