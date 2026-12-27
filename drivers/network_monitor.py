"""Background network & Ring device monitor with ntfy alerts."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger("ha.network_monitor")

RING_USER_AGENT = "CasaRogersHA-1.0"
RING_TOKEN_FILE = Path("data/ring_token.json")


class NetworkMonitor:
    def __init__(self, hw: Any) -> None:
        self.hw = hw
        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()
        self._last_ring_poll: float = 0.0

        cfg = self._load_cfg()
        self.enabled: bool = bool(cfg.get("enabled", True))
        self.gateway_ip: str = str(cfg.get("gateway_ip", "10.1.1.1"))
        self.ping_interval_s: float = float(cfg.get("ping_interval_s", 60.0))
        self.ring_interval_s: float = float(cfg.get("ring_interval_s", 300.0))
        self.fail_threshold: int = int(cfg.get("fail_threshold", 3))
        self.ring_low_battery_pct: int = int(cfg.get("ring_low_battery_pct", 20))
        self.ping_devices: list[dict[str, str]] = list(cfg.get("ping_devices") or [])
        self.ring_enabled: bool = bool(cfg.get("ring_enabled", True))

        # Runtime state
        self._fail_counts: dict[str, int] = {}
        self._alerted_down: set[str] = set()
        self._alerted_low_batt: set[str] = set()
        self.devices: dict[str, dict[str, Any]] = {}
        self.gateway_up: bool = True

        for dev in self.ping_devices:
            key = f"ping:{dev['ip']}"
            self.devices[key] = {
                "key": key,
                "name": dev["name"],
                "kind": "camera",
                "ip": dev["ip"],
                "online": None,
                "status_text": "Checking...",
                "alert": False,
            }

    def _load_cfg(self) -> dict[str, Any]:
        try:
            import yaml
            raw = yaml.safe_load(Path(self.hw.config_path).read_text()) or {}
            return raw.get("network_monitor") or {}
        except Exception as exc:
            logger.warning("Failed to load network_monitor config: %s", exc)
            return {}

    def _get_ntfy_url(self) -> str:
        return str((getattr(self.hw, "integrations", None) or {}).get("ntfy_url") or "").strip()

    async def _send_ntfy(self, title: str, message: str, priority: str = "default", tags: str = "") -> None:
        url = self._get_ntfy_url()
        if not url:
            logger.info("ntfy_url not configured; skipping alert: %s — %s", title, message)
            return
        headers = {"Title": title, "Priority": priority}
        if tags:
            headers["Tags"] = tags
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(url, content=message.encode("utf-8"), headers=headers)
                if resp.status_code >= 400:
                    logger.warning("ntfy POST returned %s: %s", resp.status_code, resp.text[:200])
        except Exception as exc:
            logger.warning("Failed to send ntfy alert: %s", exc)

    async def _ping(self, ip: str) -> bool:
        import shutil
        ping_bin = shutil.which("ping") or "/usr/bin/ping"
        try:
            proc = await asyncio.create_subprocess_exec(
                ping_bin, "-c", "1", "-W", "2", ip,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=4.0)
            if proc.returncode != 0 and stderr:
                logger.warning("ping %s failed (rc=%s): %s", ip, proc.returncode, stderr.decode(errors="ignore").strip())
            return proc.returncode == 0
        except Exception as exc:
            logger.warning("ping %s exception: %s", ip, exc)
            return False

    async def _poll_pings(self) -> None:
        self.gateway_up = await self._ping(self.gateway_ip)
        if not self.gateway_up:
            logger.warning("Gateway %s unreachable — suppressing camera alerts.", self.gateway_ip)
            return

        for dev in self.ping_devices:
            ip = dev["ip"]
            name = dev["name"]
            key = f"ping:{ip}"
            is_up = await self._ping(ip)

            if is_up:
                self._fail_counts[key] = 0
                if key in self._alerted_down:
                    self._alerted_down.discard(key)
                    await self._send_ntfy(
                        f"{name} Back Online",
                        f"{name} ({ip}) is responding to ping again.",
                        priority="default",
                        tags="white_check_mark,camera",
                    )
                self.devices[key] = {
                    "key": key,
                    "name": name,
                    "kind": "camera",
                    "ip": ip,
                    "online": True,
                    "status_text": "Online",
                    "alert": False,
                }
            else:
                fails = self._fail_counts.get(key, 0) + 1
                self._fail_counts[key] = fails
                is_down = fails >= self.fail_threshold
                if is_down and key not in self._alerted_down:
                    self._alerted_down.add(key)
                    await self._send_ntfy(
                        f"{name} Offline",
                        f"{name} ({ip}) failed {fails} consecutive pings while IPFire is up.",
                        priority="high",
                        tags="rotating_light,camera",
                    )
                self.devices[key] = {
                    "key": key,
                    "name": name,
                    "kind": "camera",
                    "ip": ip,
                    "online": not is_down,
                    "status_text": "Offline" if is_down else f"Retrying ({fails}/{self.fail_threshold})",
                    "alert": is_down,
                }

    async def _poll_ring(self) -> None:
        if not self.ring_enabled or not RING_TOKEN_FILE.is_file():
            return
        try:
            from ring_doorbell import Auth, Ring
        except ImportError:
            logger.warning("ring-doorbell package not installed; skipping Ring poll.")
            return

        def _save_token(tok: dict) -> None:
            RING_TOKEN_FILE.write_text(json.dumps(tok, indent=2))
            RING_TOKEN_FILE.chmod(0o600)

        auth = None
        try:
            token = json.loads(RING_TOKEN_FILE.read_text())
            auth = Auth(RING_USER_AGENT, token, _save_token)
            ring = Ring(auth)
            await ring.async_create_session()
            await ring.async_update_data()
            devs = ring.devices()
            all_devs = list(devs["doorbots"]) + list(devs["stickup_cams"]) + list(devs["chimes"])

            for dev in all_devs:
                await dev.async_update_health_data()
                name = str(dev.name)
                family = str(dev.family)
                key = f"ring:{family}:{name}"
                rssi = dev.wifi_signal_strength
                rssi_cat = str(dev.wifi_signal_category or "").capitalize()
                online = rssi is not None

                try:
                    batt = dev.battery_life
                except NotImplementedError:
                    batt = None

                # Offline / Recovery alerts
                if online:
                    if key in self._alerted_down:
                        self._alerted_down.discard(key)
                        await self._send_ntfy(
                            f"Ring {name} Back Online",
                            f"Ring {name} reconnected (Wi-Fi: {rssi} dBm, {rssi_cat}).",
                            priority="default",
                            tags="white_check_mark,bell",
                        )
                else:
                    if key not in self._alerted_down:
                        self._alerted_down.add(key)
                        await self._send_ntfy(
                            f"Ring {name} Offline",
                            f"Ring {name} is reporting offline in Ring Cloud.",
                            priority="high",
                            tags="rotating_light,bell",
                        )

                # Low battery alerts
                low_batt = False
                if batt is not None:
                    try:
                        batt_num = int(batt)
                        if batt_num < self.ring_low_battery_pct:
                            low_batt = True
                            if key not in self._alerted_low_batt:
                                self._alerted_low_batt.add(key)
                                await self._send_ntfy(
                                    f"Ring {name} Low Battery",
                                    f"Ring {name} battery is at {batt_num}% (below {self.ring_low_battery_pct}%).",
                                    priority="default",
                                    tags="battery,bell",
                                )
                        elif batt_num >= self.ring_low_battery_pct + 5:
                            self._alerted_low_batt.discard(key)
                    except (TypeError, ValueError):
                        pass

                parts = []
                if not online:
                    parts.append("Offline")
                else:
                    if batt is not None:
                        parts.append(f"{batt}%")
                    if rssi_cat:
                        parts.append(rssi_cat)
                    elif rssi is not None:
                        parts.append(f"{rssi} dBm")
                    else:
                        parts.append("Online")

                self.devices[key] = {
                    "key": key,
                    "name": f"Ring {name}" if not name.lower().startswith("ring") else name,
                    "kind": "ring",
                    "family": family,
                    "online": online,
                    "battery": batt,
                    "wifi_rssi": rssi,
                    "wifi_category": rssi_cat,
                    "status_text": " · ".join(parts),
                    "alert": (not online) or low_batt,
                }
        except Exception as exc:
            logger.warning("Ring poll failed: %s", exc)
        finally:
            if auth is not None:
                try:
                    await auth.async_close()
                except Exception:
                    pass

    async def _loop(self) -> None:
        logger.info("NetworkMonitor started (%d ping devices, ring=%s).", len(self.ping_devices), self.ring_enabled)
        while not self._stop_event.is_set():
            try:
                await self._poll_pings()
                now = time.monotonic()
                if self.ring_enabled and (now - self._last_ring_poll >= self.ring_interval_s or self._last_ring_poll == 0.0):
                    await self._poll_ring()
                    self._last_ring_poll = time.monotonic()
            except Exception as exc:
                logger.exception("NetworkMonitor loop error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.ping_interval_s)
            except asyncio.TimeoutError:
                pass

    async def start(self) -> None:
        if not self.enabled or self._task is not None:
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="network_monitor")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def get_state(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "gateway_up": self.gateway_up,
            "devices": list(self.devices.values()),
        }
