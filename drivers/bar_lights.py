"""Thread-safe WiZ GU10 bar downlights driver over local UDP port 38899.

Maintains the exact public interface and state shape expected by manager.py,
api_routes.py, scenes.py, and effects.py (lightning chaser).
"""

from __future__ import annotations

import colorsys
import copy
import json
import logging
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Iterable

from drivers.base import StateHub, clamp_int, decode_hsv, encode_hsv, utc_now_iso

log = logging.getLogger("ha.drivers.bar_lights")

WIZ_PORT = 38899
WIZ_MIN_KELVIN = 2200
WIZ_MAX_KELVIN = 6500

DEFAULT_DPS: dict[str, str] = {
    "switch": "20",
    "mode": "21",
    "brightness": "22",
    "colour_temp": "23",
    "colour_hsv": "24",
    "scene": "25",
    "countdown": "26",
}


def _ct_to_kelvin(ct: int) -> int:
    ct = clamp_int(ct, 0, 1000)
    return round(WIZ_MIN_KELVIN + (ct / 1000.0) * (WIZ_MAX_KELVIN - WIZ_MIN_KELVIN))


def _kelvin_to_ct(kelvin: int) -> int:
    k = clamp_int(kelvin, WIZ_MIN_KELVIN, WIZ_MAX_KELVIN)
    return round(((k - WIZ_MIN_KELVIN) / (WIZ_MAX_KELVIN - WIZ_MIN_KELVIN)) * 1000)


def _bright_to_dimming(brightness: int) -> int:
    return clamp_int(round(clamp_int(brightness, 10, 1000) / 10), 10, 100)


def _dimming_to_bright(dimming: int) -> int:
    return clamp_int(int(dimming) * 10, 10, 1000)


@dataclass
class _BulbSlot:
    slot: int
    name: str
    ip: str
    dev_id: str = ""
    mac: str = ""
    online: bool = False
    dps: dict[str, Any] = field(default_factory=dict)
    rssi: int | None = None
    last_seen: str | None = None
    last_error: str | None = None
    fail_count: int = 0
    next_retry_ts: float = 0.0
    io_lock: threading.Lock = field(default_factory=threading.Lock)


