"""Night-time WiZ Front Door Light automation driven by local Frigate person events."""

from __future__ import annotations

import json
import logging
import math
import socket
import threading
import time
import urllib.request
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger("ha.front_door_light")

WIZ_PORT = 38899
BRISBANE_TZ = ZoneInfo("Australia/Brisbane")
# Ferny Grove / North-West Brisbane
DEFAULT_LAT = -27.405
DEFAULT_LON = 152.942


def _sun_times_brisbane(dt: datetime, lat: float = DEFAULT_LAT, lon: float = DEFAULT_LON) -> tuple[float, float]:
    """Return approximate (sunrise_hour, sunset_hour) in local Brisbane decimal hours."""
    day_of_year = dt.timetuple().tm_yday
    # NOAA solar declination & equation of time approximation
    gamma = 2.0 * math.pi / 365.0 * (day_of_year - 1)
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma)
        + 0.000907 * math.sin(2 * gamma)
    )
    lat_rad = math.radians(lat)
    # Civil twilight / official sunrise (-0.833 deg)
    cos_ha = (math.cos(math.radians(90.833)) / (math.cos(lat_rad) * math.cos(decl))) - (
        math.tan(lat_rad) * math.tan(decl)
    )
    cos_ha = max(-1.0, min(1.0, cos_ha))
    ha_deg = math.degrees(math.acos(cos_ha))
    # Solar noon in UTC+10 (Brisbane has no DST)
    solar_noon = 12.0 - (lon - 150.0) / 15.0
    sunrise = solar_noon - (ha_deg / 15.0)
    sunset = solar_noon + (ha_deg / 15.0)
    return sunrise, sunset


