"""Automatic Bar Area fan controller driven by WeeWX bar temp & humidity."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pymysql

logger = logging.getLogger("ha.bar_autofan")

TZ = ZoneInfo("Australia/Brisbane")
STATE_PATH = Path(__file__).resolve().parent / "data" / "bar_autofan.json"
WW_ENV_PATH = Path("/home/dave/WeatherWall/.env")

BAR_OVERHEAD_FANS = ("bar_fan_left", "bar_fan_right")
BAR_PEDESTAL_FAN = "bar_floor_fans"
BAR_FAN_DEVICES = (*BAR_OVERHEAD_FANS, BAR_PEDESTAL_FAN)

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "pedestal_enabled": True,
    "start_hour": 7,
    "end_hour": 23,
    "hysteresis_c": 1.5,
    "override_minutes": 120,
    "pedestal_on_c": 30.0,
    "poll_seconds": 300,
    "steps": [
        {"min_c": 27.0, "speed": 2},
        {"min_c": 29.0, "speed": 3},
        {"min_c": 31.0, "speed": 4},
        {"min_c": 33.0, "speed": 5},
    ],
}


def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _get_weewx_db_config() -> dict[str, Any]:
    ww = _parse_env_file(WW_ENV_PATH)
    return {
        "host": os.getenv("WEEWX_DB_HOST") or ww.get("DB_HOST", "127.0.0.1"),
        "port": int(os.getenv("WEEWX_DB_PORT") or ww.get("DB_PORT", "3306")),
        "database": os.getenv("WEEWX_DB_NAME") or ww.get("DB_NAME", "weewx"),
        "user": os.getenv("WEEWX_DB_USER") or ww.get("DB_USER", ""),
        "password": os.getenv("WEEWX_DB_PASS") or ww.get("DB_PASS", ""),
        "connect_timeout": 5,
        "read_timeout": 5,
        "cursorclass": pymysql.cursors.DictCursor,
    }


def fetch_bar_climate() -> dict[str, Any]:
    cfg = _get_weewx_db_config()
    if not cfg["user"]:
        return {"ok": False, "error": "WeeWX DB credentials not found"}
    conn = pymysql.connect(**cfg)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT dateTime, usUnits, extraTemp1, extraHumid1
                FROM archive
                ORDER BY dateTime DESC
                LIMIT 1
                """
            )
            row = cur.fetchone()
    finally:
        conn.close()

    if not row or row.get("extraTemp1") is None:
        return {"ok": False, "error": "No bar sensor reading in WeeWX archive"}

    raw_t = float(row["extraTemp1"])
    units = row.get("usUnits")
    temp_c = (raw_t - 32.0) * (5.0 / 9.0) if units == 1 else raw_t
    temp_c = round(temp_c, 1)

    hum = round(float(row["extraHumid1"]), 1) if row.get("extraHumid1") is not None else None
    if hum is not None:
        e = (hum / 100.0) * 6.105 * math.exp((17.27 * temp_c) / (237.7 + temp_c))
        feels_like_c = round(temp_c + 0.33 * e - 4.00, 1)
    else:
        feels_like_c = temp_c

    ts = int(row["dateTime"])
    age_min = round(max(0.0, (time.time() - ts) / 60.0), 1)
    return {
        "ok": True,
        "temp_c": temp_c,
        "humidity": hum,
        "feels_like_c": feels_like_c,
        "updated_epoch": ts,
        "age_minutes": age_min,
    }


