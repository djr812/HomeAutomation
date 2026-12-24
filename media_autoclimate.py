"""Automatic Media Room A/C & Fans controller driven by WeeWX indoor temp & humidity."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pymysql

from bar_autofan import _get_weewx_db_config

logger = logging.getLogger("ha.media_autoclimate")

TZ = ZoneInfo("Australia/Brisbane")
STATE_PATH = Path(__file__).resolve().parent / "data" / "media_autoclimate.json"

MEDIA_FANS = ("media_fan_left", "media_fan_right")
OVERRIDE_DEVICES = (*MEDIA_FANS, "aircon")

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "cool_enabled": True,
    "dry_enabled": True,
    "start_hour": 7,
    "end_hour": 23,
    "cool_feels_like_c": 30.0,
    "cool_target_c": 23,
    "cool_hysteresis_c": 1.5,
    "dry_humidity_pct": 70.0,
    "dry_min_temp_c": 24.0,
    "dry_humidity_hyst_pct": 5.0,
    "dry_temp_hyst_c": 1.0,
    "fan_speed": 3,
    "override_minutes": 120,
    "poll_seconds": 300,
}


def fetch_indoor_climate() -> dict[str, Any]:
    cfg = _get_weewx_db_config()
    if not cfg["user"]:
        return {"ok": False, "error": "WeeWX DB credentials not found"}
    conn = pymysql.connect(**cfg)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT dateTime, usUnits, inTemp, inHumidity
                FROM archive
                ORDER BY dateTime DESC
                LIMIT 1
                """
            )
            row = cur.fetchone()
    finally:
        conn.close()

    if not row or row.get("inTemp") is None:
        return {"ok": False, "error": "No indoor sensor reading in WeeWX archive"}

    raw_t = float(row["inTemp"])
    units = row.get("usUnits")
    temp_c = (raw_t - 32.0) * (5.0 / 9.0) if units == 1 else raw_t
    temp_c = round(temp_c, 1)

    hum = round(float(row["inHumidity"]), 1) if row.get("inHumidity") is not None else None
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


