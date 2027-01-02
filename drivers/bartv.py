"""Kogan Bar Android TV driver via androidtvremote2."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from androidtvremote2 import AndroidTVRemote

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent


class BarTVDriver:
    def __init__(
        self,
        ip: str = "10.1.1.169",
        certfile: str | Path | None = None,
        keyfile: str | Path | None = None,
        broadlink: Any = None,
    ) -> None:
        self.ip = ip
        self.certfile = str(certfile or (BASE_DIR / "bartv_cert.pem"))
        self.keyfile = str(keyfile or (BASE_DIR / "bartv_key.pem"))
        self._broadlink = broadlink
        self._remote: AndroidTVRemote | None = None
        self._lock = asyncio.Lock()
        self._last_error: str | None = None

    def _schedule_fosi_optical(self) -> None:
        if not self._broadlink or not getattr(self._broadlink, "enabled", False):
            return
        async def _run() -> None:
            try:
                res = await asyncio.to_thread(
                    self._broadlink.ensure_power_and_input, "fosi_amp", "optical", 2.5
                )
                logger.info("BarTV ON -> Fosi Optical sync: %s", res)
            except Exception as exc:
                logger.warning("BarTV ON -> Fosi Optical sync failed: %r", exc)
        try:
            asyncio.get_running_loop().create_task(_run(), name="bartv-fosi-optical")
        except RuntimeError:
            pass

    def _schedule_fosi_off_if_optical(self) -> None:
        if not self._broadlink or not getattr(self._broadlink, "enabled", False):
            return
        async def _run() -> None:
            try:
                cur_in = self._broadlink.get_assumed_input("fosi_amp")
                if cur_in != "optical":
                    logger.info("BarTV OFF -> skipping Fosi auto-off (Fosi input is %r)", cur_in)
                    return
                res = await asyncio.to_thread(self._broadlink.ensure_power, "fosi_amp", False)
                logger.info("BarTV OFF -> Fosi auto-off: %s", res)
            except Exception as exc:
                logger.warning("BarTV OFF -> Fosi auto-off failed: %r", exc)
        try:
            asyncio.get_running_loop().create_task(_run(), name="bartv-fosi-off")
        except RuntimeError:
            pass

    async def _send_ir_fallback(self, command: str) -> dict[str, Any]:
        if not self._broadlink or not getattr(self._broadlink, "enabled", False):
            raise RuntimeError("Broadlink IR fallback unavailable")
        res = await asyncio.to_thread(self._broadlink.send_command, "kogan_tv", command)
        if not res.get("ok"):
            raise RuntimeError(res.get("error", f"Broadlink IR '{command}' failed"))
        return res

    def _certs_exist(self) -> bool:
        return Path(self.certfile).is_file() and Path(self.keyfile).is_file()

    def _drop_remote(self) -> None:
        if self._remote is not None:
            try:
                self._remote.disconnect()
            except Exception:
                pass
            self._remote = None

    async def _ensure_connected(
        self,
        force_new: bool = False,
        timeout: float = 10.0,
    ) -> AndroidTVRemote:
        if not self._certs_exist():
            raise RuntimeError("Bar TV pairing certs missing (bartv_cert.pem / bartv_key.pem).")
        if force_new:
            self._drop_remote()
        proto = getattr(self._remote, "_remote_message_protocol", None) if self._remote else None
        transport = getattr(proto, "transport", None) if proto else None
        if self._remote is None or proto is None or (transport is not None and transport.is_closing()):
            self._drop_remote()
            remote = AndroidTVRemote(
                client_name="Casa Rogers HA",
                certfile=self.certfile,
                keyfile=self.keyfile,
                host=self.ip,
            )
            await asyncio.wait_for(remote.async_connect(), timeout=timeout)
            await asyncio.sleep(0.5)
            self._remote = remote
        return self._remote

    async def stop(self) -> None:
        self._drop_remote()

    def _state_dict(self, r: AndroidTVRemote) -> dict[str, Any]:
        return {
            "online": True,
            "is_on": bool(r.is_on),
            "current_app": r.current_app or "",
            "ip": self.ip,
            "last_error": None,
        }

    async def get_status(self) -> dict[str, Any]:
        async with self._lock:
            try:
                r = await self._ensure_connected(timeout=2.0)
                self._last_error = None
                return self._state_dict(r)
            except Exception as exc:
                self._last_error = repr(exc)
                logger.warning("BarTV status failed: %r", exc)
                self._drop_remote()
                return {
                    "online": False,
                    "is_on": False,
                    "current_app": "",
                    "ip": self.ip,
                    "last_error": repr(exc),
                }

    async def set_power(self, on: bool, sync_fosi: bool = False) -> dict[str, Any]:
        async with self._lock:
            has_ir = bool(self._broadlink and getattr(self._broadlink, "enabled", False))
            attempts = 1 if has_ir else 2
            last_exc: Exception | None = None
            for attempt in range(attempts):
                try:
                    r = await asyncio.wait_for(
                        self._ensure_connected(force_new=(attempt > 0)),
                        timeout=2.5 if has_ir else 10.0,
                    )
                    if bool(r.is_on) != bool(on):
                        r.send_key_command("POWER")
                        await asyncio.sleep(1.5 if on else 0.8)
                    self._last_error = None
                    if on:
                        if sync_fosi:
                            self._schedule_fosi_optical()
                    else:
                        self._schedule_fosi_off_if_optical()
                    return self._state_dict(r)
                except Exception as exc:
                    last_exc = exc
                    logger.warning("BarTV set_power(%s) attempt %d failed: %r", on, attempt + 1, exc)
                    self._drop_remote()
                    if attempt + 1 < attempts:
                        await asyncio.sleep(0.6)
            if has_ir:
                logger.warning("BarTV set_power(%s) falling back to Broadlink IR", on)
                await self._send_ir_fallback("power")
                await asyncio.sleep(0.5)
                self._last_error = None
                if on:
                    if sync_fosi:
                        self._schedule_fosi_optical()
                else:
                    self._schedule_fosi_off_if_optical()
                return {"ip": self.ip, "online": True, "is_on": bool(on), "via": "broadlink_ir"}
            assert last_exc is not None
            raise last_exc

    async def mute(self) -> dict[str, Any]:
        async with self._lock:
            has_ir = bool(self._broadlink and getattr(self._broadlink, "enabled", False))
            attempts = 1 if has_ir else 2
            last_exc: Exception | None = None
            for attempt in range(attempts):
                try:
                    r = await asyncio.wait_for(
                        self._ensure_connected(force_new=(attempt > 0)),
                        timeout=2.5 if has_ir else 10.0,
                    )
                    r.send_key_command("VOLUME_MUTE")
                    await asyncio.sleep(0.3)
                    self._last_error = None
                    return self._state_dict(r)
                except Exception as exc:
                    last_exc = exc
                    logger.warning("BarTV mute attempt %d failed: %r", attempt + 1, exc)
                    self._drop_remote()
                    if attempt + 1 < attempts:
                        await asyncio.sleep(0.6)
            if has_ir:
                logger.warning("BarTV mute falling back to Broadlink IR")
                await self._send_ir_fallback("mute")
                await asyncio.sleep(0.3)
                self._last_error = None
                return {"ip": self.ip, "online": True, "via": "broadlink_ir"}
            assert last_exc is not None
            raise last_exc

    async def source(self) -> dict[str, Any]:
        async with self._lock:
            await self._send_ir_fallback("source")
            await asyncio.sleep(0.3)
            self._last_error = None
            return {"ip": self.ip, "online": True, "via": "broadlink_ir"}

    async def send_key(self, key: str) -> dict[str, Any]:
        key = key.strip().upper()
        async with self._lock:
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    r = await self._ensure_connected()
                    r.send_key_command(key)
                    self._last_error = None
                    return {"ip": self.ip, "online": True, "key": key, "via": "network"}
                except Exception as exc:
                    last_exc = exc
                    self._drop_remote()
                    if attempt == 0:
                        await asyncio.sleep(0.5)
            assert last_exc is not None
            raise last_exc

    async def tune_channel(self, channel: str) -> dict[str, Any]:
        digits = "".join(ch for ch in str(channel) if ch.isdigit())
        if not digits:
            raise ValueError("Channel must contain digits")
        async with self._lock:
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    r = await self._ensure_connected()
                    for idx, d in enumerate(digits):
                        if idx > 0:
                            await asyncio.sleep(0.4)
                        r.send_key_command(d)
                    self._last_error = None
                    prev = getattr(self, "_current_channel", None)
                    if prev and prev != digits:
                        self._previous_channel = prev
                    self._current_channel = digits
                    return {"ip": self.ip, "online": True, "channel": digits, "via": "network"}
                except Exception as exc:
                    last_exc = exc
                    self._drop_remote()
                    if attempt == 0:
                        await asyncio.sleep(0.5)
            assert last_exc is not None
            raise last_exc

    async def last_channel(self) -> dict[str, Any]:
        prev = getattr(self, "_previous_channel", None)
        if prev:
            return await self.tune_channel(prev)
        return {"ip": self.ip, "online": True, "channel": None, "note": "Tune 2 channels first"}

    async def launch_dtv(self) -> dict[str, Any]:
        async with self._lock:
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    r = await self._ensure_connected()
                    r.send_launch_app_command("content://android.media.tv/channel")
                    self._last_error = None
                    return {"ip": self.ip, "online": True, "input": "dtv", "via": "network"}
                except Exception as exc:
                    last_exc = exc
                    self._drop_remote()
                    if attempt == 0:
                        await asyncio.sleep(0.5)
            assert last_exc is not None
            raise last_exc