class BarAutoFan:
    def __init__(self, hw: Any) -> None:
        self._hw = hw
        self._config: dict[str, Any] = dict(DEFAULT_CONFIG)
        self._load_config()

        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._lock = asyncio.Lock()

        self._current_speed: int = 0
        self._pedestal_on: bool = False
        self._override_until: float = 0.0
        self._last_reading: dict[str, Any] | None = None
        self._last_action: str = "Idle"
        self._last_checked_ts: float = 0.0

    def _load_config(self) -> None:
        if not STATE_PATH.is_file():
            return
        try:
            saved = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                self._config.update(saved)
        except Exception as exc:
            logger.warning("Failed to load %s: %s", STATE_PATH, exc)

    def _save_config(self) -> None:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(self._config, indent=2), encoding="utf-8")

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="bar_autofan_loop")
        logger.info("BarAutoFan background loop started (enabled=%s)", self._config.get("enabled"))

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def notify_manual_override(self, device: str) -> None:
        if device not in BAR_FAN_DEVICES:
            return
        mins = int(self._config.get("override_minutes", 120))
        self._override_until = time.time() + (mins * 60)
        self._last_action = f"Paused {mins}m (manual {device})"
        logger.info("BarAutoFan paused for %dm due to manual command on %s", mins, device)

    def clear_override(self) -> dict[str, Any]:
        self._override_until = 0.0
        self._last_action = "Override cleared"
        return self.get_status()

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        for key in ("enabled", "pedestal_enabled"):
            if key in updates:
                self._config[key] = bool(updates[key])
        for key in ("start_hour", "end_hour", "override_minutes"):
            if key in updates:
                self._config[key] = int(updates[key])
        for key in ("hysteresis_c", "pedestal_on_c"):
            if key in updates:
                self._config[key] = float(updates[key])
        self._save_config()
        if not self._config["enabled"]:
            self._last_action = "Disabled"
        return self.get_status()

    def _in_operating_hours(self) -> bool:
        now = datetime.now(TZ)
        start_h = int(self._config.get("start_hour", 7))
        end_h = int(self._config.get("end_hour", 23))
        return start_h <= now.hour < end_h

    def _compute_target_speed(self, feels_like: float) -> int:
        steps = sorted(self._config.get("steps", DEFAULT_CONFIG["steps"]), key=lambda s: s["min_c"])
        hyst = float(self._config.get("hysteresis_c", 1.5))
        target = 0
        for step in steps:
            if feels_like >= float(step["min_c"]):
                target = int(step["speed"])
        if target < self._current_speed:
            # Apply hysteresis before stepping down
            cur_min = next((float(s["min_c"]) for s in steps if int(s["speed"]) == self._current_speed), 27.0)
            if feels_like > (cur_min - hyst):
                return self._current_speed
        return target

    def _compute_pedestal_target(self, feels_like: float) -> bool:
        if not self._config.get("pedestal_enabled", True):
            return False
        on_c = float(self._config.get("pedestal_on_c", 30.0))
        hyst = float(self._config.get("hysteresis_c", 1.5))
        if feels_like >= on_c:
            return True
        if self._pedestal_on and feels_like > (on_c - hyst):
            return True
        return False

    async def _apply_overhead_speed(self, speed: int) -> None:
        cmd = "off" if speed <= 0 else f"speed_{speed}"
        for idx, dev in enumerate(BAR_OVERHEAD_FANS):
            if idx > 0:
                await asyncio.sleep(0.35)
            await asyncio.to_thread(self._hw.broadlink.send_command, dev, cmd, 1)
        self._current_speed = speed

    async def _apply_pedestal(self, target_on: bool) -> None:
        await asyncio.to_thread(self._hw.broadlink.ensure_power, BAR_PEDESTAL_FAN, target_on)
        self._pedestal_on = target_on

    async def evaluate_now(self, *, force_read_only: bool = False) -> dict[str, Any]:
        async with self._lock:
            try:
                reading = await asyncio.to_thread(fetch_bar_climate)
            except Exception as exc:
                reading = {"ok": False, "error": str(exc)}
            self._last_reading = reading
            self._last_checked_ts = time.time()

            if force_read_only:
                return self.get_status()

            if not self._config.get("enabled", False):
                if self._current_speed > 0 or self._pedestal_on:
                    if self._current_speed > 0:
                        await self._apply_overhead_speed(0)
                    if self._pedestal_on:
                        await self._apply_pedestal(False)
                    self._last_action = "Disabled — fans off"
                    logger.info("BarAutoFan: %s", self._last_action)
                return self.get_status()

            if time.time() < self._override_until:
                return self.get_status()

            if not self._in_operating_hours():
                if self._current_speed > 0 or self._pedestal_on:
                    await self._apply_overhead_speed(0)
                    if self._pedestal_on:
                        await self._apply_pedestal(False)
                    self._last_action = "Quiet hours — fans off"
                else:
                    self._last_action = "Outside operating hours (07:00–23:00)"
                return self.get_status()

            if not reading.get("ok"):
                self._last_action = f"Sensor error: {reading.get('error', 'unknown')}"
                return self.get_status()

            if reading.get("age_minutes", 0) > 30:
                self._last_action = f"Stale WeeWX reading ({reading['age_minutes']}m old)"
                return self.get_status()

            fl = float(reading["feels_like_c"])
            target_speed = self._compute_target_speed(fl)
            target_ped = self._compute_pedestal_target(fl)

            actions: list[str] = []
            if target_speed != self._current_speed:
                await self._apply_overhead_speed(target_speed)
                actions.append("Overhead Off" if target_speed == 0 else f"Overhead Speed {target_speed}")

            if target_ped != self._pedestal_on:
                await self._apply_pedestal(target_ped)
                actions.append("Pedestal On" if target_ped else "Pedestal Off")

            if actions:
                self._last_action = f"{', '.join(actions)} (feels like {fl:.1f}°C)"
                logger.info("BarAutoFan: %s", self._last_action)
            else:
                state_lbl = f"Speed {self._current_speed}" if self._current_speed else "Off"
                ped_lbl = " + Pedestal" if self._pedestal_on else ""
                self._last_action = f"Holding {state_lbl}{ped_lbl} ({fl:.1f}°C)"

            return self.get_status()

    async def _loop(self) -> None:
        await asyncio.sleep(10)
        while not self._stop_event.is_set():
            try:
                await self.evaluate_now()
            except Exception as exc:
                logger.warning("BarAutoFan loop error: %s", exc)
            wait_s = max(60, int(self._config.get("poll_seconds", 300)))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_s)
            except asyncio.TimeoutError:
                pass

    def get_status(self) -> dict[str, Any]:
        now = time.time()
        override_rem = max(0, int((self._override_until - now) / 60)) if self._override_until > now else 0
        return {
            "ok": True,
            "config": dict(self._config),
            "reading": self._last_reading,
            "current_speed": self._current_speed,
            "pedestal_on": self._pedestal_on,
            "in_operating_hours": self._in_operating_hours(),
            "override_remaining_min": override_rem,
            "last_action": self._last_action,
            "last_checked_ts": int(self._last_checked_ts),
        }