class MediaAutoClimate:
    def __init__(self, hw: Any) -> None:
        self._hw = hw
        self._config: dict[str, Any] = dict(DEFAULT_CONFIG)
        self._load_config()

        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._lock = asyncio.Lock()

        self._active_mode: str = "off"  # "off" | "cool" | "dry"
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
        self._task = asyncio.create_task(self._loop(), name="media_autoclimate_loop")
        logger.info("MediaAutoClimate background loop started (enabled=%s)", self._config.get("enabled"))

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
        if device not in OVERRIDE_DEVICES:
            return
        mins = int(self._config.get("override_minutes", 120))
        self._override_until = time.time() + (mins * 60)
        self._last_action = f"Paused {mins}m (manual {device})"
        logger.info("MediaAutoClimate paused for %dm due to manual command on %s", mins, device)

    def clear_override(self) -> dict[str, Any]:
        self._override_until = 0.0
        self._last_action = "Override cleared"
        return self.get_status()

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        for key in ("enabled", "cool_enabled", "dry_enabled"):
            if key in updates:
                self._config[key] = bool(updates[key])
        for key in ("start_hour", "end_hour", "cool_target_c", "fan_speed", "override_minutes"):
            if key in updates:
                self._config[key] = int(updates[key])
        for key in ("cool_feels_like_c", "cool_hysteresis_c", "dry_humidity_pct", "dry_min_temp_c"):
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

    def _compute_target_mode(self, temp_c: float, hum: float | None, feels_like: float) -> str:
        cool_on = float(self._config.get("cool_feels_like_c", 30.0))
        cool_hyst = float(self._config.get("cool_hysteresis_c", 1.5))
        dry_hum = float(self._config.get("dry_humidity_pct", 70.0))
        dry_temp = float(self._config.get("dry_min_temp_c", 24.0))
        dry_h_hyst = float(self._config.get("dry_humidity_hyst_pct", 5.0))
        dry_t_hyst = float(self._config.get("dry_temp_hyst_c", 1.0))

        # Priority 1: Cool at feels-like >= 30°C
        if self._config.get("cool_enabled", True):
            if feels_like >= cool_on:
                return "cool"
            if self._active_mode == "cool" and feels_like > (cool_on - cool_hyst):
                return "cool"

        # Priority 2: Dry at humidity > 70% and actual temp > 24°C
        if self._config.get("dry_enabled", True) and hum is not None:
            if hum > dry_hum and temp_c > dry_temp:
                return "dry"
            if (
                self._active_mode == "dry"
                and hum > (dry_hum - dry_h_hyst)
                and temp_c > (dry_temp - dry_t_hyst)
            ):
                return "dry"

        return "off"

    async def _set_fans(self, speed: int) -> None:
        cmd = "off" if speed <= 0 else f"speed_{speed}"
        for idx, dev in enumerate(MEDIA_FANS):
            if idx > 0:
                await asyncio.sleep(0.35)
            await asyncio.to_thread(self._hw.broadlink.send_command, dev, cmd, 1)

    async def _apply_mode(self, mode: str) -> None:
        fan_speed = int(self._config.get("fan_speed", 3))
        cool_temp = int(self._config.get("cool_target_c", 23))

        if mode == "cool":
            await self._hw.aircon.set_power(True)
            await self._hw.aircon.set_mode("cool")
            await self._hw.aircon.set_temperature(cool_temp)
            await asyncio.sleep(1.5)
            await self._hw.aircon.apply_state(vertical_vane="swing")
            await self._set_fans(fan_speed)
        elif mode == "dry":
            await self._hw.aircon.set_power(True)
            await self._hw.aircon.set_mode("dry")
            await asyncio.sleep(1.5)
            await self._hw.aircon.apply_state(vertical_vane="swing")
            await self._set_fans(fan_speed)
        else:
            await self._hw.aircon.set_power(False)
            await self._set_fans(0)

        self._active_mode = mode

    async def evaluate_now(self, *, force_read_only: bool = False) -> dict[str, Any]:
        async with self._lock:
            try:
                reading = await asyncio.to_thread(fetch_indoor_climate)
            except Exception as exc:
                reading = {"ok": False, "error": str(exc)}
            self._last_reading = reading
            self._last_checked_ts = time.time()

            if force_read_only:
                return self.get_status()

            if not self._config.get("enabled", False):
                if self._active_mode != "off":
                    await self._apply_mode("off")
                    self._last_action = "Disabled — A/C & fans off"
                    logger.info("MediaAutoClimate: %s", self._last_action)
                return self.get_status()

            if time.time() < self._override_until:
                return self.get_status()

            if not self._in_operating_hours():
                if self._active_mode != "off":
                    await self._apply_mode("off")
                    self._last_action = "Quiet hours — A/C & fans off"
                else:
                    self._last_action = "Outside operating hours (07:00–23:00)"
                return self.get_status()

            if not reading.get("ok"):
                self._last_action = f"Sensor error: {reading.get('error', 'unknown')}"
                return self.get_status()

            if reading.get("age_minutes", 0) > 30:
                self._last_action = f"Stale WeeWX reading ({reading['age_minutes']}m old)"
                return self.get_status()

            temp_c = float(reading["temp_c"])
            hum = float(reading["humidity"]) if reading.get("humidity") is not None else None
            fl = float(reading["feels_like_c"])

            target = self._compute_target_mode(temp_c, hum, fl)
            if target != self._active_mode:
                await self._apply_mode(target)
                if target == "cool":
                    self._last_action = f"Cool {self._config['cool_target_c']}°C + Fans Spd {self._config['fan_speed']} (feels {fl:.1f}°C)"
                elif target == "dry":
                    self._last_action = f"Dry + Fans Spd {self._config['fan_speed']} ({hum:.0f}% RH, {temp_c:.1f}°C)"
                else:
                    self._last_action = f"A/C & Fans Off (feels {fl:.1f}°C, {hum or 0:.0f}% RH)"
                logger.info("MediaAutoClimate: %s", self._last_action)
            else:
                lbl = self._active_mode.upper() if self._active_mode != "off" else "Off"
                self._last_action = f"Holding {lbl} (feels {fl:.1f}°C, {hum or 0:.0f}% RH)"

            return self.get_status()

    async def _loop(self) -> None:
        await asyncio.sleep(15)
        while not self._stop_event.is_set():
            try:
                await self.evaluate_now()
            except Exception as exc:
                logger.warning("MediaAutoClimate loop error: %s", exc)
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
            "active_mode": self._active_mode,
            "in_operating_hours": self._in_operating_hours(),
            "override_remaining_min": override_rem,
            "last_action": self._last_action,
            "last_checked_ts": int(self._last_checked_ts),
        }