class FrontDoorLightAutomation:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg or {}
        self.enabled = bool(self.cfg.get("enabled", True))
        self.ip = str(self.cfg.get("ip", "10.1.1.150"))
        self.frigate_url = str(self.cfg.get("frigate_url", "http://127.0.0.1:5000")).rstrip("/")
        self.camera = str(self.cfg.get("camera", "frontdoor"))
        self.label = str(self.cfg.get("label", "person"))
        self.zones = set(self.cfg.get("zones") or [])
        self.poll_interval = float(self.cfg.get("poll_interval_seconds", 2.0))
        self.hold_seconds = int(self.cfg.get("hold_seconds", 300))
        self.dimming = int(self.cfg.get("dimming", 100))
        self.temp = int(self.cfg.get("temp", 3000))
        self.sunset_offset_min = int(self.cfg.get("sunset_offset_minutes", -15))
        self.sunrise_offset_min = int(self.cfg.get("sunrise_offset_minutes", 15))

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._auto_on = False
        self._off_deadline = 0.0
        self._last_trigger: float | None = None

    def _wiz_udp(self, payload: dict[str, Any], timeout: float = 2.0) -> dict[str, Any]:
        raw = json.dumps(payload).encode("utf-8")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(raw, (self.ip, WIZ_PORT))
            data, _ = sock.recvfrom(2048)
        return json.loads(data.decode("utf-8"))

    def get_pilot(self) -> dict[str, Any] | None:
        try:
            resp = self._wiz_udp({"method": "getPilot", "params": {}})
            return resp.get("result")
        except Exception as exc:
            log.warning("WiZ Front Door Light (%s) getPilot failed: %s", self.ip, exc)
            return None

    def set_power(self, on: bool) -> bool:
        params: dict[str, Any] = {"state": bool(on)}
        if on:
            params["dimming"] = self.dimming
            params["temp"] = self.temp
        try:
            self._wiz_udp({"method": "setPilot", "params": params})
            return True
        except Exception as exc:
            log.warning("WiZ Front Door Light (%s) setPilot(%s) failed: %s", self.ip, on, exc)
            return False

    def is_night_time(self) -> bool:
        now = datetime.now(BRISBANE_TZ)
        sunrise, sunset = _sun_times_brisbane(now)
        cur_hour = now.hour + now.minute / 60.0
        start_night = sunset + (self.sunset_offset_min / 60.0)
        end_night = sunrise + (self.sunrise_offset_min / 60.0)
        return cur_hour >= start_night or cur_hour <= end_night

    def _has_active_person(self) -> bool:
        url = (
            f"{self.frigate_url}/api/events"
            f"?camera={self.camera}&label={self.label}&in_progress=1&limit=5"
        )
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                events = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            log.debug("Frigate poll failed: %s", exc)
            return False

        if not isinstance(events, list):
            return False
        for ev in events:
            if not self.zones:
                return True
            ev_zones = set(ev.get("zones") or [])
            if ev_zones & self.zones:
                return True
        return False

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                now_ts = time.monotonic()
                if self.enabled and self.is_night_time() and self._has_active_person():
                    with self._lock:
                        self._off_deadline = now_ts + self.hold_seconds
                        self._last_trigger = time.time()
                        if not self._auto_on:
                            pilot = self.get_pilot()
                            already_on = bool(pilot and pilot.get("state"))
                            if not already_on:
                                if self.set_power(True):
                                    self._auto_on = True
                                    log.info(
                                        "Front Door Light ON (Frigate %s/%s). Auto-off in %ds.",
                                        self.camera, self.label, self.hold_seconds,
                                    )
                elif self._auto_on and now_ts >= self._off_deadline:
                    with self._lock:
                        if self.set_power(False):
                            log.info("Front Door Light OFF (motion hold expired).")
                        self._auto_on = False
            except Exception as exc:
                log.warning("FrontDoorLightAutomation loop error: %s", exc)

            self._stop.wait(self.poll_interval)

    def get_state(self) -> dict[str, Any]:
        pilot = self.get_pilot()
        online = pilot is not None
        on = bool(pilot.get("state")) if pilot else False
        return {
            "ok": True,
            "online": online,
            "on": on,
            "dimming": int(pilot.get("dimming", self.dimming)) if pilot else self.dimming,
            "temp": int(pilot.get("temp", self.temp)) if (pilot and "temp" in pilot) else self.temp,
            "r": int(pilot.get("r", 0)) if pilot else 0,
            "g": int(pilot.get("g", 0)) if pilot else 0,
            "b": int(pilot.get("b", 0)) if pilot else 0,
            "auto_enabled": bool(self.enabled),
            "auto_active": bool(self._auto_on),
            "is_night": self.is_night_time(),
        }

    def set_state(
        self,
        *,
        on: bool | None = None,
        dimming: int | None = None,
        temp: int | None = None,
        r: int | None = None,
        g: int | None = None,
        b: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if on is not None:
            params["state"] = bool(on)
        if dimming is not None:
            params["dimming"] = max(10, min(100, int(dimming)))
            params.setdefault("state", True)
        if r is not None and g is not None and b is not None:
            params["r"] = max(0, min(255, int(r)))
            params["g"] = max(0, min(255, int(g)))
            params["b"] = max(0, min(255, int(b)))
            params.setdefault("state", True)
        elif temp is not None:
            params["temp"] = max(2200, min(6500, int(temp)))
            params.setdefault("state", True)

        if params:
            self._wiz_udp({"method": "setPilot", "params": params})
            with self._lock:
                # Manual control overrides any active motion auto-off timer
                self._auto_on = False
                self._off_deadline = 0.0
        return self.get_state()

    def set_auto_enabled(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self.enabled = bool(enabled)
            if not self.enabled:
                self._auto_on = False
                self._off_deadline = 0.0
        log.info("FrontDoorLightAutomation night motion trigger %s.", "RESUMED" if self.enabled else "PAUSED")
        return self.get_state()

    def start(self) -> None:
        if not self.enabled:
            log.info("FrontDoorLightAutomation disabled in config.")
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="front-door-light", daemon=True)
        self._thread.start()
        log.info(
            "FrontDoorLightAutomation started (ip=%s, camera=%s, zones=%s, hold=%ds).",
            self.ip, self.camera, sorted(self.zones), self.hold_seconds,
        )

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)
        log.info("FrontDoorLightAutomation stopped.")
