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
    ) -> None:
        self.ip = ip
        self.certfile = str(certfile or (BASE_DIR / "bartv_cert.pem"))
        self.keyfile = str(keyfile or (BASE_DIR / "bartv_key.pem"))
        self._remote: AndroidTVRemote | None = None
        self._lock = asyncio.Lock()
        self._last_error: str | None = None

    def _certs_exist(self) -> bool:
        return Path(self.certfile).is_file() and Path(self.keyfile).is_file()

    def _drop_remote(self) -> None:
        if self._remote is not None:
            try:
                self._remote.disconnect()
            except Exception:
                pass
            self._remote = None

    async def _ensure_connected(self, force_new: bool = False) -> AndroidTVRemote:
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
            await asyncio.wait_for(remote.async_connect(), timeout=10.0)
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
                r = await self._ensure_connected()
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

    async def set_power(self, on: bool) -> dict[str, Any]:
        async with self._lock:
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    r = await self._ensure_connected(force_new=(attempt > 0))
                    if bool(r.is_on) != bool(on):
                        r.send_key_command("POWER")
                        await asyncio.sleep(3.0 if on else 1.5)
                    self._last_error = None
                    return self._state_dict(r)
                except Exception as exc:
                    last_exc = exc
                    logger.warning("BarTV set_power(%s) attempt %d failed: %r", on, attempt + 1, exc)
                    self._drop_remote()
                    await asyncio.sleep(0.6)
            assert last_exc is not None
            raise last_exc

    async def mute(self) -> dict[str, Any]:
        async with self._lock:
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    r = await self._ensure_connected(force_new=(attempt > 0))
                    r.send_key_command("VOLUME_MUTE")
                    await asyncio.sleep(0.3)
                    self._last_error = None
                    return self._state_dict(r)
                except Exception as exc:
                    last_exc = exc
                    logger.warning("BarTV mute attempt %d failed: %r", attempt + 1, exc)
                    self._drop_remote()
                    await asyncio.sleep(0.6)
            assert last_exc is not None
            raise last_exc
