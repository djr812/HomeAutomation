"""Shared config loaders, Tuya HSV helpers, and a thread-safe StateHub for HA drivers."""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")


def utc_now_iso() -> str:
    """Return the current UTC timestamp as a whole-second ISO-8601 string."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def clamp_int(value: int | float, low: int, high: int) -> int:
    """Convert value to int and restrict it to the inclusive [low, high] range."""
    return max(low, min(high, int(round(value))))


def mask_dev_id(dev_id: str) -> str:
    """Return only the trailing 6 characters of a Tuya device ID for safe logging."""
    clean = str(dev_id or "").strip()
    if len(clean) <= 6:
        return "***"
    return f"...{clean[-6:]}"


def load_raw_config(config_path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """Load and parse HA's private config.yaml file."""
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Config file is empty or invalid YAML mapping: {config_path}")
    return data


def load_local_keys(
    config: dict[str, Any], config_path: Path = DEFAULT_CONFIG_PATH
) -> dict[str, str]:
    """Load {dev_id: local_key} entries from the TinyTuya devices_json file."""
    rel = str(config.get("app", {}).get("devices_json") or "devices.json").strip()
    devices_path = Path(rel)
    if not devices_path.is_absolute():
        devices_path = config_path.parent / devices_path
    if not devices_path.exists():
        raise FileNotFoundError(f"TinyTuya key file not found: {devices_path}")

    raw = json.loads(devices_path.read_text(encoding="utf-8"))
    entries = raw if isinstance(raw, list) else raw.get("devices", [])
    keys: dict[str, str] = {}
    for item in entries:
        if not isinstance(item, dict):
            continue
        dev_id = str(item.get("id") or "").strip()
        key = str(item.get("key") or "").strip()
        if dev_id and key:
            keys[dev_id] = key
    return keys


def encode_hsv(hue: int, sat: int, val: int) -> str:
    """Encode HSV values into Tuya Type B 12-char hex format (HHHHSSSSVVVV)."""
    h = clamp_int(hue, 0, 360)
    s = clamp_int(sat, 0, 1000)
    v = clamp_int(val, 10, 1000)
    return f"{h:04x}{s:04x}{v:04x}"


def decode_hsv(raw_hex: Any) -> dict[str, int] | None:
    """Parse a Tuya Type B 12-char HSV hex string into {'h', 's', 'v'} integers."""
    if not isinstance(raw_hex, str):
        return None
    text = raw_hex.strip()
    if len(text) != 12 or not all(ch in _HEX_CHARS for ch in text):
        return None
    return {
        "h": clamp_int(int(text[0:4], 16), 0, 360),
        "s": clamp_int(int(text[4:8], 16), 0, 1000),
        "v": clamp_int(int(text[8:12], 16), 0, 1000),
    }


def _enqueue_drop_oldest(queue: asyncio.Queue[dict[str, Any]], event: dict[str, Any]) -> None:
    """Push the newest state event, discarding the oldest unread entry if full."""
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(event)
    except asyncio.QueueFull:
        pass


class StateHub:
    """Thread-safe pub/sub relay bridging driver threads to async WebSocket clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def subscribe(self, maxsize: int = 32) -> asyncio.Queue[dict[str, Any]]:
        """Register and return a bounded asyncio.Queue on the active event loop."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=max(1, int(maxsize)))
        with self._lock:
            self._subs.append((loop, queue))
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove a previously registered subscriber queue."""
        with self._lock:
            self._subs = [(loop, q) for loop, q in self._subs if q is not queue]

    def publish(self, domain: str, payload: dict[str, Any]) -> None:
        """Broadcast a deep-copied state snapshot from any thread or coroutine."""
        with self._lock:
            targets = list(self._subs)
        if not targets:
            return
        event = {
            "domain": domain,
            "ts_utc": utc_now_iso(),
            "data": copy.deepcopy(payload),
        }
        for loop, queue in targets:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(_enqueue_drop_oldest, queue, event)
            except RuntimeError:
                pass
