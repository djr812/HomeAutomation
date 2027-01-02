"""Authenticated, CSRF-protected /api JSON router for HA devices, scenes, and effects."""

from __future__ import annotations

from dtv_epg import get_brisbane_now_playing

import asyncio
import json
import time
import math
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from auth import AuthDB
from drivers.manager import HardwareManager
from effects import LightningChaser
from scenes import SceneEngine

MAX_BODY_BYTES = 16_384


def build_full_state(
    hw: HardwareManager,
    chaser: LightningChaser,
    scenes: SceneEngine,
) -> dict[str, Any]:
    """Assemble the sanitized state snapshot shared by GET /api/state and /ws."""
    return {
        **hw.get_state(),
        "lightning": chaser.get_state(),
        "scenes": scenes.get_state(),
    }


def _err(message: str, status_code: int, **extra: Any) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message, **extra}, status_code=status_code)


def _fmt_detail(pairs: dict[str, Any]) -> str:
    parts: list[str] = []
    for key, val in pairs.items():
        if val is None or val == "":
            continue
        if isinstance(val, list):
            text = ",".join(str(v) for v in val)
        else:
            text = str(val)
        parts.append(f"{key}={text}")
    joined = " ".join(parts)
    return joined if len(joined) <= 220 else f"{joined[:217]}..."


async def _read_json(
    request: Request,
    *,
    allowed: set[str],
    allow_empty: bool = False,
) -> dict[str, Any]:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise ValueError("Request body is too large.")
    if not raw.strip():
        if allow_empty:
            return {}
        raise ValueError("JSON request body is required.")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid JSON request body.") from exc
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object.")
    unknown = sorted(set(data.keys()) - allowed)
    if unknown:
        raise ValueError(f"Unknown field(s): {', '.join(unknown)}.")
    return data


def _req_bool(data: dict[str, Any], key: str) -> bool:
    if key not in data or not isinstance(data[key], bool):
        raise ValueError(f"'{key}' is required and must be a boolean.")
    return data[key]


def _opt_bool(data: dict[str, Any], key: str, default: bool | None = None) -> bool | None:
    if key not in data or data[key] is None:
        return default
    if not isinstance(data[key], bool):
        raise ValueError(f"'{key}' must be a boolean.")
    return data[key]


def _req_int(data: dict[str, Any], key: str) -> int:
    val = data.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"'{key}' is required and must be an integer.")
    return val


def _opt_int(data: dict[str, Any], key: str) -> int | None:
    if key not in data or data[key] is None:
        return None
    val = data[key]
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"'{key}' must be an integer.")
    return val


def _opt_num(data: dict[str, Any], key: str) -> int | float | None:
    if key not in data or data[key] is None:
        return None
    val = data[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"'{key}' must be a number.")
    if math.isnan(val) or math.isinf(val):
        raise ValueError(f"'{key}' must be finite.")
    return val


def _opt_str(data: dict[str, Any], key: str) -> str | None:
    if key not in data or data[key] is None:
        return None
    val = data[key]
    if not isinstance(val, str):
        raise ValueError(f"'{key}' must be a string.")
    return val


def _req_str(data: dict[str, Any], key: str) -> str:
    val = _opt_str(data, key)
    if val is None or not val.strip():
        raise ValueError(f"'{key}' is required and must be a non-empty string.")
    return val.strip()


