#!/usr/bin/env python3
"""Unified async hardware lifecycle wrapper and read-only CLI status tool for HA.

CLI usage (inside ~/ha with venv active — strictly read-only):
  python -m drivers.manager           # Live read-only snapshot across all devices
  python -m drivers.manager --mock    # Mock snapshot (zero network packets)
  python -m drivers.manager --json    # Full sanitized state JSON
"""

from __future__ import annotations

import argparse
import asyncio
import os
import copy
import json
import logging
from pathlib import Path
import sys
import time
from typing import Any, Awaitable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from drivers.ac_driver import AirconDriver
from drivers.bar_lights import BarLightsDriver
from drivers.base import (
    DEFAULT_CONFIG_PATH,
    StateHub,
    load_local_keys,
    load_raw_config,
    utc_now_iso,
)
from drivers.plugs import PlugsDriver
from drivers.pool_table_lights import PoolTableLightsDriver
from drivers.yamaha import YamahaDriver
from drivers.mc20 import MC20Driver
from drivers.navidrome import NavidromeDriver
from drivers.spotify import SpotifyDriver
from drivers.firetv import FireTVDriver
from drivers.bartv import BarTVDriver
from drivers.broadlink import BroadlinkDriver

logger = logging.getLogger("ha.drivers.manager")


