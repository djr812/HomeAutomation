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

    async def _ensure_connected(self) -> AndroidTVRemote:
        if not self._certs_exist():
            raise RuntimeError("Bar TV pairing certs missing (bartv_cert.pem / bartv_key.pem).")
        if self._remote is None:
            self._remote = AndroidTVRemote(
                client_name="Casa Rogers HA",
                certfile=self.certfile,
                keyfile=self.keyfile,
                host=self.ip,
            )
        if not self._remote.is_on and not getattr(self._remote, "_remote_message_protocol", None):
            await asyncio.wait_for(self._remote.async_connect(), timeout=6.0)
            await asyncio.sleep(0.5)
        elif getattr(self._remote, "_remote_message_protocol", None) is None:
            await asyncio.wait_for(self._remote.async_connect(), timeout=6.0)
            await asyncio.sleep(0.5)
        return self._remote

    async def stop(self) -> None:
        if self._remote is not None:
            try:
                self._remote.disconnect()
            except Exception:
                pass
            self._remote = None

    async def get_status(self) -> dict[str, Any]:
        async with self._lock:
            try:
                r = await self._ensure_connected()
                self._last_error = None
                return {
                    "online": True,
                    "is_on": bool(r.is_on),
                    "current_app": r.current_app or "",
                    "ip": self.ip,
                    "last_error": None,
                }
            except Exception as exc:
                self._last_error = str(exc)
                logger.warning("BarTV status failed: %s", exc)
                if self._remote is not None:
                    try:
                        self._remote.disconnect()
                    except Exception:
                        pass
                    self._remote = None
                return {
                    "online": False,
                    "is_on": False,
                    "current_app": "",
                    "ip": self.ip,
                    "last_error": str(exc),
                }

    async def set_power(self, on: bool) -> dict[str, Any]:
        async with self._lock:
            r = await self._ensure_connected()
            current = bool(r.is_on)
            if current != bool(on):
                r.send_key_command("POWER")
                await asyncio.sleep(2.5 if on else 1.5)
            return {
                "online": True,
                "is_on": bool(r.is_on),
                "current_app": r.current_app or "",
                "ip": self.ip,
                "last_error": None,
            }

    async def mute(self) -> dict[str, Any]:
        async with self._lock:
            r = await self._ensure_connected()
            r.send_key_command("VOLUME_MUTE")
            await asyncio.sleep(0.3)
            return {
                "online": True,
                "is_on": bool(r.is_on),
                "current_app": r.current_app or "",
                "ip": self.ip,
                "last_error": None,
            }
