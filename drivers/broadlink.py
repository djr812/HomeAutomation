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
        self._last_tx_ts: float = 0.0
        self._state_path = Path(__file__).resolve().parent.parent / "data" / "broadlink_state.json"
        self._assumed_state: dict[str, dict[str, Any]] = {}
        self._load_assumed_state()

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
            "assumed_state": dict(self._assumed_state),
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
                    gap = 0.30 - (time.monotonic() - self._last_tx_ts)
                    if gap > 0:
                        time.sleep(gap)
                    for i in range(repeat):
                        dev.send_data(packet)
                        self._last_tx_ts = time.monotonic()
                        if i < repeat - 1:
                            time.sleep(0.15)
                    self._last_error = None
                    self._last_command = {
                        "device": device_key,
                        "command": command_key,
                        "repeat": repeat,
                        "ts": time.time(),
                    }
                    self._record_command_state(device_key, command_key)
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

    def _load_assumed_state(self) -> None:
        try:
            if self._state_path.exists():
                self._assumed_state = json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:
            self._assumed_state = {}

    def _save_assumed_state(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps(self._assumed_state, indent=2) + "\n",
                encoding="utf-8",
            )
        except Exception:
            pass

    def _record_command_state(self, device: str, command: str) -> None:
        entry = self._assumed_state.setdefault(device, {})
        if command == "power":
            entry["power"] = not bool(entry.get("power", False))
            self._save_assumed_state()
        elif command == "on":
            entry["power"] = True
            self._save_assumed_state()
        elif command.startswith("input_"):
            entry["input"] = command.split("_", 1)[1]
            self._save_assumed_state()
        elif command == "off":
            entry["power"] = False
            self._save_assumed_state()
        elif command.startswith("speed_"):
            try:
                entry["speed"] = int(command.split("_", 1)[1])
            except (IndexError, ValueError):
                pass
            entry["power"] = True
            self._save_assumed_state()

    def get_assumed_power(self, device: str) -> bool:
        return bool(self._assumed_state.get(device, {}).get("power", False))

    def set_assumed_power(self, device: str, power: bool) -> dict[str, Any]:
        """Manually resync assumed power state WITHOUT sending IR/RF."""
        entry = self._assumed_state.setdefault(device, {})
        entry["power"] = bool(power)
        self._save_assumed_state()
        return {"ok": True, "device": device, "power": entry["power"]}

    def ensure_power(self, device: str, target_on: bool) -> dict[str, Any]:
        """Ensure device matches target_on; only fires IR toggle if state differs."""
        if not self.enabled:
            return {"ok": False, "skipped": True, "reason": "disabled"}
        current = self.get_assumed_power(device)
        if current == bool(target_on):
            return {"ok": True, "skipped": True, "device": device, "power": current}
        cmds = self._codes.get(device, {}).get("commands", {})
        if target_on and "on" in cmds:
            return self.send_command(device, "on")
        if (not target_on) and "off" in cmds:
            return self.send_command(device, "off")
        if "power" in cmds:
            return self.send_command(device, "power")
        return {"ok": False, "error": f"No power command for {device}"}

    def get_assumed_input(self, device: str) -> str | None:
        val = self._assumed_state.get(device, {}).get("input")
        return str(val).lower() if val else None

    def set_assumed_input(self, device: str, inp: str) -> dict[str, Any]:
        """Manually resync assumed input state WITHOUT sending IR/RF."""
        entry = self._assumed_state.setdefault(device, {})
        entry["input"] = str(inp).strip().lower()
        self._save_assumed_state()
        return {"ok": True, "device": device, "input": entry["input"]}

    def ensure_input(self, device: str, target_input: str) -> dict[str, Any]:
        """Ensure device matches target_input (e.g. 'optical' or 'line'); skips if already set."""
        if not self.enabled:
            return {"ok": False, "skipped": True, "reason": "disabled"}
        target = str(target_input).strip().lower()
        current = self.get_assumed_input(device)
        if current == target:
            return {"ok": True, "skipped": True, "device": device, "input": current}
        cmd = f"input_{target}"
        cmds = self._codes.get(device, {}).get("commands", {})
        if cmd in cmds:
            return self.send_command(device, cmd)
        return {"ok": False, "error": f"No input command '{cmd}' for {device}"}

    def ensure_power_and_input(
        self,
        device: str,
        target_input: str,
        wake_delay: float = 2.5,
    ) -> dict[str, Any]:
        """Power device on if needed (waiting wake_delay if it woke from off), then set input."""
        pwr = self.ensure_power(device, True)
        if not pwr.get("ok"):
            return pwr
        if not pwr.get("skipped") and wake_delay > 0:
            time.sleep(wake_delay)
        inp = self.ensure_input(device, target_input)
        return {"ok": bool(inp.get("ok")), "power": pwr, "input": inp}
