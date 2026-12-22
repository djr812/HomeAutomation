"""Local Broadlink RM4 Pro (IR/RF) driver."""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import broadlink

logger = logging.getLogger(__name__)

DEFAULT_CODES_FILE = Path(__file__).resolve().parent.parent / "data" / "broadlink_codes.json"


class BroadlinkDriver:
    """Thread-safe local LAN driver for Broadlink RM4 Pro."""

    def __init__(
        self,
        ip: str = "10.1.1.199",
        enabled: bool = True,
        mock: bool = False,
        codes_file: str | Path | None = None,
        timeout: float = 5.0,
    ) -> None:
        self.ip = ip
        self.enabled = enabled
        self.mock = mock
        self.timeout = timeout
        self.codes_file = Path(codes_file) if codes_file else DEFAULT_CODES_FILE

        self._lock = threading.Lock()
        self._dev: Any = None
        self._codes: dict[str, Any] = {}
        self._last_command: dict[str, Any] | None = None
        self._last_error: str | None = None

        self.reload_codes()

    def reload_codes(self) -> dict[str, Any]:
        """Reload learned IR/RF codes from disk."""
        with self._lock:
            if self.codes_file.exists():
                self._codes = json.loads(self.codes_file.read_text(encoding="utf-8"))
            else:
                self._codes = {}
            return self._codes

    def _ensure_connected(self, force: bool = False) -> Any:
        """Connect and authenticate to the RM4 Pro (caller holds self._lock)."""
        if self._dev is not None and not force:
            return self._dev
        dev = broadlink.hello(self.ip, timeout=int(self.timeout))
        dev.auth()
        self._dev = dev
        self._last_error = None
        return self._dev

    def list_devices(self) -> dict[str, dict[str, Any]]:
        """Return available devices and their learned command names (without raw payloads)."""
        return {
            dev_key: {
                "protocol": info.get("protocol", "ir"),
                "commands": list(info.get("commands", {}).keys()),
            }
            for dev_key, info in self._codes.items()
        }

    def get_state(self) -> dict[str, Any]:
        """Return lightweight status for WebSocket / API snapshots (zero network I/O)."""
        return {
            "enabled": self.enabled,
            "mock": self.mock,
            "ip": self.ip,
            "connected": self._dev is not None,
            "devices": self.list_devices(),
            "last_command": self._last_command,
            "last_error": self._last_error,
        }

    def send_command(
        self,
        device_key: str,
        command_key: str,
        repeat: int = 1,
    ) -> dict[str, Any]:
        """Transmit a learned IR/RF command with 1 automatic reconnect retry."""
        if not self.enabled:
            return {"ok": False, "error": "Broadlink driver is disabled."}

        repeat = max(1, min(int(repeat), 10))

        with self._lock:
            b64 = self._codes.get(device_key, {}).get("commands", {}).get(command_key)
            if not b64:
                return {
                    "ok": False,
                    "error": f"Unknown command '{device_key}.{command_key}'.",
                }

            if self.mock:
                self._last_command = {
                    "device": device_key,
                    "command": command_key,
                    "repeat": repeat,
                    "ts": time.time(),
                }
                return {"ok": True, "mock": True, "device": device_key, "command": command_key}

            packet = base64.b64decode(b64)
            last_exc: Exception | None = None

            for attempt in range(2):
                try:
                    dev = self._ensure_connected(force=(attempt > 0))
                    for i in range(repeat):
                        dev.send_data(packet)
                        if i < repeat - 1:
                            time.sleep(0.15)
                    self._last_error = None
                    self._last_command = {
                        "device": device_key,
                        "command": command_key,
                        "repeat": repeat,
                        "ts": time.time(),
                    }
                    return {
                        "ok": True,
                        "device": device_key,
                        "command": command_key,
                        "repeat": repeat,
                    }
                except Exception as exc:
                    last_exc = exc
                    self._dev = None
                    logger.warning(
                        "Broadlink send failed (attempt %d/2) for %s.%s: %s",
                        attempt + 1,
                        device_key,
                        command_key,
                        exc,
                    )

            self._last_error = str(last_exc)
            return {"ok": False, "error": str(last_exc)}