class BarLightsDriver:
    """Thread-safe controller for WiZ GU10 bar downlights over local UDP 38899."""

    def __init__(
        self,
        bar_cfg: dict[str, Any],
        local_keys: dict[str, str] | None = None,
        hub: StateHub | None = None,
    ) -> None:
        self.enabled = bool(bar_cfg.get("enabled", True))
        self.mock = bool(bar_cfg.get("mock", False))
        self.keepalive_s = max(10.0, float(bar_cfg.get("keepalive_seconds", 30.0)))
        self.timeout_s = max(0.5, float(bar_cfg.get("socket_timeout_seconds", 2.0)))
        self.cmd_timeout_s = max(0.5, min(self.timeout_s, float(bar_cfg.get("command_timeout_seconds", 2.0))))
        self.dp_map = {**DEFAULT_DPS, **{k: str(v) for k, v in bar_cfg.get("dps", {}).items()}}
        self.chaser_cfg = copy.deepcopy(bar_cfg.get("lightning_chaser", {}))
        self._hub = hub

        raw_bulbs = sorted(bar_cfg.get("bulbs", []), key=lambda b: int(b["slot"]))
        self._slots: list[_BulbSlot] = []
        for entry in raw_bulbs:
            slot_num = int(entry["slot"])
            self._slots.append(
                _BulbSlot(
                    slot=slot_num,
                    name=str(entry.get("name") or f"Bar {slot_num}"),
                    ip=str(entry.get("ip") or "").strip(),
                    dev_id=str(entry.get("dev_id") or "").strip(),
                    mac=str(entry.get("mac") or "").strip(),
                )
            )
        self._by_slot = {item.slot: item for item in self._slots}

        self._meta_lock = threading.Lock()
        self._effect_guard = threading.Lock()
        self._effect_active = threading.Event()
        self._stop_event = threading.Event()
        self._pool: ThreadPoolExecutor | None = None
        self._bg_thread: threading.Thread | None = None
        self._started = False

    @property
    def slot_numbers(self) -> list[int]:
        return [item.slot for item in self._slots]

    def _publish(self) -> None:
        if self._hub is not None:
            self._hub.publish("bar_lights", self.get_state())

    def _require_pool(self) -> ThreadPoolExecutor:
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=max(1, len(self._slots)), thread_name_prefix="wiz-bar")
        return self._pool

    def _resolve_slots(self, slots: Iterable[int] | None) -> list[int]:
        if slots is None:
            return self.slot_numbers
        resolved = [int(s) for s in slots]
        unknown = [s for s in resolved if s not in self._by_slot]
        if unknown:
            raise ValueError(f"Unknown bar light slot(s): {unknown}")
        return resolved

    # ------------------------------------------------------------------
    # Low-level WiZ UDP helpers
    # ------------------------------------------------------------------
    def _udp_exchange(self, ip: str, payload: dict[str, Any], *, nowait: bool = False) -> dict[str, Any] | None:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(self.cmd_timeout_s)
            sock.sendto(raw, (ip, WIZ_PORT))
            if nowait:
                return {"success": True}
            data, _ = sock.recvfrom(2048)
            resp = json.loads(data.decode("utf-8"))
            if "error" in resp:
                raise RuntimeError(f"WiZ error: {resp['error']}")
            return resp.get("result") or {}
        finally:
            sock.close()

    def _pilot_to_dps(self, result: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
        dp = self.dp_map
        dps = dict(existing)
        if "state" in result:
            dps[dp["switch"]] = bool(result["state"])
        dimming = result.get("dimming")
        if dimming is not None:
            dps[dp["brightness"]] = _dimming_to_bright(int(dimming))

        if all(k in result for k in ("r", "g", "b")):
            r = clamp_int(int(result["r"]), 0, 255) / 255.0
            g = clamp_int(int(result["g"]), 0, 255) / 255.0
            b = clamp_int(int(result["b"]), 0, 255) / 255.0
            h, s, _ = colorsys.rgb_to_hsv(r, g, b)
            v = _dimming_to_bright(int(dimming)) if dimming is not None else int(dps.get(dp["brightness"], 1000))
            dps[dp["mode"]] = "colour"
            dps[dp["colour_hsv"]] = encode_hsv(round(h * 360), round(s * 1000), v)
        elif "temp" in result:
            dps[dp["mode"]] = "white"
            dps[dp["colour_temp"]] = _kelvin_to_ct(int(result["temp"]))
        elif result.get("sceneId"):
            dps[dp["mode"]] = "scene"
            dps[dp["scene"]] = str(result["sceneId"])
        return dps

    def _dps_to_wiz_params(self, payload: dict[str, Any]) -> dict[str, Any]:
        dp = self.dp_map
        params: dict[str, Any] = {}

        if dp["switch"] in payload:
            params["state"] = bool(payload[dp["switch"]])
            if params["state"] is False and len(payload) == 1:
                return params

        if dp["colour_hsv"] in payload:
            hsv = decode_hsv(payload[dp["colour_hsv"]])
            if hsv is not None:
                r, g, b = colorsys.hsv_to_rgb(hsv["h"] / 360.0, hsv["s"] / 1000.0, 1.0)
                params["r"] = clamp_int(round(r * 255), 0, 255)
                params["g"] = clamp_int(round(g * 255), 0, 255)
                params["b"] = clamp_int(round(b * 255), 0, 255)
                params["dimming"] = _bright_to_dimming(hsv["v"])
                params.setdefault("state", True)
                return params

        if dp["colour_temp"] in payload:
            params["temp"] = _ct_to_kelvin(int(payload[dp["colour_temp"]]))
        if dp["brightness"] in payload:
            params["dimming"] = _bright_to_dimming(int(payload[dp["brightness"]]))
        if dp["scene"] in payload:
            try:
                params["sceneId"] = int(payload[dp["scene"]])
            except (TypeError, ValueError):
                pass
        return params

    # ------------------------------------------------------------------
    # State transitions & polling
    # ------------------------------------------------------------------
    def _mark_offline_locked(self, slot: _BulbSlot, error_text: str) -> bool:
        was_online = slot.online
        slot.fail_count += 1
        backoff = min(60.0, 5.0 * (2 ** min(slot.fail_count - 1, 4)))
        slot.next_retry_ts = time.monotonic() + backoff
        slot.online = False
        slot.last_error = error_text
        if was_online or slot.fail_count in (1, 3, 6):
            log.warning(
                "%s (slot %d) marked OFFLINE after %d failure(s) (next retry in %.0fs): %s",
                slot.name, slot.slot, slot.fail_count, backoff, error_text,
            )
        return was_online

    def _mark_online_locked(self, slot: _BulbSlot, new_dps: dict[str, Any], rssi: int | None = None) -> bool:
        was_online = slot.online
        prev_dps = dict(slot.dps)
        if not was_online and slot.fail_count > 0:
            log.info("%s (slot %d) back ONLINE after %d failure(s).", slot.name, slot.slot, slot.fail_count)
        slot.online = True
        slot.fail_count = 0
        slot.next_retry_ts = 0.0
        slot.last_error = None
        slot.last_seen = utc_now_iso()
        slot.dps = new_dps
        if rssi is not None:
            slot.rssi = rssi
        return (not was_online) or (slot.dps != prev_dps)

    def _poll_slot(self, slot: _BulbSlot, force_reconnect: bool = False) -> bool:
        if not slot.ip:
            return False
        with slot.io_lock:
            try:
                res = self._udp_exchange(slot.ip, {"method": "getPilot", "params": {}}, nowait=False) or {}
                with self._meta_lock:
                    new_dps = self._pilot_to_dps(res, slot.dps)
                    rssi = res.get("rssi")
                    if res.get("mac") and not slot.mac:
                        slot.mac = str(res["mac"])
                    return self._mark_online_locked(slot, new_dps, rssi=rssi)
            except Exception as exc:
                with self._meta_lock:
                    return self._mark_offline_locked(slot, str(exc))

    def _send_slot(
        self,
        slot: _BulbSlot,
        payload: dict[str, Any],
        *,
        nowait: bool = False,
    ) -> tuple[str | None, bool]:
        if self.mock:
            with self._meta_lock:
                merged = dict(slot.dps)
                merged.update(payload)
                changed = self._mark_online_locked(slot, merged)
            return None, changed

        if not slot.ip:
            return "No IP configured", False

        params = self._dps_to_wiz_params(payload)
        if not params:
            return None, False

        with slot.io_lock:
            try:
                self._udp_exchange(slot.ip, {"method": "setPilot", "params": params}, nowait=nowait)
                with self._meta_lock:
                    merged = dict(slot.dps)
                    merged.update(payload)
                    changed = self._mark_online_locked(slot, merged)
                return None, changed
            except Exception as exc:
                err = str(exc)
                with self._meta_lock:
                    changed = self._mark_offline_locked(slot, err)
                return err, changed

    def _maintenance_loop(self) -> None:
        while not self._stop_event.wait(self.keepalive_s):
            if self._effect_active.is_set() or self.mock:
                continue
            now = time.monotonic()
            due = [s for s in self._slots if s.online or now >= s.next_retry_ts]
            if not due:
                continue
            pool = self._require_pool()
            any_changed = False
            for fut in as_completed([pool.submit(self._poll_slot, s) for s in due]):
                try:
                    any_changed = fut.result() or any_changed
                except Exception:
                    pass
            if any_changed:
                self._publish()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self, connect_now: bool = True) -> dict[str, Any]:
        if self._started:
            return self.get_state()
        self._stop_event.clear()
        self._started = True
        if not self.enabled:
            return self.get_state()

        if self.mock:
            dp = self.dp_map
            with self._meta_lock:
                for slot in self._slots:
                    self._mark_online_locked(
                        slot,
                        {dp["switch"]: False, dp["mode"]: "white", dp["brightness"]: 800, dp["colour_temp"]: 500},
                    )
            self._publish()
            return self.get_state()

        self._require_pool()
        if connect_now:
            self.refresh_all(force_reconnect=False)

        self._bg_thread = threading.Thread(target=self._maintenance_loop, name="wiz-bar-poll", daemon=True)
        self._bg_thread.start()
        online = sum(1 for s in self._slots if s.online)
        log.info("BarLightsDriver (WiZ UDP) started (%d/%d online).", online, len(self._slots))
        return self.get_state()

    def stop(self) -> None:
        self._stop_event.set()
        if self._bg_thread is not None:
            self._bg_thread.join(timeout=3.0)
            self._bg_thread = None
        if self._pool is not None:
            self._pool.shutdown(wait=False)
            self._pool = None
        self._started = False
        log.info("BarLightsDriver (WiZ UDP) stopped.")

    # ------------------------------------------------------------------
    # Public API (matches existing manager.py / api_routes.py / effects.py)
    # ------------------------------------------------------------------
    def _format_bulb(self, slot: _BulbSlot) -> dict[str, Any]:
        with self._meta_lock:
            online = slot.online
            dps = dict(slot.dps)
            rssi = slot.rssi
            last_seen = slot.last_seen
            last_error = slot.last_error
        dp = self.dp_map
        raw_hsv = dps.get(dp["colour_hsv"])
        return {
            "slot": slot.slot,
            "name": slot.name,
            "online": online,
            "on": bool(dps.get(dp["switch"], False)),
            "mode": dps.get(dp["mode"]),
            "brightness": dps.get(dp["brightness"]),
            "colour_temp": dps.get(dp["colour_temp"]),
            "hsv": decode_hsv(raw_hsv),
            "hsv_hex": raw_hsv if isinstance(raw_hsv, str) else None,
            "scene": dps.get(dp["scene"]),
            "countdown": dps.get(dp["countdown"]),
            "rssi": rssi,
            "last_seen": last_seen,
            "last_error": last_error,
        }

    def get_state(self) -> dict[str, Any]:
        bulbs = [self._format_bulb(slot) for slot in self._slots]
        return {
            "enabled": self.enabled,
            "mock": self.mock,
            "effect_active": self._effect_active.is_set(),
            "online_count": sum(1 for b in bulbs if b["online"]),
            "total_count": len(bulbs),
            "any_on": any(b["online"] and b["on"] for b in bulbs),
            "bulbs": bulbs,
        }

    def refresh_all(self, force_reconnect: bool = False) -> dict[str, Any]:
        if not self.enabled:
            return self.get_state()
        if self.mock:
            self._publish()
            return self.get_state()
        pool = self._require_pool()
        for fut in as_completed([pool.submit(self._poll_slot, slot, force_reconnect) for slot in self._slots]):
            fut.result()
        self._publish()
        return self.get_state()

    def apply_raw_dps(
        self,
        updates: dict[int, dict[str, Any]],
        *,
        nowait: bool = False,
        publish: bool = True,
    ) -> dict[int, str]:
        if not self.enabled or not updates:
            return {}
        unknown = [int(s) for s in updates if int(s) not in self._by_slot]
        if unknown:
            raise ValueError(f"Unknown bar light slot(s): {unknown}")

        errors: dict[int, str] = {}
        any_changed = False
        if self.mock:
            for slot_num, payload in updates.items():
                err, changed = self._send_slot(self._by_slot[int(slot_num)], payload, nowait=nowait)
                if err:
                    errors[int(slot_num)] = err
                any_changed = any_changed or changed
        else:
            pool = self._require_pool()
            futs = {
                pool.submit(self._send_slot, self._by_slot[int(slot_num)], payload, nowait=nowait): int(slot_num)
                for slot_num, payload in updates.items()
            }
            for fut in as_completed(futs):
                slot_num = futs[fut]
                err, changed = fut.result()
                if err:
                    errors[slot_num] = err
                any_changed = any_changed or changed

        if publish and any_changed:
            self._publish()
        return errors

    def set_power(self, on: bool, slots: Iterable[int] | None = None) -> dict[int, str]:
        targets = self._resolve_slots(slots)
        payload = {self.dp_map["switch"]: bool(on)}
        return self.apply_raw_dps({s: payload for s in targets})

    def set_white(
        self,
        brightness: int,
        colour_temp: int,
        *,
        slots: Iterable[int] | None = None,
        turn_on: bool = True,
    ) -> dict[int, str]:
        targets = self._resolve_slots(slots)
        dp = self.dp_map
        payload: dict[str, Any] = {
            dp["mode"]: "white",
            dp["brightness"]: clamp_int(brightness, 10, 1000),
            dp["colour_temp"]: clamp_int(colour_temp, 0, 1000),
        }
        if turn_on:
            payload[dp["switch"]] = True
        return self.apply_raw_dps({s: payload for s in targets})

    def set_colour(
        self,
        hue: int,
        sat: int,
        val: int,
        *,
        slots: Iterable[int] | None = None,
        turn_on: bool = True,
    ) -> dict[int, str]:
        targets = self._resolve_slots(slots)
        dp = self.dp_map
        payload: dict[str, Any] = {
            dp["mode"]: "colour",
            dp["colour_hsv"]: encode_hsv(hue, sat, val),
        }
        if turn_on:
            payload[dp["switch"]] = True
        return self.apply_raw_dps({s: payload for s in targets})

    def set_brightness(self, brightness: int, *, slots: Iterable[int] | None = None) -> dict[int, str]:
        targets = self._resolve_slots(slots)
        level = clamp_int(brightness, 10, 1000)
        dp = self.dp_map
        updates: dict[int, dict[str, Any]] = {}
        with self._meta_lock:
            for num in targets:
                dps = self._by_slot[num].dps
                if dps.get(dp["mode"]) == "colour":
                    hsv = decode_hsv(dps.get(dp["colour_hsv"]))
                    if hsv is not None:
                        updates[num] = {dp["colour_hsv"]: encode_hsv(hsv["h"], hsv["s"], level)}
                        continue
                updates[num] = {dp["brightness"]: level}
        return self.apply_raw_dps(updates)

    def acquire_effect(self) -> bool:
        with self._effect_guard:
            if self._effect_active.is_set():
                return False
            self._effect_active.set()
        self._publish()
        return True

    def release_effect(self) -> None:
        with self._effect_guard:
            if not self._effect_active.is_set():
                return
            self._effect_active.clear()
        self._publish()

    def snapshot_dps(self, refresh: bool = False) -> dict[int, dict[str, Any]]:
        if refresh:
            self.refresh_all(force_reconnect=False)
        snap: dict[int, dict[str, Any]] = {}
        with self._meta_lock:
            for slot in self._slots:
                if slot.online:
                    snap[slot.slot] = copy.deepcopy(slot.dps)
        return snap

    def build_restore_payload(self, orig_dps: dict[str, Any]) -> dict[str, Any]:
        dp = self.dp_map
        if orig_dps.get(dp["switch"]) is False:
            return {dp["switch"]: False}
        mode = orig_dps.get(dp["mode"], "white")
        payload: dict[str, Any] = {dp["switch"]: True, dp["mode"]: mode}
        if mode == "white":
            for key in (dp["brightness"], dp["colour_temp"]):
                if key in orig_dps:
                    payload[key] = orig_dps[key]
        elif mode == "colour" and dp["colour_hsv"] in orig_dps:
            payload[dp["colour_hsv"]] = orig_dps[dp["colour_hsv"]]
        elif mode == "scene" and dp["scene"] in orig_dps:
            payload[dp["scene"]] = orig_dps[dp["scene"]]
        return payload

    def drain_all(self, max_reads: int = 120) -> None:
        """No-op for UDP (kept for effects.py compatibility)."""
        return

    def send_hsv_frame(self, slot_to_hex: dict[int, str], *, nowait: bool = True) -> dict[int, str]:
        dp_hsv = self.dp_map["colour_hsv"]
        updates = {int(slot): {dp_hsv: hex_val} for slot, hex_val in slot_to_hex.items()}
        return self.apply_raw_dps(updates, nowait=nowait, publish=False)

    def restore_snapshot(
        self, snapshots: dict[int, dict[str, Any]], *, drain_first: bool = True
    ) -> dict[int, str]:
        updates = {
            slot: self.build_restore_payload(dps)
            for slot, dps in snapshots.items()
            if slot in self._by_slot
        }
        return self.apply_raw_dps(updates, nowait=False, publish=True)