def _opt_slots(data: dict[str, Any], valid_slots: list[int]) -> list[int] | None:
    if "slots" not in data or data["slots"] is None:
        return None
    raw = data["slots"]
    if not isinstance(raw, list) or not raw:
        raise ValueError("'slots' must be a non-empty list of bulb slot numbers.")
    parsed: list[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError("'slots' entries must be integers.")
        parsed.append(item)
    valid_set = set(valid_slots)
    unknown = [s for s in parsed if s not in valid_set]
    if unknown:
        raise ValueError(f"Unknown bar light slot(s): {unknown}.")
    return parsed


def build_api_router(
    *,
    scope: str,
    db: AuthDB,
    hw: HardwareManager,
    chaser: LightningChaser,
    scenes: SceneEngine,
    current_user: Callable[[Request], dict[str, Any] | None],
    client_ip: Callable[[Request], str],
    check_csrf: Callable[[Request, str], bool],
) -> APIRouter:
    """Create the scoped /api APIRouter bound to app.py's shared helpers."""
    router = APIRouter(prefix="/api")

    def _require_auth(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        user = current_user(request)
        if not user:
            return None, _err("Authentication required.", 401)
        return user, None

    def _require_write(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        user, err = _require_auth(request)
        if err is not None:
            return None, err
        token = request.headers.get("x-csrf-token", "")
        if not check_csrf(request, token):
            return None, _err("Invalid or expired CSRF token. Refresh the page and try again.", 403)
        return user, None

    def _audit(
        user: dict[str, Any],
        request: Request,
        action: str,
        target: str | None = None,
        detail: str | None = None,
    ) -> None:
        try:
            u = user[0] if isinstance(user, (tuple, list)) and user else user
            actor = u["username"] if isinstance(u, dict) else str(u)
            db.log_event(
                actor,
                scope,
                action,
                target=target,
                detail=detail or None,
                client_ip=client_ip(request),
            )
        except Exception as exc:
            print(f"AUDIT_LOG_ERROR action={action} target={target}: {exc}", flush=True)

    def _user_summary(user: dict[str, Any]) -> dict[str, Any]:
        return {
            "username": user["username"],
            "display_name": user["display_name"],
            "role": user["role"],
            "is_local_only": bool(user["is_local_only"]),
        }

    def _bar_response(errs: dict[int, str], cancelled_sweep: bool = False) -> JSONResponse:
        str_errs = {str(k): v for k, v in errs.items()}
        payload: dict[str, Any] = {
            "ok": not str_errs,
            "errors": str_errs,
            "cancelled_sweep": cancelled_sweep,
            "bar_lights": hw.bar_lights.get_state(),
        }
        if str_errs:
            payload["error"] = f"{len(str_errs)} bulb(s) failed to respond."
            return JSONResponse(payload, status_code=502)
        return JSONResponse(payload)

    def _pool_table_response(errs: dict[int, str]) -> JSONResponse:
        str_errs = {str(k): v for k, v in errs.items()}
        payload: dict[str, Any] = {
            "ok": not str_errs,
            "errors": str_errs,
            "pool_table_lights": hw.pool_table_lights.get_state(),
        }
        if str_errs:
            payload["error"] = f"{len(str_errs)} pool table bulb(s) failed to respond."
            return JSONResponse(payload, status_code=502)
        return JSONResponse(payload)

    def _pool_table_valid_slots() -> list[int]:
        raw = hw.pool_table_lights.slot_numbers
        return raw() if callable(raw) else list(raw)

    # --- Combined state & refresh ---

    @router.get("/state")
    async def api_state(request: Request):
        user, err = _require_auth(request)
        if err is not None:
            return err
        assert user is not None
        return {
            "ok": True,
            "scope": scope,
            "user": _user_summary(user),
            **build_full_state(hw, chaser, scenes),
        }

    @router.post("/refresh")
    async def api_refresh(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"force_reconnect"}, allow_empty=True)
            force_reconnect = bool(_opt_bool(data, "force_reconnect", default=False))
            await hw.refresh_all(force_reconnect=force_reconnect)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        _audit(user, request, "system.refresh", target="all", detail=_fmt_detail({"force": force_reconnect}))
        return {"ok": True, **build_full_state(hw, chaser, scenes)}

    # --- Bar downlights ---

    @router.get("/bar-lights")
    async def api_bar_get(request: Request):
        _, err = _require_auth(request)
        if err is not None:
            return err
        return {"ok": True, "bar_lights": hw.bar_lights.get_state()}

    async def _stop_bar_animations() -> bool:
        cancelled_sweep = await asyncio.to_thread(chaser.cancel, wait=True, timeout=5.0)
        effect_res = await scenes.stop_effect(restore=False, drain=True, timeout=5.0, reason="manual_override")
        return bool(cancelled_sweep or effect_res.get("stopped"))

    @router.post("/bar-lights/power")
    async def api_bar_power(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"on", "slots"})
            on = _req_bool(data, "on")
            slots = _opt_slots(data, hw.bar_lights.slot_numbers)
            cancelled = await _stop_bar_animations()
            errs = await asyncio.to_thread(hw.bar_lights.set_power, on, slots)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        scenes.clear_active_scene(clear_darts=(slots is None and not on))
        target = "all" if slots is None else ",".join(str(s) for s in slots)
        _audit(user, request, "bar.power", target=target, detail=_fmt_detail({"on": on, "err_count": len(errs) or None}))
        return _bar_response(errs, cancelled_sweep=cancelled)

    @router.post("/bar-lights/white")
    async def api_bar_white(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"brightness", "colour_temp", "slots", "turn_on"})
            brightness = _req_int(data, "brightness")
            colour_temp = _req_int(data, "colour_temp")
            slots = _opt_slots(data, hw.bar_lights.slot_numbers)
            turn_on = bool(_opt_bool(data, "turn_on", default=True))
            cancelled = await _stop_bar_animations()
            errs = await asyncio.to_thread(
                hw.bar_lights.set_white, brightness, colour_temp, slots=slots, turn_on=turn_on
            )
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        scenes.clear_active_scene(clear_darts=False)
        target = "all" if slots is None else ",".join(str(s) for s in slots)
        _audit(
            user,
            request,
            "bar.white",
            target=target,
            detail=_fmt_detail({"bri": brightness, "ct": colour_temp, "err_count": len(errs) or None}),
        )
        return _bar_response(errs, cancelled_sweep=cancelled)

    @router.post("/bar-lights/colour")
    async def api_bar_colour(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"hue", "sat", "val", "slots", "turn_on"})
            hue = _req_int(data, "hue")
            sat = _req_int(data, "sat")
            val = _req_int(data, "val")
            slots = _opt_slots(data, hw.bar_lights.slot_numbers)
            turn_on = bool(_opt_bool(data, "turn_on", default=True))
            cancelled = await _stop_bar_animations()
            errs = await asyncio.to_thread(
                hw.bar_lights.set_colour, hue, sat, val, slots=slots, turn_on=turn_on
            )
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        scenes.clear_active_scene(clear_darts=False)
        target = "all" if slots is None else ",".join(str(s) for s in slots)
        _audit(
            user,
            request,
            "bar.colour",
            target=target,
            detail=_fmt_detail({"h": hue, "s": sat, "v": val, "err_count": len(errs) or None}),
        )
        return _bar_response(errs, cancelled_sweep=cancelled)

    @router.post("/bar-lights/brightness")
    async def api_bar_brightness(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"brightness", "slots"})
            brightness = _req_int(data, "brightness")
            slots = _opt_slots(data, hw.bar_lights.slot_numbers)
            cancelled = await _stop_bar_animations()
            errs = await asyncio.to_thread(hw.bar_lights.set_brightness, brightness, slots=slots)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        scenes.clear_active_scene(clear_darts=False)
        target = "all" if slots is None else ",".join(str(s) for s in slots)
        _audit(
            user,
            request,
            "bar.brightness",
            target=target,
            detail=_fmt_detail({"bri": brightness, "err_count": len(errs) or None}),
        )
        return _bar_response(errs, cancelled_sweep=cancelled)

    @router.post("/bar-lights/refresh")
    async def api_bar_refresh(request: Request):
        _, err = _require_write(request)
        if err is not None:
            return err
        try:
            data = await _read_json(request, allowed={"force_reconnect"}, allow_empty=True)
            force_reconnect = bool(_opt_bool(data, "force_reconnect", default=False))
            state = await asyncio.to_thread(hw.bar_lights.refresh_all, force_reconnect)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        return {"ok": True, "bar_lights": state}

    # --- Pool table lights ---

    @router.get("/pool-table-lights")
    async def api_pool_table_get(request: Request):
        _, err = _require_auth(request)
        if err is not None:
            return err
        return {"ok": True, "pool_table_lights": hw.pool_table_lights.get_state()}

    @router.post("/pool-table-lights/power")
    async def api_pool_table_power(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"on", "slots"})
            on = _req_bool(data, "on")
            slots = _opt_slots(data, _pool_table_valid_slots())
            errs = await asyncio.to_thread(hw.pool_table_lights.set_power, on, slots)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        scenes.clear_active_scene(clear_darts=False)
        target = "all" if slots is None else ",".join(str(s) for s in slots)
        _audit(user, request, "pool_table.power", target=target, detail=_fmt_detail({"on": on, "err_count": len(errs) or None}))
        return _pool_table_response(errs)

    @router.post("/pool-table-lights/white")
    async def api_pool_table_white(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"brightness", "colour_temp", "slots", "turn_on"})
            brightness = _opt_int(data, "brightness")
            colour_temp = _opt_int(data, "colour_temp")
            if brightness is None and colour_temp is None:
                raise ValueError("At least one of 'brightness' or 'colour_temp' is required.")
            slots = _opt_slots(data, _pool_table_valid_slots())
            turn_on = bool(_opt_bool(data, "turn_on", default=True))
            errs = await asyncio.to_thread(
                hw.pool_table_lights.set_white,
                brightness=brightness,
                temp=colour_temp,
                on=turn_on,
                slots=slots,
            )
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        scenes.clear_active_scene(clear_darts=False)
        target = "all" if slots is None else ",".join(str(s) for s in slots)
        _audit(
            user,
            request,
            "pool_table.white",
            target=target,
            detail=_fmt_detail({"bri": brightness, "ct": colour_temp, "err_count": len(errs) or None}),
        )
        return _pool_table_response(errs)

    @router.post("/pool-table-lights/brightness")
    async def api_pool_table_brightness(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"brightness", "slots"})
            brightness = _req_int(data, "brightness")
            slots = _opt_slots(data, _pool_table_valid_slots())
            errs = await asyncio.to_thread(hw.pool_table_lights.set_brightness, brightness, slots=slots)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        scenes.clear_active_scene(clear_darts=False)
        target = "all" if slots is None else ",".join(str(s) for s in slots)
        _audit(
            user,
            request,
            "pool_table.brightness",
            target=target,
            detail=_fmt_detail({"bri": brightness, "err_count": len(errs) or None}),
        )
        return _pool_table_response(errs)

    @router.post("/pool-table-lights/temp")
    async def api_pool_table_temp(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"colour_temp", "slots"})
            colour_temp = _req_int(data, "colour_temp")
            slots = _opt_slots(data, _pool_table_valid_slots())
            errs = await asyncio.to_thread(hw.pool_table_lights.set_temp, colour_temp, slots=slots)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        scenes.clear_active_scene(clear_darts=False)
        target = "all" if slots is None else ",".join(str(s) for s in slots)
        _audit(
            user,
            request,
            "pool_table.temp",
            target=target,
            detail=_fmt_detail({"ct": colour_temp, "err_count": len(errs) or None}),
        )
        return _pool_table_response(errs)

    @router.post("/pool-table-lights/refresh")
    async def api_pool_table_refresh(request: Request):
        _, err = _require_write(request)
        if err is not None:
            return err
        try:
            data = await _read_json(request, allowed={"force_reconnect"}, allow_empty=True)
            force_reconnect = bool(_opt_bool(data, "force_reconnect", default=False))
            state = await asyncio.to_thread(hw.pool_table_lights.refresh_all, force_reconnect)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        return {"ok": True, "pool_table_lights": state}

    # --- Smart plugs (static paths first before {slug}) ---

    @router.get("/plugs")
    async def api_plugs_get(request: Request):
        _, err = _require_auth(request)
        if err is not None:
            return err
        return {"ok": True, "plugs": hw.plugs.get_state()}

    @router.post("/plugs/all-off")
    async def api_plugs_all_off(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            res = await asyncio.to_thread(hw.plugs.all_off)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        ok = not res["errors"]
        _audit(
            user,
            request,
            "plug.all_off",
            target="all",
            detail=_fmt_detail(
                {
                    "updated": res["updated"] or None,
                    "skipped": res["skipped_locked"] or None,
                    "err_count": len(res["errors"]) or None,
                }
            ),
        )
        body = {"ok": ok, **res, "plugs": hw.plugs.get_state()}
        if not ok:
            body["error"] = f"{len(res['errors'])} plug(s) failed to turn off."
            return JSONResponse(body, status_code=502)
        return body

    @router.post("/plugs/seasonal")
    async def api_plugs_seasonal(request: Request):
        body = await request.json()
        in_use = bool(body.get("in_use", False))
        state = await asyncio.to_thread(hw.plugs.set_seasonal_in_use, in_use)
        return {"ok": True, "seasonal_in_use": state["seasonal_in_use"], "plugs": state}

    @router.post("/plugs/groups/{group}/power")
    async def api_plug_group_power(request: Request, group: str):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        clean_group = group.strip()
        if clean_group not in hw.plugs.get_state()["groups"]:
            return _err(f"Unknown plug group: {group!r}.", 404)
        try:
            data = await _read_json(request, allowed={"on"})
            on = _req_bool(data, "on")
            res = await asyncio.to_thread(hw.plugs.set_group_power, clean_group, on)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        ok = not res["errors"]
        _audit(
            user,
            request,
            "plug.group_power",
            target=clean_group,
            detail=_fmt_detail(
                {
                    "on": on,
                    "skipped": res["skipped_locked"] or None,
                    "err_count": len(res["errors"]) or None,
                }
            ),
        )
        body = {"ok": ok, "group": clean_group, **res, "plugs": hw.plugs.get_state()}
        if not ok:
            body["error"] = f"{len(res['errors'])} plug(s) failed to respond."
            return JSONResponse(body, status_code=502)
        return body

    @router.post("/plugs/{slug}/power")
    async def api_plug_power(request: Request, slug: str):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        clean = slug.strip()
        if clean not in hw.plugs.slugs:
            return _err(f"Unknown or disabled plug: {slug!r}.", 404)
        try:
            data = await _read_json(request, allowed={"on"})
            on = _req_bool(data, "on")
            hw_err = await asyncio.to_thread(hw.plugs.set_power, clean, on)
        except PermissionError as exc:
            _audit(user, request, "plug.locked_denied", target=clean, detail="action=power")
            return _err(str(exc), 403)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        _audit(user, request, "plug.power", target=clean, detail=_fmt_detail({"on": on, "err": hw_err}))
        payload = {"ok": hw_err is None, "plug": hw.plugs.get_plug(clean), "plugs": hw.plugs.get_state()}
        if hw_err:
            return JSONResponse({**payload, "error": hw_err}, status_code=502)
        return payload

    @router.post("/plugs/{slug}/toggle")
    async def api_plug_toggle(request: Request, slug: str):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        clean = slug.strip()
        if clean not in hw.plugs.slugs:
            return _err(f"Unknown or disabled plug: {slug!r}.", 404)
        try:
            target_on, hw_err = await asyncio.to_thread(hw.plugs.toggle, clean)
        except PermissionError as exc:
            _audit(user, request, "plug.locked_denied", target=clean, detail="action=toggle")
            return _err(str(exc), 403)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        _audit(user, request, "plug.toggle", target=clean, detail=_fmt_detail({"on": target_on, "err": hw_err}))
        payload = {
            "ok": hw_err is None,
            "on": target_on,
            "plug": hw.plugs.get_plug(clean),
            "plugs": hw.plugs.get_state(),
        }
        if hw_err:
            return JSONResponse({**payload, "error": hw_err}, status_code=502)
        return payload

    @router.post("/plugs/{slug}/countdown")
    async def api_plug_countdown(request: Request, slug: str):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        clean = slug.strip()
        if clean not in hw.plugs.slugs:
            return _err(f"Unknown or disabled plug: {slug!r}.", 404)
        try:
            data = await _read_json(request, allowed={"seconds"})
            seconds = _req_int(data, "seconds")
            hw_err = await asyncio.to_thread(hw.plugs.set_countdown, clean, seconds)
        except PermissionError as exc:
            _audit(user, request, "plug.locked_denied", target=clean, detail="action=countdown")
            return _err(str(exc), 403)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        _audit(user, request, "plug.countdown", target=clean, detail=_fmt_detail({"seconds": seconds, "err": hw_err}))
        payload = {"ok": hw_err is None, "plug": hw.plugs.get_plug(clean), "plugs": hw.plugs.get_state()}
        if hw_err:
            return JSONResponse({**payload, "error": hw_err}, status_code=502)
        return payload

    @router.post("/plugs/{slug}/relay-status")
    async def api_plug_relay_status(request: Request, slug: str):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        clean = slug.strip()
        if clean not in hw.plugs.slugs:
            return _err(f"Unknown or disabled plug: {slug!r}.", 404)
        try:
            data = await _read_json(request, allowed={"mode"})
            mode = _req_str(data, "mode")
            hw_err = await asyncio.to_thread(hw.plugs.set_relay_status, clean, mode)
        except PermissionError as exc:
            _audit(user, request, "plug.locked_denied", target=clean, detail="action=relay_status")
            return _err(str(exc), 403)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        _audit(user, request, "plug.relay_status", target=clean, detail=_fmt_detail({"mode": mode, "err": hw_err}))
        payload = {"ok": hw_err is None, "plug": hw.plugs.get_plug(clean), "plugs": hw.plugs.get_state()}
        if hw_err:
            return JSONResponse({**payload, "error": hw_err}, status_code=502)
        return payload

    @router.post("/plugs/{slug}/refresh")
    async def api_plug_refresh(request: Request, slug: str):
        _, err = _require_write(request)
        if err is not None:
            return err
        clean = slug.strip()
        if clean not in hw.plugs.slugs:
            return _err(f"Unknown or disabled plug: {slug!r}.", 404)
        try:
            plug = await asyncio.to_thread(hw.plugs.refresh_one, clean)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        return {"ok": True, "plug": plug, "plugs": hw.plugs.get_state()}

    # --- Living/Media Room A/C ---

    @router.get("/aircon")
    async def api_ac_get(request: Request):
        _, err = _require_auth(request)
        if err is not None:
            return err
        return {"ok": True, "aircon": hw.aircon.get_state()}

    @router.post("/aircon")
    async def api_ac_update(request: Request):
        if getattr(hw, "media_autoclimate", None):
            hw.media_autoclimate.notify_manual_override("aircon")
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        allowed = {"power", "mode", "setpoint", "fan_speed", "power_saving", "vertical_vane", "horizontal_vane"}
        try:
            data = await _read_json(request, allowed=allowed)
            kwargs: dict[str, Any] = {
                "power": _opt_bool(data, "power"),
                "mode": _opt_str(data, "mode"),
                "setpoint": _opt_num(data, "setpoint"),
                "fan_speed": _opt_str(data, "fan_speed"),
                "power_saving": _opt_bool(data, "power_saving"),
                "vertical_vane": _opt_str(data, "vertical_vane"),
                "horizontal_vane": _opt_str(data, "horizontal_vane"),
            }
            supplied = {k: v for k, v in kwargs.items() if v is not None}
            if not supplied:
                raise ValueError("Provide at least one A/C setting to update.")
            hw_err = await hw.aircon.apply_state(**supplied)
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)

        cancelled_preset: str | None = None
        if hw_err is None and supplied.get("power") is False:
            c_res = await scenes.cancel_ac_preset(reason="manual_off")
            if c_res["cancelled"]:
                cancelled_preset = c_res["preset"]

        _audit(user, request, "ac.update", target="aircon", detail=_fmt_detail({**supplied, "err": hw_err}))
        payload: dict[str, Any] = {
            "ok": hw_err is None,
            "cancelled_preset": cancelled_preset,
            "aircon": hw.aircon.get_state(),
        }
        if cancelled_preset is not None:
            payload["scenes"] = scenes.get_state()
        if hw_err:
            return JSONResponse({**payload, "error": hw_err}, status_code=502)
        return payload

    @router.post("/aircon/refresh")
    async def api_ac_refresh(request: Request):
        _, err = _require_write(request)
        if err is not None:
            return err
        try:
            data = await _read_json(request, allowed={"force_reconnect"}, allow_empty=True)
            force_reconnect = bool(_opt_bool(data, "force_reconnect", default=False))
            state = await hw.aircon.refresh(force_reconnect=force_reconnect)
        except ValueError as exc:
            return _err(str(exc), 400)
        return {"ok": True, "aircon": state}

    @router.post("/aircon/presets/cancel")
    async def api_ac_preset_cancel(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        res = await scenes.cancel_ac_preset(reason="cancelled")
        if res["cancelled"]:
            _audit(user, request, "ac.preset_cancel", target=res["preset"])
        return {"ok": True, **res, "scenes": scenes.get_state()}

    @router.post("/aircon/presets/{slug}")
    async def api_ac_preset_start(request: Request, slug: str):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        clean = slug.strip().lower()
        if clean not in {p.lower() for p in scenes.preset_slugs}:
            return _err(f"Unknown A/C preset: {slug!r}.", 404)
        try:
            data = await _read_json(request, allowed={"duration_minutes"}, allow_empty=True)
            duration = _opt_num(data, "duration_minutes")
            res = await scenes.start_ac_preset(clean, duration_minutes=duration, source=scope)
        except ValueError as exc:
            return _err(str(exc), 400)
        _audit(
            user,
            request,
            "ac.preset_start",
            target=clean,
            detail=_fmt_detail({"minutes": duration, "scheduled": res.get("scheduled"), "err": res.get("error")}),
        )
        payload = {**res, "aircon": hw.aircon.get_state(), "scenes": scenes.get_state()}
        return JSONResponse(payload, status_code=200 if res.get("ok") else 502)

    # --- Scenes ---

    @router.get("/scenes")
    async def api_scenes_get(request: Request):
        _, err = _require_auth(request)
        if err is not None:
            return err
        return {"ok": True, "scenes": scenes.get_state()}

    @router.post("/scenes/stop")
    async def api_scene_stop(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        await _stop_beatbox_quietly()
        try:
            data = await _read_json(request, allowed={"restore"}, allow_empty=True)
            restore = bool(_opt_bool(data, "restore", default=True))
            res = await scenes.stop_effect(restore=restore, drain=True, timeout=5.0, reason="stopped")
        except ValueError as exc:
            return _err(str(exc), 400)
        if res.get("stopped"):
            _audit(
                user,
                request,
                "scene.stop",
                target=str(res.get("effect") or "bar_lights"),
                detail=_fmt_detail(
                    {
                        "restore": restore,
                        "restored": res.get("restored"),
                        "err_count": len(res.get("restore_errors") or {}) or None,
                    }
                ),
            )
        payload = {**res, "scenes": scenes.get_state()}
        if res.get("timed_out"):
            payload["error"] = "Timed out stopping the active bar lighting effect."
            return JSONResponse(payload, status_code=504)
        if res.get("restore_errors"):
            payload["error"] = "Stopped effect, but one or more bulbs failed to restore."
            return JSONResponse(payload, status_code=502)
        return payload

    @router.post("/scenes/speed")
    async def api_scene_speed(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"speed", "effect"})
            speed = _opt_str(data, "speed")
            if not speed:
                raise ValueError("'speed' is required (slow, med, or fast).")
            effect = _opt_str(data, "effect")
            res = scenes.set_effect_speed(speed, effect=effect)
        except ValueError as exc:
            return _err(str(exc), 400)
        if res.get("changed"):
            _audit(
                user,
                request,
                "scene.speed",
                target=str(res.get("effect") or "active"),
                detail=_fmt_detail({"speed": res.get("speed")}),
            )
        return {"ok": True, **res, "scenes": scenes.get_state()}

    CUSTOM_SCENE_FIELDS = {
        "label",
        "slug",
        "description",
        "category",
        "pinned",
        "mutes_lightning",
        "bar_mode",
        "brightness",
        "colour_temp",
        "bar_hue",
        "bar_sat",
        "bar_val",
        "pool_table_mode",
        "pool_table_brightness",
        "pool_table_temp",
        "plugs_on",
        "plugs_off",
        "bartv_action",
        "bartv_channel",
        "yamaha_action",
        "yamaha_zone",
    }

    @router.post("/scenes/custom/preview")
    async def api_scene_custom_preview(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed=CUSTOM_SCENE_FIELDS)
            res = await scenes.preview_custom_scene(data)
        except ValueError as exc:
            return _err(str(exc), 400)
        return {"ok": True, **res}

    @router.post("/scenes/custom")
    async def api_scene_custom_create(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed=CUSTOM_SCENE_FIELDS)
            created = scenes.create_custom_scene(data)
        except ValueError as exc:
            return _err(str(exc), 400)
        _audit(
            user,
            request,
            "scene.create",
            target=created["slug"],
            detail=_fmt_detail({"label": created["label"], "pinned": created["pinned"]}),
        )
        return {"ok": True, "scene": created, "scenes": scenes.get_state()}

    @router.put("/scenes/custom/{slug}")
    async def api_scene_custom_update(request: Request, slug: str):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed=CUSTOM_SCENE_FIELDS)
            updated = scenes.update_custom_scene(slug, data)
        except ValueError as exc:
            status = 404 if "Unknown scene" in str(exc) else 400
            return _err(str(exc), status)
        _audit(
            user,
            request,
            "scene.update",
            target=updated["slug"],
            detail=_fmt_detail({"label": updated["label"], "pinned": updated["pinned"]}),
        )
        return {"ok": True, "scene": updated, "scenes": scenes.get_state()}

    @router.delete("/scenes/custom/{slug}")
    async def api_scene_custom_delete(request: Request, slug: str):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            deleted = scenes.delete_custom_scene(slug)
        except ValueError as exc:
            status = 404 if "Unknown scene" in str(exc) else 400
            return _err(str(exc), status)
        _audit(
            user,
            request,
            "scene.delete",
            target=deleted["deleted"],
            detail=_fmt_detail({"label": deleted["label"]}),
        )
        return {"ok": True, **deleted, "scenes": scenes.get_state()}

    @router.post("/scenes/{slug}")
    async def api_scene_activate(request: Request, slug: str):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        await _stop_beatbox_quietly()
        clean = slug.strip().lower()
        if clean not in scenes.scene_slugs:
            return _err(f"Unknown scene: {slug!r}.", 404)
        allowed = {"include_aircon", "include_seasonal_plugs", "speed", "variant", "palette"}
        try:
            data = await _read_json(request, allowed=allowed, allow_empty=True)
            include_ac = bool(_opt_bool(data, "include_aircon", default=False))
            include_seasonal = bool(_opt_bool(data, "include_seasonal_plugs", default=False))
            speed = _opt_str(data, "speed")
            variant = _opt_str(data, "variant")
            palette = _opt_str(data, "palette")
            res = await scenes.activate_scene(
                clean,
                source=scope,
                include_aircon=include_ac,
                include_seasonal_plugs=include_seasonal,
                speed=speed,
                variant=variant,
                palette=palette,
            )
        except ValueError as exc:
            return _err(str(exc), 400)
        except RuntimeError as exc:
            return _err(str(exc), 503)
        _audit(
            user,
            request,
            "scene.activate",
            target=clean,
            detail=_fmt_detail(
                {
                    "include_ac": include_ac if clean == "all_off" else None,
                    "seasonal": res.get("seasonal_group"),
                    "speed": res.get("speed"),
                    "variant": res.get("variant"),
                    "palette": res.get("palette") if clean in ("match_night", "celebrate") else None,
                    "ok": res["ok"],
                    "reason": res.get("reason"),
                    "skipped": res.get("skipped_locked") or None,
                }
            ),
        )
        payload = {**res, "scenes": scenes.get_state()}
        if not res["ok"]:
            if res.get("reason") in {
                "effect_busy",
                "already_running",
                "burst_already_running",
                "no_online_bulbs",
                "bar_lights_disabled",
                "stop_timed_out",
            }:
                payload.setdefault("error", f"Scene skipped: {res['reason']}.")
                return JSONResponse(payload, status_code=409)
            payload["error"] = "Scene completed with one or more device errors."
            return JSONResponse(payload, status_code=502)
        return payload

    # --- Lightning Chaser ---

    @router.get("/lightning")
    async def api_lightning_get(request: Request):
        _, err = _require_auth(request)
        if err is not None:
            return err
        return {"ok": True, "lightning": chaser.get_state()}

    @router.post("/lightning/trigger")
    async def api_lightning_trigger(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        allowed = {"profile", "distance_km", "force", "step_ms", "reverse", "bg_v"}
        try:
            data = await _read_json(request, allowed=allowed, allow_empty=True)
            profile = _opt_str(data, "profile")
            distance_km = _opt_num(data, "distance_km")
            force = bool(_opt_bool(data, "force", default=True))
            step_ms = _opt_int(data, "step_ms")
            reverse = _opt_bool(data, "reverse")
            bg_v = _opt_int(data, "bg_v")
            res = await asyncio.to_thread(
                chaser.trigger,
                profile=profile,
                distance_km=distance_km,
                source=f"{scope}:{user['username']}",
                force=force,
                step_ms_override=step_ms,
                reverse_override=reverse,
                bg_v_override=bg_v,
                blocking=False,
            )
        except ValueError as exc:
            return _err(str(exc), 400)
        target = res.get("profile") or (f"{distance_km}km" if distance_km is not None else "mid")
        _audit(
            user,
            request,
            "lightning.trigger",
            target=str(target),
            detail=_fmt_detail({"accepted": res["accepted"], "force": force, "reason": res.get("reason")}),
        )
        if res["accepted"]:
            return JSONResponse({"ok": True, **res, "lightning": chaser.get_state()}, status_code=202)
        return JSONResponse(
            {"ok": False, "error": f"Lightning sweep skipped: {res['reason']}.", **res, "lightning": chaser.get_state()},
            status_code=409,
        )

    @router.post("/lightning/cancel")
    async def api_lightning_cancel(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"wait"}, allow_empty=True)
            wait = bool(_opt_bool(data, "wait", default=True))
            cancelled = await asyncio.to_thread(chaser.cancel, wait=wait, timeout=5.0)
        except ValueError as exc:
            return _err(str(exc), 400)
        if cancelled:
            _audit(user, request, "lightning.cancel", target="bar_lights")
        return {"ok": True, "cancelled": cancelled, "lightning": chaser.get_state()}

    @router.post("/lightning/settings")
    async def api_lightning_settings(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        setting_keys = {"enabled", "only_when_on", "mute_in_darts", "cooldown_seconds", "bg_v", "reverse"}
        try:
            data = await _read_json(request, allowed=setting_keys | {"darts_mode"})
            updates = {
                "enabled": _opt_bool(data, "enabled"),
                "only_when_on": _opt_bool(data, "only_when_on"),
                "mute_in_darts": _opt_bool(data, "mute_in_darts"),
                "cooldown_seconds": _opt_int(data, "cooldown_seconds"),
                "bg_v": _opt_int(data, "bg_v"),
                "reverse": _opt_bool(data, "reverse"),
            }
            supplied = {k: v for k, v in updates.items() if v is not None}
            darts_mode = _opt_bool(data, "darts_mode")
            if not supplied and darts_mode is None:
                raise ValueError("Provide at least one lightning setting to update.")
            state = chaser.update_settings(**supplied) if supplied else chaser.get_state()
            if darts_mode is not None:
                state = chaser.set_darts_mode(darts_mode)
        except ValueError as exc:
            return _err(str(exc), 400)
        detail = _fmt_detail({**supplied, "darts_mode": darts_mode})
        _audit(user, request, "lightning.settings", target="bar_lights", detail=detail)
        return {"ok": True, "lightning": state}

    # --- Yamaha RX-V6A & SUB/WAVE Radio ---

    # --- Internet Radio (Yamaha NetUSB Presets) ---

    @router.get("/radio/presets")
    async def api_radio_presets(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        presets: list[dict] = []
        try:
            data = await hw.yamaha._yxc_get("netusb/getPresetInfo")
            for idx, item in enumerate((data or {}).get("preset_info") or [], start=1):
                if item.get("input") == "net_radio" and (item.get("text") or "").strip():
                    presets.append({
                        "num": idx,
                        "name": item["text"].strip(),
                        "input": "net_radio",
                    })
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
        now_playing = {}
        try:
            import json as _json
            import time as _time
            import urllib.request as _urlreq
            from urllib.parse import quote

            pos_sec = None
            dur_sec = None
            info = await hw.yamaha.get_netusb_play_info()
            if (info.get("input") != "net_radio" or info.get("playback") != "play") and getattr(hw, "mc20", None):
                try:
                    mc_info = await asyncio.to_thread(hw.mc20._yxc_get, hw.mc20.host, "netusb/getPlayInfo")
                    if isinstance(mc_info, dict) and mc_info.get("input") == "net_radio" and mc_info.get("playback") == "play":
                        info = {
                            "input": mc_info.get("input") or "",
                            "playback": mc_info.get("playback") or "stop",
                            "artist": mc_info.get("artist") or "",
                            "track": mc_info.get("track") or "",
                            "albumart_path": mc_info.get("albumart_url") or "",
                            "albumart_id": mc_info.get("albumart_id") or "",
                            "_src": "mc20",
                        }
                except Exception:
                    pass
            art_path = (info.get("albumart_path") or "").strip()
            art_id = info.get("albumart_id") or ""
            art_src = "mc20" if (info.get("albumart_path") or "").startswith("/YamahaRemoteControl/") and info.get("_src") == "mc20" else "yamaha"
            art_url = f"/api/radio/art?path={quote(art_path, safe='/')}&id={art_id}&src={art_src}" if art_path.startswith("/YamahaRemoteControl/") else ""
            station_name = info.get("artist") or ""
            track_text = info.get("track") or ""

            if (info.get("input") == "net_radio" and info.get("playback") == "play"):
                sname_l = station_name.lower()
                abc_svc = (
                    "doublej" if "double j" in sname_l
                    else "unearthed" if "unearthed" in sname_l
                    else "triplej" if "triple j" in sname_l
                    else ""
                )
                if abc_svc:
                    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
                    from zoneinfo import ZoneInfo as _ZI

                    is_qld = any(k in sname_l for k in ("queensland", "brisbane", "qld"))
                    utc_now = _dt.now(_tz.utc)
                    syd_off = utc_now.astimezone(_ZI("Australia/Sydney")).utcoffset() or _td(0)
                    bne_off = utc_now.astimezone(_ZI("Australia/Brisbane")).utcoffset() or _td(0)
                    STREAM_BUFFER_SEC = 45
                    dst_delay = (max(_td(0), syd_off - bne_off) if is_qld else _td(0)) + _td(seconds=STREAM_BUFFER_SEC)

                    cache_key = f"{abc_svc}:{int(dst_delay.total_seconds())}"
                    cache = getattr(api_radio_presets, "_abc_cache", {})
                    cached = cache.get(cache_key)
                    now_ts = _time.monotonic()
                    if cached and (now_ts - cached[0]) < 15:
                        abc_data = cached[1]
                    else:
                        def _get_abc(svc: str, delay_sec: int):
                            if delay_sec > 0:
                                target_utc = _dt.now(_tz.utc) - _td(seconds=delay_sec)
                                f_str = (target_utc - _td(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
                                t_str = target_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
                                url = (
                                    f"https://music.abcradio.net.au/api/v1/plays/search.json"
                                    f"?station={svc}&from={f_str}&to={t_str}&limit=5"
                                )
                            else:
                                url = f"https://music.abcradio.net.au/api/v1/plays/{svc}/now.json"
                            req = _urlreq.Request(url, headers={"User-Agent": "CasaRogersHA/1.0"})
                            with _urlreq.urlopen(req, timeout=3) as resp:
                                return _json.loads(resp.read().decode("utf-8"))
                        try:
                            abc_data = await asyncio.to_thread(_get_abc, abc_svc, int(dst_delay.total_seconds()))
                            cache[cache_key] = (now_ts, abc_data)
                            setattr(api_radio_presets, "_abc_cache", cache)
                        except Exception:
                            abc_data = None

                    now_obj = {}
                    pos_sec = None
                    dur_sec = None
                    if isinstance(abc_data, dict):
                        if dst_delay > _td(0):
                            items = sorted(
                                [i for i in (abc_data.get("items") or []) if isinstance(i, dict)],
                                key=lambda x: str(x.get("played_time") or ""),
                                reverse=True,
                            )
                            if items:
                                cand = items[0]
                                pt_raw = str(cand.get("played_time") or "").replace("Z", "+00:00")
                                try:
                                    pt = _dt.fromisoformat(pt_raw)
                                    dur = int((cand.get("recording") or {}).get("duration") or 240)
                                    age = (utc_now - dst_delay - pt).total_seconds()
                                    if -30 <= age <= dur + 10:
                                        now_obj = cand
                                        pos_sec = max(0, int(age))
                                        dur_sec = dur if dur > 0 else None
                                except Exception:
                                    now_obj = cand
                        else:
                            now_obj = abc_data.get("now") or {}

                    if isinstance(now_obj, dict) and now_obj:
                        summary = now_obj.get("summary") or {}
                        rec = now_obj.get("recording") or {}
                        s_artist = (
                            summary.get("artist")
                            or ", ".join(a.get("name", "") for a in (rec.get("artists") or []) if isinstance(a, dict) and a.get("name"))
                        ).strip()
                        s_title = (summary.get("title") or rec.get("title") or "").strip()
                        if s_artist and s_title:
                            track_text = f"{s_artist} — {s_title}"
                        elif s_title or s_artist:
                            track_text = s_title or s_artist
                        art_candidates = []
                        for rel in (rec.get("releases") or []):
                            art_candidates.extend(rel.get("artwork") or [])
                        for a_obj in (rec.get("artists") or []):
                            art_candidates.extend(a_obj.get("artwork") or [])
                        abc_art = ""
                        for item in art_candidates:
                            if not isinstance(item, dict):
                                continue
                            for sz in (item.get("sizes") or []):
                                if isinstance(sz, dict) and str(sz.get("url") or "").startswith("https://"):
                                    abc_art = str(sz["url"])
                                    break
                            if abc_art:
                                break
                            if str(item.get("url") or "").startswith("https://"):
                                abc_art = str(item["url"])
                                break
                        if abc_art:
                            art_url = abc_art

            now_playing = {
                "input": info.get("input") or "",
                "playback": info.get("playback") or "stop",
                "artist": station_name,
                "track": track_text,
                "albumart_url": art_url,
                "position_sec": pos_sec,
                "duration_sec": dur_sec,
            }
        except Exception:
            pass
        return {"ok": True, "presets": presets, "now_playing": now_playing}

    @router.get("/radio/art")
    async def api_radio_art(request: Request, path: str = ""):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        if not path.startswith("/YamahaRemoteControl/") or ".." in path:
            return JSONResponse({"ok": False, "error": "invalid_art_path"}, status_code=400)
        import urllib.request
        from starlette.responses import Response
        host = getattr(hw.yamaha, "host", "10.1.1.142")
        url = f"http://{host}{path}"
        def _fetch():
            with urllib.request.urlopen(url, timeout=4) as resp:
                return resp.read(), resp.headers.get("Content-Type", "image/png")
        try:
            data, ctype = await asyncio.to_thread(_fetch)
            return Response(content=data, media_type=ctype, headers={"Cache-Control": "public, max-age=300"})
        except Exception as exc:
            import traceback; print(f"SET_TARGET_502 target={target}: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.post("/radio/play")
    async def api_radio_play(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        preset = int(body.get("preset", 1))
        target = str(body.get("target", "zone2")).lower()
        if target == "mc20" and getattr(hw, "mc20", None):
            # Try standalone preset on MC20 first (if saved)
            used_standalone = False
            try:
                mc_presets = await asyncio.to_thread(hw.mc20._yxc_get, hw.mc20.host, "netusb/getPresetInfo")
                p_list = (mc_presets or {}).get("preset_info") or []
                if 1 <= preset <= len(p_list) and p_list[preset - 1].get("input") == "net_radio":
                    await hw.mc20.unlink_from_rxv6a()
                    await hw.mc20.set_power(True)
                    await asyncio.to_thread(hw.mc20._yxc_get, hw.mc20.host, "main/setInput?input=net_radio")
                    await asyncio.to_thread(hw.mc20._yxc_get, hw.mc20.host, f"netusb/recallPreset?zone=main&num={preset}")
                    used_standalone = True
            except Exception:
                pass

            if not used_standalone:
                # Fallback: drive via Zone 2 link, but mute Zone 2 & power off Fosi so only MC20 plays
                if getattr(hw, "broadlink", None) and hw.broadlink.enabled:
                    try:
                        await asyncio.to_thread(hw.broadlink.ensure_power, "fosi_amp", False)
                    except Exception:
                        pass
                await hw.yamaha.set_power("zone2", True)
                await hw.yamaha._yxc_get("zone2/setMute?enable=true")
                await hw.yamaha.set_input("zone2", "net_radio")
                await hw.yamaha._yxc_get(f"netusb/recallPreset?zone=zone2&num={preset}")
                try:
                    await hw.mc20.link_to_rxv6a("zone2")
                except Exception:
                    pass
        else:
            zone = "main" if target.startswith("main") else "zone2"
            with_mc20 = "+mc20" in target

            if zone == "zone2" and getattr(hw, "broadlink", None) and hw.broadlink.enabled:
                try:
                    await asyncio.to_thread(hw.broadlink.ensure_power_and_input, "fosi_amp", "line", 2.5)
                except Exception:
                    pass

            await hw.yamaha.set_power(zone, True)
            await hw.yamaha._yxc_get(f"{zone}/setMute?enable=false")
            await hw.yamaha.set_input(zone, "net_radio")
            await hw.yamaha._yxc_get(f"netusb/recallPreset?zone={zone}&num={preset}")

            if with_mc20 and getattr(hw, "mc20", None):
                try:
                    await hw.mc20.link_to_rxv6a(zone)
                except Exception:
                    pass
            elif getattr(hw, "mc20", None):
                try:
                    await hw.mc20.unlink_from_rxv6a()
                except Exception:
                    pass

        try:
            _u = user[0] if isinstance(user, tuple) and user else user
            _audit(_u, request, "radio.play", target=target, detail=_fmt_detail({"preset": preset}))
        except Exception:
            pass
        return {"ok": True, "preset": preset, "target": target}

    @router.post("/radio/stop")
    async def api_radio_stop(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        target = str(body.get("target", "zone2")).lower()
        standby = bool(body.get("standby", False))
        zone = "main" if target.startswith("main") else "zone2"

        # Always stop NetUSB on both RX-V6A and MC20 regardless of UI target selection
        try:
            await hw.yamaha._yxc_get("netusb/setPlayback?playback=stop")
        except Exception:
            pass
        if getattr(hw, "mc20", None):
            try:
                await asyncio.to_thread(hw.mc20._yxc_get, hw.mc20.host, "netusb/setPlayback?playback=stop")
            except Exception:
                pass

        if standby:
            if getattr(hw, "mc20", None):
                try:
                    await hw.mc20.unlink_from_rxv6a()
                except Exception:
                    pass
                try:
                    await hw.mc20.set_power(False)
                except Exception:
                    pass
            for z in ("main", "zone2"):
                try:
                    st = await hw.yamaha._yxc_get(f"{z}/getStatus")
                    if (st or {}).get("input") == "net_radio":
                        await hw.yamaha._yxc_get(f"{z}/setMute?enable=false")
                        await hw.yamaha.set_power(z, False)
                        if z == "zone2" and getattr(hw, "broadlink", None) and hw.broadlink.enabled:
                            await asyncio.to_thread(hw.broadlink.ensure_power, "fosi_amp", False)
                except Exception:
                    pass

        try:
            _u = user[0] if isinstance(user, tuple) and user else user
            _audit(_u, request, "radio.stop", target=target, detail=_fmt_detail({"standby": standby}))
        except Exception:
            pass
        return {"ok": True, "target": target, "standby": standby}

    @router.get("/mc20")
    async def api_mc20_get(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        st = hw.mc20.get_state()
        if time.time() - float(st.get("updated_at") or 0) > 5.0:
            st = await hw.mc20.refresh()
        return {"ok": True, "mc20": st}

    @router.post("/mc20/refresh")
    async def api_mc20_refresh(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        state = await hw.mc20.refresh()
        return {"ok": True, "mc20": state}

    @router.post("/mc20/power")
    async def api_mc20_power(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        on = bool(body.get("on", True))
        state = await hw.mc20.set_power(on)
        _audit(user, request, "mc20.power", target="main", detail=_fmt_detail({"on": on}))
        return {"ok": True, "mc20": state}

    @router.post("/mc20/mute")
    async def api_mc20_mute(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        muted = bool(body.get("muted", False))
        state = await hw.mc20.set_mute(muted)
        _audit(user, request, "mc20.mute", target="main", detail=_fmt_detail({"muted": muted}))
        return {"ok": True, "mc20": state}

    @router.post("/mc20/volume")
    async def api_mc20_volume(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        if "level" in body and body["level"] is not None:
            state = await hw.mc20.set_volume(int(body["level"]))
        else:
            state = await hw.mc20.step_volume(int(body.get("delta", 0)))
        _audit(user, request, "mc20.volume", target="main", detail=_fmt_detail(body))
        return {"ok": True, "mc20": state}

    @router.post("/mc20/input")
    async def api_mc20_input(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        inp = str(body.get("input", "spotify")).strip()
        state = await hw.mc20.set_input(inp)
        _audit(user, request, "mc20.input", target="main", detail=_fmt_detail({"input": inp}))
        return {"ok": True, "mc20": state}

    @router.post("/mc20/link")
    async def api_mc20_link(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        server_zone = str(body.get("zone", "main")).strip()
        if server_zone not in ("main", "zone2"):
            server_zone = "main"
        state = await hw.mc20.link_to_rxv6a(server_zone=server_zone)
        _audit(user, request, "mc20.link", target=server_zone, detail="linked")
        return {"ok": True, "mc20": state}

    @router.post("/mc20/unlink")
    async def api_mc20_unlink(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        state = await hw.mc20.unlink_from_rxv6a()
        _audit(user, request, "mc20.unlink", target="main", detail="unlinked")
        return {"ok": True, "mc20": state}

    @router.get("/yamaha")
    async def api_yamaha_get(request: Request):
        _, err = _require_auth(request)
        if err is not None:
            return err
        return {"ok": True, "yamaha": hw.yamaha.get_state()}

    @router.post("/yamaha/refresh")
    async def api_yamaha_refresh(request: Request):
        _, err = _require_write(request)
        if err is not None:
            return err
        state = await hw.yamaha.refresh()
        return {"ok": True, "yamaha": state}

    async def _ensure_fosi_on() -> None:
        if getattr(hw, "broadlink", None) and hw.broadlink.enabled:
            try:
                await asyncio.to_thread(hw.broadlink.ensure_power_and_input, "fosi_amp", "line", 2.5)
            except Exception:
                pass

    async def _handoff_z2_to_mc20() -> None:
        """If MC20 is linked while Zone 2 is turning off, hand off the active stream to MC20 standalone."""
        if not getattr(hw, "mc20", None):
            return
        try:
            mc_state = await hw.mc20.refresh()
            mc_on = bool(mc_state.get("on")) or mc_state.get("power") is True or str(mc_state.get("power") or "").lower() == "on"
            mc_linked = bool(mc_state.get("linked")) or str(mc_state.get("input") or "").lower() == "mc_link"
            if not (mc_on and mc_linked):
                return

            yam_state = hw.yamaha.get_state() if hasattr(hw.yamaha, "get_state") else {}
            z2 = (yam_state.get("zones") or {}).get("zone2") or {}
            z2_on = bool(z2.get("on")) or z2.get("power") is True or str(z2.get("power") or "").lower() == "on"
            if not z2_on:
                return
            z2_in = str(z2.get("input") or "").strip().lower()


            # 1. Unlink MC20 from RX-V6A first
            await hw.mc20.unlink_from_rxv6a()

            # 2. Hand off based on what Zone 2 was playing
            if "spotify" in z2_in:
                await hw.mc20.set_input("spotify")
                if getattr(hw, "spotify", None) and hw.spotify.enabled:
                    await asyncio.sleep(1.5)
                    dev_id = None
                    for _ in range(3):
                        res = await hw.spotify._api_request("GET", "/me/player/devices")
                        for d in (res or {}).get("devices", []):
                            name = str(d.get("name") or "").lower()
                            if "office" in name or "mc20" in name or "wx-021" in name:
                                dev_id = d.get("id")
                                break
                        if dev_id:
                            break
                        await asyncio.sleep(1.0)
                    if dev_id:
                        await hw.spotify.transfer_playback(dev_id, play=True)
            elif ("server" in z2_in or "dlna" in z2_in) and getattr(hw, "navidrome", None) and hw.navidrome._playback == "playing" and hw.navidrome._index >= 0:
                await hw.mc20.set_input("server")
                await hw.navidrome.play_index(hw.navidrome._index, target="mc20")
            elif ("server" in z2_in or "dlna" in z2_in) and getattr(hw.yamaha, "subwave_stream_url", None):
                await hw.mc20.play_subwave(hw.yamaha.subwave_stream_url)
            elif "net_radio" in z2_in or "radio" in z2_in:
                await hw.mc20.set_input("net_radio")
        except Exception:
            pass

    @router.post("/yamaha/power")
    async def api_yamaha_power(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"zone", "on"})
            zone = _opt_str(data, "zone") or "main"
            on = _req_bool(data, "on")
            if not on and zone.strip().lower() == "zone2":
                await _handoff_z2_to_mc20()
            state = await hw.yamaha.set_power(zone, on)
            if on and zone.strip().lower() in ("zone2", "both"):
                await _ensure_fosi_on()
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Yamaha power command failed: {exc}", 502)
        _audit(user, request, "yamaha.power", target=zone, detail=_fmt_detail({"on": on}))
        return {"ok": True, "yamaha": state}

    @router.post("/yamaha/mute")
    async def api_yamaha_mute(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"zone", "muted"})
            zone = _opt_str(data, "zone") or "main"
            muted = _req_bool(data, "muted")
            state = await hw.yamaha.set_mute(zone, muted)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Yamaha mute command failed: {exc}", 502)
        _audit(user, request, "yamaha.mute", target=zone, detail=_fmt_detail({"muted": muted}))
        return {"ok": True, "yamaha": state}

    @router.post("/yamaha/volume")
    async def api_yamaha_volume(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"zone", "level", "delta"})
            zone = _opt_str(data, "zone") or "main"
            level = _opt_num(data, "level")
            delta = _opt_num(data, "delta")
            if level is None and delta is None:
                raise ValueError("Provide either 'level' or 'delta'.")
            if level is not None and delta is not None:
                raise ValueError("Provide only one of 'level' or 'delta', not both.")
            if level is not None:
                state = await hw.yamaha.set_volume(zone, float(level))
            else:
                state = await hw.yamaha.step_volume(zone, float(delta))
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Yamaha volume command failed: {exc}", 502)
        _audit(user, request, "yamaha.volume", target=zone, detail=_fmt_detail({"level": level, "delta": delta}))
        return {"ok": True, "yamaha": state}

    @router.post("/yamaha/input")
    async def api_yamaha_input(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"zone", "input"})
            zone = _opt_str(data, "zone") or "main"
            inp = _opt_str(data, "input")
            if not inp:
                raise ValueError("'input' is required.")
            await hw.yamaha.set_power(zone, True)
            state = await hw.yamaha.set_input(zone, inp)
            if zone.strip().lower() in ("zone2", "both"):
                await _ensure_fosi_on()
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Yamaha input command failed: {exc}", 502)
        _audit(user, request, "yamaha.input", target=zone, detail=_fmt_detail({"input": inp}))
        return {"ok": True, "yamaha": state}

    @router.post("/yamaha/party-mode")
    async def api_yamaha_party_mode(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"enable"})
            enable = _req_bool(data, "enable")
            state = await hw.yamaha.set_party_mode(enable)
            if enable:
                await _ensure_fosi_on()
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Yamaha party mode command failed: {exc}", 502)
        _audit(user, request, "yamaha.party_mode", target="system", detail=_fmt_detail({"enable": enable}))
        return {"ok": True, "yamaha": state}

    @router.post("/yamaha/dialogue-level")
    async def api_yamaha_dialogue_level(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"level"})
            level = _opt_num(data, "level")
            if level is None:
                raise ValueError("'level' is required (0-3).")
            state = await hw.yamaha.set_dialogue_level(int(level))
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Yamaha dialogue level command failed: {exc}", 502)
        _audit(user, request, "yamaha.dialogue_level", target="main", detail=_fmt_detail({"level": int(level)}))
        return {"ok": True, "yamaha": state}

    @router.post("/yamaha/sound-mode")
    async def api_yamaha_sound_mode(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"mode"})
            mode = str(data.get("mode") or "").strip().lower()
            if not mode:
                raise ValueError("'mode' is required.")
            state = await hw.yamaha.set_sound_mode(mode)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Yamaha sound mode command failed: {exc}", 502)
        _audit(user, request, "yamaha.sound_mode", target="main", detail=_fmt_detail({"mode": mode}))
        return {"ok": True, "yamaha": state}

    @router.post("/yamaha/audio-toggle")
    async def api_yamaha_audio_toggle(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"feature", "enable"})
            feature = str(data.get("feature") or "").strip().lower()
            enable = _req_bool(data, "enable")
            state = await hw.yamaha.set_audio_toggle(feature, enable)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Yamaha audio toggle failed: {exc}", 502)
        _audit(user, request, f"yamaha.{feature}", target="main", detail=_fmt_detail({"enable": enable}))
        return {"ok": True, "yamaha": state}

    @router.post("/yamaha/subwave/play")
    async def api_yamaha_subwave_play(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"zone"}, allow_empty=True)
            zone = _opt_str(data, "zone") or "both"
            if zone.strip().lower() == "mc20":
                mc_state = await hw.mc20.play_subwave(hw.yamaha.subwave_stream_url)
                _audit(user, request, "mc20.subwave.play", target="mc20")
                return {"ok": True, "mc20": mc_state}
            state = await hw.yamaha.play_subwave(zone=zone)
            if zone.strip().lower() in ("zone2", "both"):
                await _ensure_fosi_on()
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"SUB/WAVE play failed: {exc}", 502)
        _audit(user, request, "yamaha.subwave.play", target=zone)
        return {"ok": True, "yamaha": state}

    @router.post("/yamaha/subwave/stop")
    async def api_yamaha_subwave_stop(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"zone"}, allow_empty=True)
            zone = (_opt_str(data, "zone") or "all").strip().lower()
            if zone == "mc20":
                mc_state = await hw.mc20.stop_subwave()
                _audit(user, request, "mc20.subwave.stop", target="mc20")
                return {"ok": True, "mc20": mc_state}
            state = await hw.yamaha.stop_subwave()
            if zone == "all":
                try:
                    await hw.mc20.stop_subwave()
                except Exception:
                    pass
                if getattr(hw, "broadlink", None) and hw.broadlink.enabled:
                    try:
                        await asyncio.to_thread(hw.broadlink.ensure_power, "fosi_amp", False)
                    except Exception:
                        pass
        except Exception as exc:
            return _err(f"SUB/WAVE stop failed: {exc}", 502)
        _audit(user, request, "yamaha.subwave.stop", target=zone)
        return {"ok": True, "yamaha": state}

    @router.get("/yamaha/subwave/avatar")
    async def api_yamaha_subwave_avatar(request: Request, id: str = ""):
        user, err = _require_auth(request)
        if err is not None:
            return err
        pid = (id or "").strip()
        if not pid or not all(c.isalnum() or c in "_-" for c in pid):
            return _err("invalid avatar id", 400)
        res = await hw.yamaha.fetch_subwave_avatar(pid)
        if not res:
            return _err("avatar not found", 404)
        data, ctype = res
        return Response(content=data, media_type=ctype, headers={"Cache-Control": "private, max-age=86400"})


    # --- Spotify Web API (OAuth2 + Playback + Jukebox Queue) ---

    async def _prep_yamaha_for_spotify(zone: str) -> dict | None:
        """Wake Yamaha target zone(s) on 'spotify' input so RX-V6A appears in Spotify Connect."""
        z = (zone or "zone2").strip().lower()
        zones = ["main", "zone2"] if z == "both" else [z]
        main_snap = None
        if zones == ["zone2"]:
            try:
                main_before = await hw.yamaha._yxc_get("main/getStatus")
                main_snap = {
                    "power": str(main_before.get("power") or "standby").lower(),
                    "input": str(main_before.get("input") or ""),
                }
            except Exception:
                main_snap = None
            try:
                await hw.yamaha._yxc_get("system/setPartyMode?enable=false")
            except Exception:
                pass
        for zkey in zones:
            await hw.yamaha.set_power(zkey, True)
            await hw.yamaha.set_input(zkey, "spotify")
        if "zone2" in zones and hw.broadlink.enabled:
            try:
                await asyncio.to_thread(hw.broadlink.ensure_power_and_input, "fosi_amp", "line", 2.5)
            except Exception:
                pass
        await asyncio.sleep(1.0)
        return main_snap

    @router.get("/spotify/login")
    async def api_spotify_login():
        if not hw.spotify.configured:
            return JSONResponse({"ok": False, "error": "Spotify credentials missing in .env"}, status_code=500)
        return RedirectResponse(url=hw.spotify.get_authorize_url())

    @router.get("/spotify/callback")
    async def api_spotify_callback(code: str = "", error: str = ""):
        if error:
            return JSONResponse({"ok": False, "error": f"Spotify auth error: {error}"}, status_code=400)
        if not code:
            return JSONResponse({"ok": False, "error": "Missing OAuth code"}, status_code=400)
        try:
            await hw.spotify.exchange_code(code)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
        return RedirectResponse(url="/?spotify=linked")

    @router.get("/spotify/health")
    async def api_spotify_health():
        return {"ok": True, "health": hw.spotify.get_health()}

    @router.post("/spotify/pause")
    async def api_spotify_pause(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        health = hw.spotify.pause_polling("Manual stop from dashboard")
        _audit(user, request, "spotify.pause", target="spotify")
        return {"ok": True, "health": health}

    @router.post("/spotify/resume")
    async def api_spotify_resume(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        health = hw.spotify.resume_polling()
        _audit(user, request, "spotify.resume", target="spotify")
        return {"ok": True, "health": health}

    @router.post("/webhook/scene/{slug}")
    async def api_webhook_scene(slug: str, request: Request, token: str = ""):
        import hmac, os
        expected = os.environ.get("HA_WEBHOOK_TOKEN", "").strip()
        if not expected:
            return JSONResponse({"ok": False, "error": "HA_WEBHOOK_TOKEN not configured"}, status_code=503)
        auth_hdr = request.headers.get("authorization", "")
        provided = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else token.strip()
        if not provided or not hmac.compare_digest(provided, expected):
            return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)
        clean = slug.strip().lower()
        spec = getattr(scenes, "_scenes", {}).get(clean)
        if spec is not None and spec.custom and not spec.google_enabled:
            return JSONResponse(
                {"ok": False, "error": f"Custom scene '{clean}' is not enabled for Google/webhook triggers."},
                status_code=403,
            )
        res = await scenes.activate(clean)
        _audit("google-voice", request, "scene.webhook", target=clean, detail=f"ok={res.get('ok')}")
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    @router.get("/yamaha/now-playing")
    async def api_yamaha_now_playing():
        try:
            info = await hw.yamaha.get_netusb_play_info()
            art_path = info.get("albumart_path") or ""
            if art_path.startswith("/YamahaRemoteControl/AlbumART/"):
                art_id = info.get("albumart_id") or ""
                info["albumart_url"] = f"/api/yamaha/albumart?path={art_path}&id={art_id}"
            else:
                info["albumart_url"] = ""
            return info
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.get("/yamaha/albumart")
    async def api_yamaha_albumart(path: str = ""):
        import urllib.request
        from fastapi.responses import Response
        if not path.startswith("/YamahaRemoteControl/AlbumART/") or ".." in path:
            return JSONResponse({"ok": False, "error": "Invalid albumart path"}, status_code=400)
        host = getattr(hw.yamaha, "host", None) or getattr(hw.yamaha, "_host", None)
        if not host:
            return JSONResponse({"ok": False, "error": "Yamaha host not configured"}, status_code=503)
        url = f"http://{host}{path}"
        try:
            def _fetch():
                with urllib.request.urlopen(url, timeout=4) as r:
                    return r.read(), r.headers.get("Content-Type", "image/jpeg")
            data, ctype = await asyncio.to_thread(_fetch)
            return Response(content=data, media_type=ctype, headers={"Cache-Control": "public, max-age=300"})
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.get("/spotify/status")
    async def api_spotify_status():
        summary = hw.spotify.status_summary()
        health = hw.spotify.get_health()
        audio_signal = None
        if getattr(hw, "yamaha", None):
            try:
                audio_signal = await hw.yamaha.get_signal_info()
            except Exception:
                audio_signal = None
        if hw.spotify.polling_paused:
            cached_pb = getattr(hw.spotify, "_playback_cache", None)
            return {"ok": True, "spotify": summary, "health": health, "playback": cached_pb, "queue": [], "audio_signal": audio_signal}
        playback = None
        queue: list[dict[str, Any]] = []
        if hw.spotify.linked:
            try:
                playback = await hw.spotify.get_playback_state()
            except Exception as exc:
                summary["error"] = str(exc)
            try:
                queue = await hw.spotify.get_queue(limit=5)
            except Exception:
                queue = []
        return {"ok": True, "spotify": summary, "health": hw.spotify.get_health(), "playback": playback, "queue": queue, "audio_signal": audio_signal}

    async def _sync_fosi_for_zone(zone: str) -> None:
        z = (zone or "").strip().lower()
        if z in ("zone2", "both"):
            await _ensure_fosi_on()
        elif z == "main" and getattr(hw, "broadlink", None) and hw.broadlink.enabled:
            try:
                await asyncio.to_thread(hw.broadlink.ensure_power, "fosi_amp", False)
            except Exception:
                pass

    async def _enforce_spotify_zone(zone: str, main_snap: dict | None = None) -> None:
        """Restore Main Zone (or put it back to standby) after RX-V6A auto-wakes it for Spotify Connect."""
        z = (zone or "").strip().lower()
        if z == "zone2":
            await asyncio.sleep(1.5)
            try:
                prev_power = (main_snap or {}).get("power", "standby")
                prev_input = (main_snap or {}).get("input", "")
                if prev_power == "on" and prev_input and prev_input.lower() != "spotify":
                    await hw.yamaha.set_power("main", True)
                    await hw.yamaha.set_input("main", prev_input)
                else:
                    await hw.yamaha.set_power("main", False)
                await hw.yamaha.set_input("zone2", "spotify")
            except Exception:
                pass
        elif z == "main":
            try:
                await hw.yamaha.set_power("zone2", False)
            except Exception:
                pass

    async def _prep_mc20_for_spotify() -> str:
        """Wake MC20 standalone on spotify input and return its Spotify Connect device_id."""
        try:
            await hw.mc20.unlink_from_rxv6a()
        except Exception:
            pass
        await hw.mc20.set_power(True)
        await hw.mc20.set_input("spotify")
        for attempt in range(3):
            if attempt > 0:
                await asyncio.sleep(2.0)
            devices = await hw.spotify.get_devices()
            for dev in devices:
                name = str(dev.get("name") or "").lower()
                if any(k in name for k in ("office", "mc20", "wx-021", "musiccast 20", "musiccast")) and "rx-v6a" not in name and "v6a" not in name:
                    if dev.get("id"):
                        return str(dev["id"])
        raise RuntimeError("MusicCast 20 not visible in Spotify Connect devices yet.")

    @router.post("/spotify/zone")
    async def api_spotify_zone(request: Request):
        body = await request.json() if (await request.body()) else {}
        zone = str(body.get("zone") or "").strip().lower()
        if zone not in ("main", "zone2", "both", "mc20"):
            return JSONResponse({"ok": False, "error": "zone must be main, zone2, both, or mc20"}, status_code=400)
        if zone == "mc20":
            try:
                await _prep_mc20_for_spotify()
                mc = await hw.mc20.refresh()
                return {"ok": True, "switched": True, "zone": "mc20", "mc20": mc}
            except Exception as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
        try:
            snap = hw.yamaha.snapshot()
            zones_state = snap.get("zones", {})
            spotify_active = any(
                z.get("power") and str(z.get("input", "")).lower() == "spotify"
                for z in zones_state.values()
            )
            if not spotify_active:
                return {"ok": True, "switched": False, "zone": zone, "yamaha": snap}

            if zone == "both":
                await hw.yamaha.set_power("main", True)
                await hw.yamaha.set_input("main", "spotify")
                await hw.yamaha.set_power("zone2", True)
                await hw.yamaha.set_input("zone2", "spotify")
            elif zone == "zone2":
                main_state = zones_state.get("main", {})
                main_was_spotify = bool(main_state.get("power")) and str(main_state.get("input", "")).lower() == "spotify"
                try:
                    await hw.yamaha._yxc_get("system/setPartyMode?enable=false")
                except Exception:
                    pass
                await hw.yamaha.set_power("zone2", True)
                await hw.yamaha.set_input("zone2", "spotify")
                if main_was_spotify:
                    await hw.yamaha.set_power("main", False)
            elif zone == "main":
                try:
                    await hw.yamaha._yxc_get("system/setPartyMode?enable=false")
                except Exception:
                    pass
                await hw.yamaha.set_power("main", True)
                await hw.yamaha.set_input("main", "spotify")
                await hw.yamaha.set_power("zone2", False)

            await _sync_fosi_for_zone(zone)
            ym = await hw.yamaha.refresh()
            return {"ok": True, "switched": True, "zone": zone, "yamaha": ym}
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

    @router.post("/spotify/play-liked")
    async def api_spotify_play_liked(request: Request):
        body = await request.json() if (await request.body()) else {}
        zone = str(body.get("zone") or "zone2")
        shuffle = bool(body.get("shuffle", True))
        try:
            if zone == "mc20":
                dev_id = await _prep_mc20_for_spotify()
                res = await hw.spotify.play_liked_songs(device_id=dev_id, shuffle=shuffle)
                mc = await hw.mc20.refresh()
                return {"ok": True, "result": res, "mc20": mc}
            main_snap = await _prep_yamaha_for_spotify(zone)
            await _sync_fosi_for_zone(zone)
            res = await hw.spotify.play_liked_songs(shuffle=shuffle)
            await _enforce_spotify_zone(zone, main_snap)
            ym = await hw.yamaha.refresh()
            return {"ok": True, "result": res, "yamaha": ym}
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

    @router.post("/spotify/play-uri")
    async def api_spotify_play_uri(request: Request):
        body = await request.json()
        uri = str(body.get("uri") or "").strip()
        zone = str(body.get("zone") or "zone2")
        shuffle = body.get("shuffle", None)
        if not uri:
            return JSONResponse({"ok": False, "error": "Missing uri"}, status_code=400)
        try:
            if zone == "mc20":
                dev_id = await _prep_mc20_for_spotify()
                res = await hw.spotify.play_uri(uri, device_id=dev_id, shuffle=shuffle)
                mc = await hw.mc20.refresh()
                return {"ok": True, "result": res, "mc20": mc}
            main_snap = await _prep_yamaha_for_spotify(zone)
            await _sync_fosi_for_zone(zone)
            res = await hw.spotify.play_uri(uri, shuffle=shuffle)
            await _enforce_spotify_zone(zone, main_snap)
            ym = await hw.yamaha.refresh()
            return {"ok": True, "result": res, "yamaha": ym}
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

    @router.post("/spotify/playback")
    async def api_spotify_playback(request: Request):
        body = await request.json()
        action = str(body.get("action") or "").strip().lower()
        zone = str(body.get("zone") or "").strip().lower()
        try:
            if action == "play" and zone:
                main_snap = await _prep_yamaha_for_spotify(zone)
                await _sync_fosi_for_zone(zone)
                dev = await hw.spotify.find_yamaha_device()
                dev_id = dev.get("id") if dev else None
                try:
                    await hw.spotify.playback_control("play", device_id=dev_id)
                except Exception:
                    await hw.spotify.play_liked_songs(shuffle=True)
                await _enforce_spotify_zone(zone, main_snap)
                ym = await hw.yamaha.refresh()
                return {"ok": True, "action": action, "yamaha": ym}
            await hw.spotify.playback_control(action)
            return {"ok": True, "action": action}
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

    @router.get("/bartv/status")
    async def api_bartv_status(request: Request):
        _, err = _require_auth(request)
        if err is not None:
            return err
        state = await hw.bartv.get_status()
        return {"ok": True, "bartv": _enrich_bartv(state)}


    def _enrich_bartv(state: dict | None, *, force_off: bool = False) -> dict | None:
        if not isinstance(state, dict):
            return state
        out = dict(state)
        if force_off:
            out["is_on"] = False
            hw.bartv._active_mode = None
        out["mode"] = getattr(hw.bartv, "_active_mode", None)
        out["channel"] = getattr(hw.bartv, "_current_channel", None)
        return out

    @router.post("/bartv/power")
    async def api_bartv_power(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"on", "switch_firestick"}, allow_empty=False)
            on = _req_bool(data, "on")
            switch_fs = bool(data.get("switch_firestick", on))
            tv_state = await hw.bartv.set_power(on)
            fs_state = None
            if on and switch_fs:
                fs_state = await hw.firetv.send_key("home")
            elif not on:
                try:
                    fs_state = await hw.firetv.sleep()
                except Exception:
                    pass
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"BarTV power command failed: {exc}", 502)
        _audit(user, request, "bartv.power", target="bar_tv", detail=_fmt_detail({"on": on}))
        return {"ok": True, "bartv": _enrich_bartv(tv_state, force_off=not on), "firetv": fs_state}

    @router.post("/bartv/mute")
    async def api_bartv_mute(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            tv_state = await hw.bartv.mute()
        except Exception as exc:
            return _err(f"BarTV mute command failed: {exc}", 502)
        _audit(user, request, "bartv.mute", target="bar_tv")
        return {"ok": True, "bartv": _enrich_bartv(tv_state)}

    @router.get("/firetv/status")
    async def api_firetv_status(request: Request):
        _, err = _require_auth(request)
        if err is not None:
            return err
        state = await hw.firetv.get_status()
        return {"ok": True, "firetv": state}

    @router.post("/firetv/wake")
    async def api_firetv_wake(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            state = await hw.firetv.wake()
        except Exception as exc:
            return _err(f"FireTV wake failed: {exc}", 502)
        _audit(user, request, "firetv.wake", target="bar_firetv")
        return {"ok": True, "firetv": state}

    @router.post("/firetv/sleep")
    async def api_firetv_sleep(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            state = await hw.firetv.sleep()
        except Exception as exc:
            return _err(f"FireTV sleep failed: {exc}", 502)
        _audit(user, request, "firetv.sleep", target="bar_firetv")
        return {"ok": True, "firetv": state}

    @router.post("/firetv/key")
    async def api_firetv_key(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"key"})
            key = _opt_str(data, "key")
            if not key:
                raise ValueError("'key' is required.")
            state = await hw.firetv.send_key(key)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"FireTV key command failed: {exc}", 502)
        _audit(user, request, "firetv.key", target="bar_firetv", detail=_fmt_detail({"key": key}))
        return {"ok": True, "firetv": state}

    @router.post("/firetv/launch")
    async def api_firetv_launch(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"app"})
            app = _opt_str(data, "app")
            if not app:
                raise ValueError("'app' is required.")
            state = await hw.firetv.launch_app(app)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"FireTV launch failed: {exc}", 502)
        _audit(user, request, "firetv.launch", target="bar_firetv", detail=_fmt_detail({"app": app}))
        return {"ok": True, "firetv": state}

    def _ambient_cfg_path():
        from pathlib import Path
        return Path(__file__).resolve().parent / "ambient_config.json"

    def _load_ambient_cfg():
        import json
        p = _ambient_cfg_path()
        if p.exists():
            try:
                cfg = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(cfg, dict):
                    cfg.setdefault("url", "")
                    cfg.setdefault("title", "")
                    cfg.setdefault("presets", [])
                    return cfg
            except Exception:
                pass
        return {"url": "", "title": "", "presets": []}

    def _save_ambient_cfg(cfg: dict):
        import json
        _ambient_cfg_path().write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    @router.get("/firetv/ambient/config")
    async def api_firetv_ambient_config_get():
        return {"ok": True, **_load_ambient_cfg()}

    @router.post("/firetv/ambient/config")
    async def api_firetv_ambient_config_set(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"url", "title", "save_preset", "pin_only", "remove_preset_url"})
            cfg = _load_ambient_cfg()
            remove_url = _opt_str(data, "remove_preset_url")
            if remove_url:
                cfg["presets"] = [p for p in cfg.get("presets", []) if p.get("url") != remove_url]
            url = _opt_str(data, "url")
            title = _opt_str(data, "title") or url
            pin_only = bool(data.get("pin_only", False))
            if url:
                if not pin_only or not cfg.get("url"):
                    cfg["url"] = url
                    cfg["title"] = title
                if data.get("save_preset") or pin_only:
                    presets = [p for p in cfg.get("presets", []) if p.get("url") != url]
                    presets.insert(0, {"title": title, "url": url})
                    cfg["presets"] = presets[:24]
            _save_ambient_cfg(cfg)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Failed to save ambient config: {exc}", 500)
        _audit(user, request, "firetv.ambient.config", target="bar_firetv")
        return {"ok": True, **cfg}

    @router.get("/firetv/ambient/search")
    async def api_firetv_ambient_search(q: str = ""):
        import asyncio
        q = q.strip()
        if not q:
            return {"ok": True, "results": []}

        def _search():
            import yt_dlp
            opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch12:{q}", download=False) or {}
            out = []
            for e in info.get("entries") or []:
                vid = e.get("id")
                if not vid:
                    continue
                dur = e.get("duration")
                dur_str = ""
                if isinstance(dur, (int, float)) and dur > 0:
                    m, s = divmod(int(dur), 60)
                    h, m = divmod(m, 60)
                    dur_str = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
                out.append({
                    "id": vid,
                    "title": e.get("title") or vid,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "channel": e.get("channel") or e.get("uploader") or "",
                    "duration": dur_str,
                    "thumbnail": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
                })
            return out

        try:
            results = await asyncio.to_thread(_search)
            return {"ok": True, "results": results}
        except Exception as exc:
            return _err(f"YouTube search failed: {exc}", 502)

    @router.post("/firetv/ambient")
    async def api_firetv_ambient(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"url"}, allow_empty=True)
            url = _opt_str(data, "url") or _load_ambient_cfg().get("url") or ""
            state = await hw.firetv.launch_ambient(url) if url else await hw.firetv.launch_ambient()
        except Exception as exc:
            return _err(f"FireTV ambient launch failed: {exc}", 502)
        _audit(user, request, "firetv.ambient", target="bar_firetv")
        return {"ok": True, "firetv": state}

    def _youtube_state_path():
        from pathlib import Path
        return Path(__file__).resolve().parent / "data" / "youtube_state.json"

    def _load_youtube_cfg() -> dict:
        import json
        p_yt = _youtube_state_path()
        if p_yt.exists():
            try:
                raw = json.loads(p_yt.read_text(encoding="utf-8"))
                return {
                    "pins": list(raw.get("pins") or []),
                    "recent": list(raw.get("recent") or []),
                }
            except Exception:
                pass
        return {"pins": [], "recent": []}

    def _save_youtube_cfg(cfg: dict) -> None:
        import json
        p_yt = _youtube_state_path()
        p_yt.parent.mkdir(parents=True, exist_ok=True)
        p_yt.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    @router.get("/firetv/youtube/config")
    async def api_firetv_youtube_config_get():
        return {"ok": True, **_load_youtube_cfg()}

    @router.post("/firetv/youtube/config")
    async def api_firetv_youtube_config_set(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(
                request,
                allowed={"url", "title", "pin", "remove_pin_url", "clear_recent"},
            )
            cfg = _load_youtube_cfg()
            remove_url = _opt_str(data, "remove_pin_url")
            if remove_url:
                cfg["pins"] = [x for x in cfg.get("pins", []) if x.get("url") != remove_url]
            if data.get("clear_recent"):
                cfg["recent"] = []
            url = _opt_str(data, "url")
            title = _opt_str(data, "title") or url
            if url and data.get("pin", True):
                pins = [x for x in cfg.get("pins", []) if x.get("url") != url]
                pins.insert(0, {"title": title, "url": url})
                cfg["pins"] = pins[:24]
            _save_youtube_cfg(cfg)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Failed to save YouTube config: {exc}", 500)
        _audit(user, request, "firetv.youtube.config", target="bar_firetv")
        return {"ok": True, **cfg}

    @router.get("/firetv/youtube/search")
    async def api_firetv_youtube_search(q: str = ""):
        import asyncio
        q = q.strip()
        if not q:
            return {"ok": True, "results": []}

        def _search():
            import yt_dlp
            opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch12:{q}", download=False) or {}
            out = []
            for e in info.get("entries") or []:
                vid = e.get("id")
                if not vid:
                    continue
                dur = e.get("duration")
                dur_str = ""
                if isinstance(dur, (int, float)) and dur > 0:
                    m, s = divmod(int(dur), 60)
                    h, m = divmod(m, 60)
                    dur_str = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
                out.append({
                    "id": vid,
                    "title": e.get("title") or vid,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "channel": e.get("channel") or e.get("uploader") or "",
                    "duration": dur_str,
                    "thumbnail": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
                })
            return out

        try:
            results = await asyncio.to_thread(_search)
            return {"ok": True, "results": results}
        except Exception as exc:
            return _err(f"YouTube search failed: {exc}", 502)

    @router.post("/firetv/youtube/play")
    async def api_firetv_youtube_play(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"url", "title"}, allow_empty=False)
            url = _opt_str(data, "url")
            if not url or not (url.startswith("http://") or url.startswith("https://")):
                raise ValueError("A valid http(s) YouTube URL is required.")
            title = _opt_str(data, "title") or url
            state = await hw.firetv.launch_youtube(url)
            cfg = _load_youtube_cfg()
            recent = [x for x in cfg.get("recent", []) if x.get("url") != url]
            recent.insert(0, {"title": title, "url": url})
            cfg["recent"] = recent[:10]
            _save_youtube_cfg(cfg)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"SmartTube playback failed: {exc}", 502)
        _audit(user, request, "firetv.youtube.play", target="bar_firetv")
        return {"ok": True, "firetv": state, "config": cfg}

    def _servery_state_path():
        from pathlib import Path
        return Path(__file__).resolve().parent / "data" / "servery_light_state.json"

    def _read_servery_state() -> bool:
        import json
        p = _servery_state_path()
        if p.exists():
            try:
                return bool(json.loads(p.read_text(encoding="utf-8")).get("on", False))
            except Exception:
                pass
        return False

    def _write_servery_state(on: bool) -> None:
        import json
        p = _servery_state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"on": bool(on)}, indent=2) + "\n", encoding="utf-8")

    @router.get("/front-door-light/state")
    async def api_front_door_light_state():
        fdl = getattr(hw, "front_door_light", None)
        if not fdl:
            return _err("Front Door Light driver not initialized", 503)
        return await asyncio.to_thread(fdl.get_state)

    @router.post("/front-door-light/control")
    async def api_front_door_light_control(request: Request):
        fdl = getattr(hw, "front_door_light", None)
        if not fdl:
            return _err("Front Door Light driver not initialized", 503)
        body = await request.json()
        try:
            state = await asyncio.to_thread(
                fdl.set_state,
                on=body.get("on"),
                dimming=body.get("dimming"),
                temp=body.get("temp"),
                r=body.get("r"),
                g=body.get("g"),
                b=body.get("b"),
            )
            return state
        except Exception as exc:
            return _err(f"Front Door Light command failed: {exc}", 502)

    @router.post("/front-door-light/auto")
    async def api_front_door_light_auto(request: Request):
        fdl = getattr(hw, "front_door_light", None)
        if not fdl:
            return _err("Front Door Light driver not initialized", 503)
        body = await request.json()
        return await asyncio.to_thread(fdl.set_auto_enabled, bool(body.get("enabled", True)))

    @router.get("/servery-light/state")
    async def api_servery_light_state():
        return {"ok": True, "on": _read_servery_state()}

    @router.post("/servery-light/state")
    async def api_servery_light_state_set(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"on"})
            on = bool(data.get("on"))
            _write_servery_state(on)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Bar Servery Light resync failed: {exc}", 502)
        _audit(user, request, "servery_light.resync", target="undercounter_led", detail="on" if on else "off")
        return {"ok": True, "on": on}

    @router.post("/servery-light/power")
    async def api_servery_light_power(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"on"})
            on = bool(data.get("on"))
            if not getattr(hw, "broadlink", None) or not hw.broadlink.enabled:
                raise RuntimeError("Broadlink driver is not enabled.")
            cmd = "on" if on else "off"
            await asyncio.to_thread(hw.broadlink.send_command, "undercounter_led", cmd)
            _write_servery_state(on)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"Bar Servery Light command failed: {exc}", 502)
        _audit(user, request, "servery_light.power", target="undercounter_led", detail=cmd)
        return {"ok": True, "on": on}

    @router.get("/network-monitor/status")
    async def api_network_monitor_status():
        mon = getattr(hw, "network_monitor", None)
        if mon is None:
            return {"ok": True, "enabled": False, "gateway_up": True, "devices": []}
        return {"ok": True, **mon.get_state()}

    @router.get("/spotify/playlists")
    async def api_spotify_playlists():
        try:
            items = await hw.spotify.get_playlists(limit=25)
            return {"ok": True, "playlists": items}
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

    @router.get("/spotify/search")
    async def api_spotify_search(q: str = "", type: str = "track"):
        q = q.strip()
        search_type = "playlist" if type.strip().lower() == "playlist" else "track"
        if not q:
            return {"ok": True, "type": search_type, "tracks": [], "playlists": []}
        try:
            if search_type == "playlist":
                playlists = await hw.spotify.search_playlists(q, limit=10)
                return {"ok": True, "type": "playlist", "playlists": playlists}
            tracks = await hw.spotify.search_tracks(q, limit=10)
            return {"ok": True, "type": "track", "tracks": tracks}
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


    @router.post("/spotify/stop")
    async def api_spotify_stop(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        body = await _read_json(request, allowed={"zone"})
        zone = str(body.get("zone") or "both").strip().lower()
        if zone not in ("main", "zone2", "both"):
            zone = "both"
        try:
            await hw.spotify.playback_control("pause")
        except Exception:
            pass
        cached = getattr(hw.spotify, "_playback_cache", None)
        if isinstance(cached, dict):
            cached["is_playing"] = False
        zones = ("main", "zone2") if zone == "both" else (zone,)
        if hasattr(hw, "yamaha"):
            for z in zones:
                try:
                    await hw.yamaha.set_power(z, False)
                except Exception:
                    pass
        if zone in ("zone2", "both") and getattr(hw, "broadlink", None) and hw.broadlink.enabled:
            try:
                await asyncio.to_thread(hw.broadlink.ensure_power, "fosi_amp", False)
            except Exception:
                pass
        _audit(user, request, "spotify.stop", target=zone)
        return {"ok": True, "zone": zone}

    @router.post("/spotify/shuffle")
    async def api_spotify_shuffle(request: Request):
        body = await request.json()
        state = bool(body.get("state", True))
        try:
            await hw.spotify.set_shuffle(state)
            return {"ok": True, "shuffle": state}
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

    @router.post("/spotify/queue")
    async def api_spotify_queue(request: Request):
        body = await request.json()
        uri = str(body.get("uri") or "").strip()
        if not uri:
            return JSONResponse({"ok": False, "error": "Missing uri"}, status_code=400)
        try:
            await hw.spotify.add_to_queue(uri)
            return {"ok": True, "queued": uri}
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


    # ------------------------------------------------------------------
    # Broadlink RM4 Pro (IR/RF)
    # ------------------------------------------------------------------
    @router.get("/broadlink/status")
    async def api_broadlink_status():
        return {"ok": True, "broadlink": hw.broadlink.get_state()}

    @router.post("/broadlink/send")
    async def api_broadlink_send(request: Request):
        body = await request.json()
        device = str(body.get("device", "")).strip()
        command = str(body.get("command", "")).strip()
        repeat = int(body.get("repeat", 1))
        if not device or not command:
            return JSONResponse({"ok": False, "error": "Missing device or command"}, status_code=400)
        res = await asyncio.to_thread(hw.broadlink.send_command, device, command, repeat)
        if res.get("ok"):
            user = getattr(request.state, "user", None) or {"username": "local"}
            if isinstance(user, str):
                user = {"username": user}
            _audit(user, request, f"broadlink.{device}.{command}", target=device)
            if getattr(hw, "bar_autofan", None):
                hw.bar_autofan.notify_manual_override(device)
            if getattr(hw, "media_autoclimate", None):
                hw.media_autoclimate.notify_manual_override(device)
        return res

    @router.post("/broadlink/reload")
    async def api_broadlink_reload(request: Request):
        await asyncio.to_thread(hw.broadlink.reload_codes)
        return {"ok": True, "broadlink": hw.broadlink.get_state()}

    @router.get("/broadlink/state")
    async def api_broadlink_state_get():
        if not getattr(hw, "broadlink", None):
            return {"ok": True, "enabled": False, "assumed_state": {}}
        return {"ok": True, **hw.broadlink.get_state()}

    @router.post("/broadlink/state")
    async def api_broadlink_state(request: Request):
        body = await request.json()
        device = str(body.get("device") or "").strip()
        has_power = "power" in body
        has_input = "input" in body
        if not device or (not has_power and not has_input):
            return JSONResponse({"ok": False, "error": "Missing device, power, or input"}, status_code=400)
        res = {"ok": True}
        if has_power:
            res = await asyncio.to_thread(hw.broadlink.set_assumed_power, device, bool(body["power"]))
        if has_input:
            inp = str(body["input"] or "").strip().lower()
            res = await asyncio.to_thread(hw.broadlink.set_assumed_input, device, inp)
        return {**res, "broadlink": hw.broadlink.get_state()}


    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Shared Audio Route State (syncs /audio blueprint <-> dashboard modals)
    # ------------------------------------------------------------------
    from pathlib import Path as _RoutePath
    import json as _route_json
    from datetime import datetime as _route_dt
    _audio_route_file = _RoutePath("data/audio_route.json")

    def _read_audio_route() -> dict:
        try:
            if _audio_route_file.exists():
                return _route_json.loads(_audio_route_file.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {"source": None, "targets": [], "updated_at": None}

    @router.get("/audio/route")
    async def api_audio_route_get():
        return {"ok": True, "route": _read_audio_route()}

    @router.post("/audio/route")
    async def api_audio_route_set(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        source = str(body.get("source") or "").strip() or None
        raw_targets = body.get("targets") or []
        valid = {"main", "zone2", "mc20"}
        targets = [t for t in raw_targets if t in valid]
        route = {
            "source": source,
            "targets": targets,
            "updated_at": _route_dt.now().isoformat(timespec="seconds"),
        }
        _audio_route_file.parent.mkdir(parents=True, exist_ok=True)
        _audio_route_file.write_text(_route_json.dumps(route, indent=2), encoding="utf-8")
        return {"ok": True, "route": route}

    # Bar Area Auto-Fan (WeeWX Feels-Like)
    # ------------------------------------------------------------------
    @router.get("/fans/autofan")
    async def api_fans_autofan_status():
        af = getattr(hw, "bar_autofan", None)
        if not af:
            return JSONResponse({"ok": False, "error": "BarAutoFan not initialised"}, status_code=503)
        if af.get_status().get("reading") is None:
            await af.evaluate_now(force_read_only=True)
        return af.get_status()

    @router.post("/fans/autofan/config")
    async def api_fans_autofan_config(request: Request):
        af = getattr(hw, "bar_autofan", None)
        if not af:
            return JSONResponse({"ok": False, "error": "BarAutoFan not initialised"}, status_code=503)
        body = await request.json()
        af.update_config(body if isinstance(body, dict) else {})
        return await af.evaluate_now()

    @router.post("/fans/autofan/check")
    async def api_fans_autofan_check():
        af = getattr(hw, "bar_autofan", None)
        if not af:
            return JSONResponse({"ok": False, "error": "BarAutoFan not initialised"}, status_code=503)
        return await af.evaluate_now()

    @router.post("/fans/autofan/clear-override")
    async def api_fans_autofan_clear_override():
        af = getattr(hw, "bar_autofan", None)
        if not af:
            return JSONResponse({"ok": False, "error": "BarAutoFan not initialised"}, status_code=503)
        af.clear_override()
        return await af.evaluate_now()

    # ------------------------------------------------------------------
    # Media Room Auto-Climate (WeeWX Indoor Temp & Humidity)
    # ------------------------------------------------------------------
    @router.get("/media/autoclimate")
    async def api_media_autoclimate_status():
        mc = getattr(hw, "media_autoclimate", None)
        if not mc:
            return JSONResponse({"ok": False, "error": "MediaAutoClimate not initialised"}, status_code=503)
        if mc.get_status().get("reading") is None:
            await mc.evaluate_now(force_read_only=True)
        return mc.get_status()

    @router.post("/media/autoclimate/config")
    async def api_media_autoclimate_config(request: Request):
        mc = getattr(hw, "media_autoclimate", None)
        if not mc:
            return JSONResponse({"ok": False, "error": "MediaAutoClimate not initialised"}, status_code=503)
        body = await request.json()
        mc.update_config(body if isinstance(body, dict) else {})
        return await mc.evaluate_now()

    @router.post("/media/autoclimate/check")
    async def api_media_autoclimate_check():
        mc = getattr(hw, "media_autoclimate", None)
        if not mc:
            return JSONResponse({"ok": False, "error": "MediaAutoClimate not initialised"}, status_code=503)
        return await mc.evaluate_now()

    @router.post("/media/autoclimate/clear-override")
    async def api_media_autoclimate_clear_override():
        mc = getattr(hw, "media_autoclimate", None)
        if not mc:
            return JSONResponse({"ok": False, "error": "MediaAutoClimate not initialised"}, status_code=503)
        mc.clear_override()
        return await mc.evaluate_now()

    # ------------------------------------------------------------------
    # Bar TV DTV (Network Channel Tuning + Brisbane XMLTV Guide)
    # ------------------------------------------------------------------

    @router.post("/bartv/input")
    async def api_bartv_input(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            data = await _read_json(request, allowed={"mode", "sync_fosi"}, allow_empty=False)
            mode = str(data.get("mode", "")).strip().lower()
            sync_fosi = bool(data.get("sync_fosi", False))
            if mode not in {"home", "firestick", "dtv"}:
                return _err(f"Unsupported mode: {mode}", 400)
            if mode == "firestick":
                fs_state = await hw.firetv.wake()
                _audit(user, request, "firetv.wake", target="bar_firetv")
                return {"ok": True, "mode": mode, "bartv": None, "firetv": fs_state}

            tv_state = await hw.bartv.set_power(True, sync_fosi=sync_fosi)
            fs_state = None
            woke_via_ir = isinstance(tv_state, dict) and tv_state.get("via") == "broadlink_ir"

            if woke_via_ir:
                async def _deferred_input(target_mode: str) -> None:
                    import logging
                    _log = logging.getLogger("ha.api_routes")
                    await asyncio.sleep(6.0)
                    for attempt in range(1, 5):
                        try:
                            if target_mode == "home":
                                await hw.bartv.send_key("HOME")
                            elif target_mode == "dtv":
                                await hw.bartv.launch_dtv()
                            _log.info("BarTV deferred '%s' succeeded on attempt %d after IR wake", target_mode, attempt)
                            return
                        except Exception as exc:
                            _log.debug(
                                "BarTV deferred '%s' attempt %d/4 waiting for TV Wi-Fi: %r",
                                target_mode,
                                attempt,
                                exc,
                            )
                            await asyncio.sleep(4.0)
                    _log.warning("BarTV deferred '%s' did not complete after IR wake (TV Wi-Fi stayed unreachable)", target_mode)

                asyncio.create_task(_deferred_input(mode))
            elif mode == "home":
                await asyncio.sleep(0.5)
                await hw.bartv.send_key("HOME")
                async def _reassert_home() -> None:
                    await asyncio.sleep(3.5)
                    try:
                        await hw.bartv.send_key("HOME")
                    except Exception:
                        pass
                asyncio.create_task(_reassert_home())
            elif mode == "dtv":
                await asyncio.sleep(0.5)
                await hw.bartv.launch_dtv()
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:
            return _err(f"BarTV input switch failed: {exc}", 502)
        _audit(user, request, "bartv.input", target="bar_tv", detail=_fmt_detail({"mode": mode}))
        hw.bartv._active_mode = mode
        return {"ok": True, "mode": mode, "bartv": _enrich_bartv(tv_state), "firetv": fs_state}

    @router.post("/bartv/audio/optical")
    async def api_bartv_audio_optical(request: Request):
        user, err = _require_write(request)
        if err is not None:
            return err
        assert user is not None
        try:
            res = await asyncio.to_thread(
                hw.broadlink.ensure_power_and_input, "fosi_amp", "optical", 2.5
            )
            _audit(user, request, "bartv.audio_optical", target="fosi_amp")
            return {"ok": True, "fosi": res}
        except Exception as exc:
            return _err(f"Fosi Optical switch failed: {exc}", 502)

    @router.post("/bartv/source")
    async def api_bartv_source():
        try:
            res = await hw.bartv.source()
            return {"ok": True, **res}
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.get("/bartv/dtv/guide")
    async def api_bartv_dtv_guide(refresh: bool = False):
        try:
            return await asyncio.to_thread(get_brisbane_now_playing, refresh)
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.post("/bartv/dtv/channel")
    async def api_bartv_dtv_channel(request: Request):
        body = await request.json()
        channel = str(body.get("channel", "")).strip()
        try:
            res = await hw.bartv.tune_channel(channel)
            hw.bartv._active_mode = "dtv"
            return {"ok": True, **res}
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.post("/bartv/dtv/key")
    async def api_bartv_dtv_key(request: Request):
        body = await request.json()
        key = str(body.get("key", "")).strip().upper()
        allowed = {
            "CHANNEL_UP", "CHANNEL_DOWN", "LAST_CHANNEL",
            "GUIDE", "INFO", "BACK", "HOME", "TV", "TV_INPUT",
            "DPAD_UP", "DPAD_DOWN", "DPAD_LEFT", "DPAD_RIGHT", "DPAD_CENTER",
            "VOLUME_UP", "VOLUME_DOWN", "MUTE",
            "0", "1", "2", "3", "4", "5", "6", "7", "8", "9",
        }
        if key not in allowed:
            return JSONResponse({"ok": False, "error": f"Unsupported key: {key}"}, status_code=400)
        try:
            if key == "MUTE":
                res = await hw.bartv.mute()
            elif key == "LAST_CHANNEL":
                res = await hw.bartv.last_channel()
            else:
                res = await hw.bartv.send_key(key)
            return {"ok": True, **res}
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    # ---------------- Navidrome (Subsonic Jukebox) ----------------
    @router.get("/navidrome/state")
    async def api_navidrome_state(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        return {"ok": True, "navidrome": hw.navidrome.get_state()}

    @router.get("/navidrome/art")
    async def api_navidrome_art(request: Request, id: str = "", size: int = 400):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        art_id = (id or "").strip()
        if not art_id:
            return JSONResponse({"ok": False, "error": "missing id"}, status_code=400)
        try:
            data = await asyncio.to_thread(hw.navidrome.cover_art_bytes_sync, art_id, min(max(int(size), 64), 800))
            return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.get("/navidrome/playlists")
    async def api_navidrome_playlists(request: Request, q: str = ""):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        try:
            items = await hw.navidrome.get_playlists(query=q)
            return {"ok": True, "playlists": items}
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.get("/navidrome/search")
    async def api_navidrome_search(request: Request, q: str = "", limit: int = 20):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        query = (q or "").strip()
        if len(query) < 2:
            return {"ok": True, "songs": []}
        try:
            songs = await hw.navidrome.search_songs(query=query, limit=min(max(int(limit), 1), 50))
            return {"ok": True, "songs": songs}
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.post("/navidrome/play/playlist")
    async def api_navidrome_play_playlist(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        playlist_id = str(body.get("playlist_id") or "").strip()
        target = str(body.get("target") or "").strip().lower() or None
        if not playlist_id:
            return JSONResponse({"ok": False, "error": "missing playlist_id"}, status_code=400)
        try:
            st = await hw.navidrome.play_playlist(playlist_id, target=target)
            _audit(user, request, "navidrome.play_playlist", target=target or st.get("target", ""))
            return {"ok": True, "navidrome": st}
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.post("/navidrome/queue/add")
    async def api_navidrome_queue_add(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        song = body.get("song") or {}
        if not song.get("id"):
            return JSONResponse({"ok": False, "error": "missing song.id"}, status_code=400)
        play_now = bool(body.get("play_now", False))
        target = str(body.get("target") or "").strip().lower() or None
        try:
            st = await hw.navidrome.add_to_queue(song, play_now=play_now, target=target)
            return {"ok": True, "navidrome": st}
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.post("/navidrome/play/index")
    async def api_navidrome_play_index(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        idx = int(body.get("index", 0))
        target = str(body.get("target") or "").strip().lower() or None
        try:
            st = await hw.navidrome.play_index(idx, target=target)
            return {"ok": True, "navidrome": st}
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.post("/navidrome/target")
    async def api_navidrome_target(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        target = str(body.get("target") or "").strip().lower()
        if target not in {"mc20", "zone2", "main", "zone2+mc20", "all"}:
            return JSONResponse({"ok": False, "error": "invalid target"}, status_code=400)
        try:
            st = await hw.navidrome.set_target(target)
            _audit(user, request, "navidrome.target", target=target)
            return {"ok": True, "navidrome": st}
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.post("/navidrome/pause")
    async def api_navidrome_pause(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        return {"ok": True, "navidrome": await hw.navidrome.pause()}

    @router.post("/navidrome/resume")
    async def api_navidrome_resume(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        return {"ok": True, "navidrome": await hw.navidrome.resume()}

    @router.post("/navidrome/stop")
    async def api_navidrome_stop(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        return {"ok": True, "navidrome": await hw.navidrome.stop()}

    @router.post("/navidrome/next")
    async def api_navidrome_next(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        return {"ok": True, "navidrome": await hw.navidrome.next_track()}

    @router.post("/navidrome/prev")
    async def api_navidrome_prev(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        return {"ok": True, "navidrome": await hw.navidrome.prev_track()}

    @router.post("/navidrome/seek")
    async def api_navidrome_seek(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json()
        pos = float(body.get("position_sec", 0))
        try:
            st = await hw.navidrome.seek(pos)
            return {"ok": True, "navidrome": st}
        except Exception as exc:
            import traceback
            print(f"NAVIDROME_502: {exc}\n{traceback.format_exc()}", flush=True)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.post("/navidrome/shuffle")
    async def api_navidrome_shuffle(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        return {"ok": True, "navidrome": await hw.navidrome.toggle_shuffle()}

    # ── BeatBox (Raspberry Pi 3B Audio-Reactive WiZ Node) ────────────────
    _beatbox_cfg = (cfg.get("beatbox") if isinstance(locals().get("cfg"), dict) else None) or {}
    _beatbox_url = str(_beatbox_cfg.get("url") or "http://10.1.1.161:8090").rstrip("/")
    _beatbox_timeout = float(_beatbox_cfg.get("timeout_seconds") or 3.0)
    _beatbox_prev_all_off = {"value": None}

    async def _beatbox_call(method: str, path: str, payload: dict | None = None):
        import httpx
        url = f"{_beatbox_url}{path}"
        try:
            async with httpx.AsyncClient(timeout=_beatbox_timeout) as client:
                if method == "GET":
                    resp = await client.get(url)
                else:
                    resp = await client.post(url, json=payload or {})
            data = resp.json()
            return True, data, resp.status_code
        except Exception as exc:
            return False, {"running": False, "offline": True, "last_error": str(exc)}, 502


    async def _stop_beatbox_quietly() -> None:
        """Stop BeatBox UDP output without settling so the incoming scene/All Off owns the lights."""
        import httpx
        _beatbox_prev_all_off["value"] = None
        try:
            async with httpx.AsyncClient(timeout=1.0) as client:
                await client.post(f"{_beatbox_url}/stop", json={"settle": False})
        except Exception:
            pass

    @router.get("/beatbox/level")
    async def api_beatbox_level(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        ok, data, _code = await _beatbox_call("GET", "/level")
        return {"ok": ok, "level": data}

    _beatbox_spec_client = {"client": None}

    @router.get("/beatbox/spectrum")
    async def api_beatbox_spectrum(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        import httpx
        client = _beatbox_spec_client["client"]
        if client is None or client.is_closed:
            client = httpx.AsyncClient(timeout=1.0)
            _beatbox_spec_client["client"] = client
        try:
            resp = await client.get(f"{_beatbox_url}/spectrum")
            return {"ok": True, "spectrum": resp.json()}
        except Exception as exc:
            return {"ok": False, "spectrum": {"running": False, "offline": True, "last_error": str(exc)}}

    @router.get("/beatbox/status")
    async def api_beatbox_status(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        ok, data, _code = await _beatbox_call("GET", "/status")
        return {"ok": ok, "beatbox": data}

    @router.post("/beatbox/start")
    async def api_beatbox_start(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json() if (await request.body()) else {}
        if not bool(body.get("monitor_only", False)):
            # Pause any active lightning sweep before BeatBox takes over UDP
            try:
                chaser.cancel(wait=False)
            except Exception:
                pass
            # Remember if all bar downlights were off before starting
            try:
                bl_state = hw.bar_lights.get_state() or {}
                bulbs = bl_state.get("bulbs") or []
                if bulbs:
                    _beatbox_prev_all_off["value"] = all(not b.get("on") for b in bulbs)
            except Exception:
                _beatbox_prev_all_off["value"] = None
        else:
            _beatbox_prev_all_off["value"] = None

        ok, data, code = await _beatbox_call("POST", "/start", body)
        if not ok:
            return JSONResponse({"ok": False, "beatbox": data, "error": data.get("last_error", "BeatBox unreachable")}, status_code=code)
        return {"ok": True, "beatbox": data}

    @router.post("/beatbox/config")
    async def api_beatbox_config(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json() if (await request.body()) else {}
        ok, data, code = await _beatbox_call("POST", "/config", body)
        if not ok:
            return JSONResponse({"ok": False, "beatbox": data, "error": data.get("last_error", "BeatBox unreachable")}, status_code=code)
        return {"ok": True, "beatbox": data}

    @router.post("/beatbox/stop")
    async def api_beatbox_stop(request: Request):
        user = _require_auth(request)
        if not user:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        body = await request.json() if (await request.body()) else {}
        was_off = _beatbox_prev_all_off["value"]
        _beatbox_prev_all_off["value"] = None
        settle = bool(body.get("settle", not bool(was_off)))
        ok, data, code = await _beatbox_call("POST", "/stop", {"settle": settle})
        if was_off:
            try:
                await asyncio.to_thread(hw.bar_lights.set_power, False, None)
            except Exception:
                pass
        if not ok:
            return JSONResponse({"ok": False, "beatbox": data, "error": data.get("last_error", "BeatBox unreachable")}, status_code=code)
        return {"ok": True, "beatbox": data}


    return router