class HardwareManager:
    """Owns the shared StateHub and coordinates start/stop/refresh for all drivers."""

    def __init__(
        self,
        config_path: Path = DEFAULT_CONFIG_PATH,
        *,
        force_mock: bool = False,
        hub: StateHub | None = None, on_event: Any = None) -> None:
        self._on_event = on_event
        self.config_path = Path(config_path)
        self.force_mock = bool(force_mock)
        self.hub = hub if hub is not None else StateHub()

        cfg = load_raw_config(self.config_path)
        if self.force_mock:
            try:
                local_keys = load_local_keys(cfg, self.config_path)
            except FileNotFoundError:
                local_keys = {}
        else:
            local_keys = load_local_keys(cfg, self.config_path)

        self.integrations: dict[str, Any] = copy.deepcopy(cfg.get("integrations") or {})

        bar_cfg = copy.deepcopy(cfg.get("bar_lights") or {})
        pool_cfg = copy.deepcopy(cfg.get("pool_table_bulbs") or {})
        ac_cfg = copy.deepcopy(cfg.get("aircon") or {})
        yamaha_cfg = copy.deepcopy(cfg.get("yamaha") or {})
        plugs_cfg = copy.deepcopy(cfg.get("plugs") or {})
        plug_defaults = copy.deepcopy(cfg.get("plug_defaults") or {})
        if self.force_mock:
            bar_cfg["mock"] = True
            pool_cfg["mock"] = True
            ac_cfg["mock"] = True
            yamaha_cfg["mock"] = True

        self.bar_lights = BarLightsDriver(bar_cfg, local_keys, hub=self.hub)
        self.pool_table_lights = PoolTableLightsDriver(pool_cfg, local_keys, hub=self.hub)
        self.plugs = PlugsDriver(
            plugs_cfg,
            plug_defaults,
            local_keys,
            hub=self.hub,
            force_mock=self.force_mock,
        )
        self.aircon = AirconDriver(ac_cfg, hub=self.hub)
        self.yamaha = YamahaDriver(yamaha_cfg, hub=self.hub)
        mc20_cfg = copy.deepcopy(cfg.get("mc20") or {})
        self.mc20 = MC20Driver(mc20_cfg, yamaha_host=str(yamaha_cfg.get("host", "10.1.1.142")))
        nd_cfg = copy.deepcopy(cfg.get("navidrome") or {})
        self.navidrome = NavidromeDriver(nd_cfg, yamaha=self.yamaha, mc20=self.mc20)
        self._last_yamaha_main_on = None
        self._last_yamaha_zone2_on = None
        self.yamaha.on_state_change = self._on_yamaha_state_change
        self.spotify = SpotifyDriver(token_path=Path(__file__).resolve().parent.parent / 'spotify_tokens.json')
        self.firetv = FireTVDriver(ip=str((cfg.get('firetv') or {}).get('ip', '10.1.1.122')))
        bl_cfg = cfg.get('broadlink') or {}
        self.broadlink = BroadlinkDriver(
            ip=str(bl_cfg.get('ip', '10.1.1.199')),
            enabled=bool(bl_cfg.get('enabled', True)),
            mock=bool(bl_cfg.get('mock', False)),
        )
        self.bartv = BarTVDriver(
            ip=str((cfg.get('bartv') or {}).get('ip', '10.1.1.169')),
            broadlink=self.broadlink,
        )

        self._lifecycle_lock = asyncio.Lock()
        self._started = False
        self._started_at: str | None = None
        self._startup_errors: dict[str, str] = {}

    @property
    def started(self) -> bool:
        return self._started

    async def _run_start(self, domain: str, awaitable: Awaitable[Any]) -> None:
        try:
            await awaitable
        except Exception as exc:
            logger.exception("Driver '%s' failed during startup", domain)
            self._startup_errors[domain] = f"{type(exc).__name__}: {exc}"

    async def _retry_start(self, domain: str, awaitable: Awaitable[Any]) -> None:
        try:
            await awaitable
        except Exception as exc:
            logger.exception("Driver '%s' failed during startup retry", domain)
            self._startup_errors[domain] = f"{type(exc).__name__}: {exc}"
        else:
            if domain in self._startup_errors:
                del self._startup_errors[domain]
                logger.info("Driver '%s' recovered after previous startup failure.", domain)

    async def _run_stop(self, domain: str, awaitable: Awaitable[Any]) -> None:
        try:
            await awaitable
        except Exception:
            logger.exception("Driver '%s' raised during shutdown", domain)

    async def _run_refresh(self, domain: str, awaitable: Awaitable[Any]) -> None:
        try:
            await awaitable
        except Exception:
            logger.exception("Driver '%s' failed during refresh", domain)

    async def _stop_all(self) -> None:
        await asyncio.gather(
            self._run_stop("bar_lights", asyncio.to_thread(self.bar_lights.stop)),
            self._run_stop("pool_table_lights", asyncio.to_thread(self.pool_table_lights.stop)),
            self._run_stop("plugs", asyncio.to_thread(self.plugs.stop)),
            self._run_stop("aircon", self.aircon.stop()),
            self._run_stop("yamaha", self.yamaha.stop()),
        )

    def _on_yamaha_state_change(self, snap: dict) -> None:
        if not snap or not snap.get("online"):
            return
        zones = snap.get("zones") or {}

        # 1. Main Zone -> SpecAnalyser auto-sync
        main = zones.get("main") or {}
        power = str(main.get("power") or "").strip().lower()
        main_on = bool(main.get("on")) or power == "on"
        prev_main = self._last_yamaha_main_on
        self._last_yamaha_main_on = main_on
        if prev_main is not None and main_on != prev_main:
            if "spec_analyser" in getattr(self.plugs, "slugs", ()):
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(self._sync_spec_analyser(main_on), name="sync-spec-analyser")
                except RuntimeError:
                    pass

        # 2. Zone 2 ON -> Standby -> Fosi HT4S auto-off
        z2 = zones.get("zone2") or {}
        z2_power = str(z2.get("power") or "").strip().lower()
        z2_on = bool(z2.get("on")) or z2_power == "on"
        prev_z2 = self._last_yamaha_zone2_on
        self._last_yamaha_zone2_on = z2_on
        if prev_z2 is True and not z2_on:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._auto_off_fosi(), name="auto-off-fosi")
            except RuntimeError:
                pass

    async def _sync_spec_analyser(self, on: bool) -> None:
        try:
            err = await asyncio.to_thread(self.plugs.set_power, "spec_analyser", on)
            if err:
                logger.warning("SpecAnalyser auto-sync (%s) failed: %s", on, err)
            else:
                logger.info("SpecAnalyser auto-synced to %s (Yamaha Main Zone)", "ON" if on else "OFF")
        except Exception as exc:
            logger.warning("SpecAnalyser auto-sync (%s) error: %s", on, exc)

    async def _auto_off_fosi(self) -> None:
        if not getattr(self, "broadlink", None) or not self.broadlink.enabled:
            return
        try:
            if self.broadlink.get_assumed_input("fosi_amp") == "optical":
                logger.info("Yamaha Zone 2 OFF -> skipping Fosi auto-off (Fosi is on Optical for Bar TV)")
                return
            res = await asyncio.to_thread(self.broadlink.ensure_power, "fosi_amp", False)
            logger.info("Yamaha Zone 2 OFF -> Fosi auto-off: %s", res)
        except Exception as exc:
            logger.warning("Yamaha Zone 2 OFF -> Fosi auto-off error: %s", exc)

    async def _ping_host(self, ip: str) -> bool:
        try:
            proc = await asyncio.create_subprocess_exec(
                "ping", "-c", "1", "-W", "1", ip,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                rc = await asyncio.wait_for(proc.wait(), timeout=2.5)
                return rc == 0
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return False
        except Exception as exc:
            logger.debug("Media TV ping error for %s: %s", ip, exc)
            return False

    async def _check_tcp_port(self, ip: str, port: int, timeout: float = 1.5) -> bool:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(ip, port),
                timeout=timeout,
            )
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            return True
        except Exception:
            return False

    async def _watch_media_tv(self) -> None:
        ip = os.getenv("MEDIA_TV_IP", "10.1.1.179").strip()
        if not ip:
            return
        port = int(os.getenv("MEDIA_TV_PORT", "8001"))
        poll_sec = 5.0
        hit_threshold = 3
        miss_threshold = 2
        tv_on: bool | None = None
        hits = 0
        misses = 0
        logger.info(
            "Media TV watcher started for %s:%d (poll=%.0fs, on_debounce=%d hits, off_debounce=%d misses)",
            ip,
            port,
            poll_sec,
            hit_threshold,
            miss_threshold,
        )
        try:
            while self._started:
                alive = (await self._ping_host(ip)) and (await self._check_tcp_port(ip, port))
                if tv_on is None:
                    # Seed initial state on startup without triggering
                    tv_on = alive
                    hits = 0
                    misses = 0
                    logger.info("Media TV initial state (%s:%d): %s", ip, port, "ON" if tv_on else "OFF")
                elif alive:
                    misses = 0
                    if not tv_on:
                        hits += 1
                        if hits >= hit_threshold:
                            tv_on = True
                            hits = 0
                            logger.info("Media TV (%s:%d) transitioned OFF -> ON", ip, port)
                            try:
                                snap = self.yamaha.get_state() if hasattr(self.yamaha, "get_state") else {}
                                main = (snap.get("zones") or {}).get("main") or {}
                                power = str(main.get("power") or "").strip().lower()
                                main_on = bool(main.get("on")) or power == "on"
                                if not main_on:
                                    logger.info("RX-V6A Main Zone is OFF; powering on for Media TV")
                                    await self.yamaha.set_power("main", True)
                                    if self._on_event:
                                        try:
                                            self._on_event(
                                                "media_tv_auto_wake",
                                                "yamaha:main",
                                                f"Media TV ({ip}:{port}) OFF -> ON; powered on RX-V6A Main Zone",
                                            )
                                        except Exception as log_exc:
                                            logger.debug("Failed to log media_tv_auto_wake event: %s", log_exc)
                                else:
                                    logger.info("RX-V6A Main Zone already ON; no action needed")
                            except Exception as exc:
                                logger.warning("Media TV watcher failed to power on RX-V6A: %s", exc)
                else:
                    hits = 0
                    if tv_on:
                        misses += 1
                        if misses >= miss_threshold:
                            tv_on = False
                            misses = 0
                            logger.info("Media TV (%s:%d) transitioned ON -> OFF", ip, port)
                await asyncio.sleep(poll_sec)
        except asyncio.CancelledError:
            logger.info("Media TV watcher stopped.")
            raise

    async def start(self, connect_now: bool = True) -> dict[str, Any]:
        """Start all hardware drivers concurrently and return the initial snapshot."""
        async with self._lifecycle_lock:
            if self._started:
                return self.get_state()
            self._startup_errors.clear()
            try:
                await asyncio.gather(
                    self._run_start(
                        "bar_lights",
                        asyncio.to_thread(self.bar_lights.start, connect_now=connect_now),
                    ),
                    self._run_start(
                        "pool_table_lights",
                        asyncio.to_thread(self.pool_table_lights.start, connect_now=connect_now),
                    ),
                    self._run_start(
                        "plugs",
                        asyncio.to_thread(self.plugs.start, poll_now=connect_now),
                    ),
                    self._run_start(
                        "aircon",
                        self.aircon.start(poll_now=connect_now),
                    ),
                    self._run_start(
                        "yamaha",
                        self.yamaha.start(poll_now=connect_now),
                    ),
                )
            except BaseException:
                await self._stop_all()
                raise
            self._started = True
            if os.getenv("MEDIA_TV_IP", "10.1.1.179").strip():
                self._media_tv_task = asyncio.create_task(self._watch_media_tv(), name="watch-media-tv")
            self._started_at = utc_now_iso()
            logger.info("HardwareManager ready: %s", self.get_health())
            return self.get_state()

    async def stop(self) -> None:
        """Stop all hardware drivers concurrently and close open sockets."""
        async with self._lifecycle_lock:
            if not self._started:
                return
            self._started = False
            tv_task = getattr(self, "_media_tv_task", None)
            if tv_task and not tv_task.done():
                tv_task.cancel()
                try:
                    await tv_task
                except asyncio.CancelledError:
                    pass
            self._media_tv_task = None
            await self._stop_all()
            logger.info("HardwareManager stopped.")

    async def __aenter__(self) -> HardwareManager:
        await self.start(connect_now=True)
        return self

    async def __aexit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        await self.stop()

    async def refresh_all(self, force_reconnect: bool = False) -> dict[str, Any]:
        """Poll every started driver concurrently and retry any failed startup."""
        if not self._started:
            raise RuntimeError("HardwareManager is not started.")
        tasks: list[Awaitable[None]] = []
        if "bar_lights" in self._startup_errors:
            tasks.append(
                self._retry_start(
                    "bar_lights",
                    asyncio.to_thread(self.bar_lights.start, connect_now=True),
                )
            )
        else:
            tasks.append(
                self._run_refresh(
                    "bar_lights",
                    asyncio.to_thread(self.bar_lights.refresh_all, force_reconnect=force_reconnect),
                )
            )
        if "pool_table_lights" in self._startup_errors:
            tasks.append(
                self._retry_start(
                    "pool_table_lights",
                    asyncio.to_thread(self.pool_table_lights.start, connect_now=True),
                )
            )
        else:
            tasks.append(
                self._run_refresh(
                    "pool_table_lights",
                    asyncio.to_thread(self.pool_table_lights.refresh_all, force_reconnect=force_reconnect),
                )
            )
        if "plugs" in self._startup_errors:
            tasks.append(
                self._retry_start(
                    "plugs",
                    asyncio.to_thread(self.plugs.start, poll_now=True),
                )
            )
        else:
            tasks.append(
                self._run_refresh("plugs", asyncio.to_thread(self.plugs.refresh_all))
            )
        if "aircon" in self._startup_errors:
            tasks.append(
                self._retry_start(
                    "aircon",
                    self.aircon.start(poll_now=True),
                )
            )
        else:
            tasks.append(
                self._run_refresh(
                    "aircon",
                    self.aircon.refresh(force_reconnect=force_reconnect),
                )
            )
        if "yamaha" in self._startup_errors:
            tasks.append(
                self._retry_start(
                    "yamaha",
                    self.yamaha.start(poll_now=True),
                )
            )
        else:
            tasks.append(
                self._run_refresh(
                    "yamaha",
                    self.yamaha.refresh(),
                )
            )
        if tasks:
            await asyncio.gather(*tasks)
        return self.get_state()

    def get_state(self) -> dict[str, Any]:
        """Return the full cached state snapshot across all hardware domains."""
        return {
            "ts_utc": utc_now_iso(),
            "started": self._started,
            "started_at": self._started_at,
            "mock": self.force_mock,
            "startup_errors": dict(self._startup_errors),
            "bar_lights": self.bar_lights.get_state(),
            "pool_table_lights": self.pool_table_lights.get_state(),
            "plugs": self.plugs.get_state(),
            "aircon": self.aircon.get_state(),
            "yamaha": self.yamaha.get_state(),
            "mc20": self.mc20.get_state(),
        }

    def get_health(self) -> dict[str, Any]:
        """Return compact online counts suitable for /health checks and logs."""
        bar = self.bar_lights.get_state()
        pool = self.pool_table_lights.get_state()
        plugs = self.plugs.get_state()
        ac = self.aircon.get_state()
        yamaha = self.yamaha.get_state()
        return {
            "started": self._started,
            "subscribers": self.hub.subscriber_count,
            "startup_errors": dict(self._startup_errors),
            "bar_lights": f"{bar['online_count']}/{bar['total_count']}",
            "pool_table_lights": f"{pool['online_count']}/{pool['total_count']}",
            "plugs": f"{plugs['online_count']}/{plugs['total_count']} (+{plugs['spare_count']} spares)",
            "aircon": "online" if ac["online"] else "offline",
            "yamaha": "online" if yamaha["online"] else "offline",
        }


def _fmt_opt(value: Any, suffix: str = "", decimals: int | None = None) -> str:
    if value is None:
        return "-"
    if decimals is not None and isinstance(value, (int, float)):
        return f"{value:.{decimals}f}{suffix}"
    return f"{value}{suffix}"


def _fmt_runtime(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    hours, rem = divmod(max(0, int(seconds)), 3600)
    return f"{hours}h {rem // 60:02d}m"


def _print_summary(state: dict[str, Any], elapsed_ms: float) -> None:
    tag = "MOCK" if state["mock"] else "LIVE (read-only)"
    print(f"HardwareManager snapshot [{tag}] completed in {elapsed_ms:.0f} ms")
    if state["startup_errors"]:
        print("\nStartup errors:")
        for domain, err in state["startup_errors"].items():
            print(f"  - {domain}: {err}")

    bar = state["bar_lights"]
    print(f"\nBar Downlights ({bar['online_count']}/{bar['total_count']} online, any_on={bar['any_on']}):")
    for b in bar["bulbs"]:
        if not b["online"]:
            detail = f"OFFLINE — {b['last_error']}"
        elif not b["on"]:
            detail = f"OFF (saved mode={b['mode']})"
        elif b["mode"] == "white":
            detail = f"ON  white   bri={_fmt_opt(b['brightness'])}  ct={_fmt_opt(b['colour_temp'])}"
        elif b["mode"] == "colour":
            detail = f"ON  colour  hsv={b['hsv']}"
        else:
            detail = f"ON  mode={b['mode']}"
        print(f"  [{b['slot']}] {b['name']:<8} {detail}")

    plugs = state["plugs"]
    print(
        f"\nSmart Plugs ({plugs['online_count']}/{plugs['total_count']} online, "
        f"{plugs['spare_count']} spares, total={plugs['total_power_w']:.1f} W):"
    )
    for p in plugs["plugs"]:
        lock_tag = " [LOCKED]" if p["locked"] else ""
        if not p["online"]:
            detail = f"OFFLINE — {p['last_error']}"
        else:
            pwr = "ON " if p["on"] else "OFF"
            meter = ""
            if p["metering"]:
                meter = (
                    f"  {_fmt_opt(p['power_w'], ' W', 1):>7} | "
                    f"{_fmt_opt(p['voltage_v'], ' V', 1):>7} | "
                    f"{_fmt_opt(p['current_ma'], ' mA'):>6}"
                )
            detail = f"{pwr}{meter}  relay={_fmt_opt(p['relay_status'])}"
        print(f"  {p['slug']:<8} {p['name']:<26}{lock_tag} {detail}")

    ac = state["aircon"]
    print(f"\n{ac['name']} ({ac['model'] or 'ECHONET Lite'}):")
    if not ac["online"]:
        print(f"  OFFLINE — {ac['last_error']}")
    else:
        pwr = "ON" if ac["on"] else "OFF"
        print(
            f"  {pwr} | mode={_fmt_opt(ac['mode'])} | set={_fmt_opt(ac['setpoint'], '°C')} | "
            f"in={_fmt_opt(ac['indoor_temp'], '°C')} | out={_fmt_opt(ac['outdoor_temp'], '°C')} | "
            f"fan={_fmt_opt(ac['fan_speed'])}"
        )
        print(
            f"  vane_v={_fmt_opt(ac['vertical_vane_key'])} | "
            f"vane_h={_fmt_opt(ac['horizontal_vane_key'])} | "
            f"swing={_fmt_opt(ac['swing'])} | "
            f"energy={_fmt_opt(ac['energy_kwh'], ' kWh', 1)} | "
            f"runtime={_fmt_runtime(ac['runtime_sec'])} | "
            f"fault={ac['fault']}"
        )

    ym = state.get("yamaha") or {}
    print(f"\nYamaha RX-V6A ({ym.get('host', '-')}):")
    if not ym.get("online"):
        print(f"  OFFLINE — {ym.get('last_error')}")
    else:
        for zkey in ("main", "zone2"):
            z = (ym.get("zones") or {}).get(zkey) or {}
            pwr = "ON " if z.get("on") else "OFF"
            mute = " [MUTED]" if z.get("mute") else ""
            print(
                f"  {zkey:<6} {pwr} | vol={z.get('volume_display', 0.0):.1f}{mute} | "
                f"input={z.get('input_text') or z.get('input') or '-'}"
            )
        np = ym.get("now_playing") or {}
        if np.get("title"):
            print(f"  SUB/WAVE: {np.get('artist')} - {np.get('title')} ({np.get('show')})")


async def _async_main(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    async with HardwareManager(config_path=args.config, force_mock=args.mock) as mgr:
        state = mgr.get_state()
        elapsed_ms = (time.monotonic() - t0) * 1000.0
    if args.json:
        print(json.dumps(state, indent=2))
    else:
        _print_summary(state, elapsed_ms)
    return 1 if state["startup_errors"] else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only hardware status check for HA drivers.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Path to config.yaml.")
    parser.add_argument("--mock", action="store_true", help="Run in mock mode without touching hardware.")
    parser.add_argument("--json", action="store_true", help="Print the sanitized combined JSON state.")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    return asyncio.run(_async_main(args))


if __name__ == "__main__":
    sys.exit(main())
