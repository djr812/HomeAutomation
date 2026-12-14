"""Persistent local TinyTuya v3.5 driver for the bar RGBCW downlights."""

from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
from dataclasses import dataclass, field
import logging
import select
import socket
import threading
import time
from typing import Any

import tinytuya

from drivers.base import (
    StateHub,
    clamp_int,
    decode_hsv,
    encode_hsv,
    mask_dev_id,
    utc_now_iso,
)

logger = logging.getLogger("ha.drivers.bar_lights")

DEFAULT_DPS: dict[str, str] = {
    "switch": "20",
    "mode": "21",
    "brightness": "22",
    "colour_temp": "23",
    "colour_hsv": "24",
    "scene": "25",
    "countdown": "26",
}


@dataclass
class _BulbSlot:
    slot: int
    name: str
    dev_id: str
    ip: str
    version: float
    local_key: str
    lock: threading.Lock = field(default_factory=threading.Lock)
    dev: tinytuya.Device | None = None
    online: bool = False
    dps: dict[str, Any] = field(default_factory=dict)
    last_seen: str | None = None
    last_error: str | None = None
    last_io_mono: float = 0.0
    next_retry_mono: float = 0.0
    fail_count: int = 0


def _close_quietly(dev: tinytuya.Device | None) -> None:
    if dev is not None and hasattr(dev, "close"):
        try:
            dev.close()
        except Exception:
            pass


class BarLightsDriver:
    """Thread-safe controller maintaining persistent TCP sockets for mapped Tuya bulbs."""

    def __init__(
        self,
        bar_cfg: dict[str, Any],
        local_keys: dict[str, str],
        hub: StateHub | None = None,
    ) -> None:
        self.enabled = bool(bar_cfg.get("enabled", True))
        self.mock = bool(bar_cfg.get("mock", False))
        self.keepalive_s = max(10.0, float(bar_cfg.get("keepalive_seconds", 45.0)))
        self.timeout_s = max(1.0, float(bar_cfg.get("socket_timeout_seconds", 5.0)))
        self.cmd_timeout_s = max(1.0, min(self.timeout_s, float(bar_cfg.get("command_timeout_seconds", 3.0))))
        self.lock_wait_s = max(0.2, float(bar_cfg.get("lock_wait_seconds", 2.0)))
        self.reconnect_pause_s = max(0.0, float(bar_cfg.get("reconnect_pause_seconds", 0.3)))
        self._open_devs: dict[int, Any] = {}
        self.dp_map = {**DEFAULT_DPS, **{k: str(v) for k, v in bar_cfg.get("dps", {}).items()}}
        self.chaser_cfg = copy.deepcopy(bar_cfg.get("lightning_chaser", {}))
        self._hub = hub

        raw_bulbs = sorted(bar_cfg.get("bulbs", []), key=lambda b: int(b["slot"]))
        self._slots: list[_BulbSlot] = []
        for entry in raw_bulbs:
            slot_num = int(entry["slot"])
            dev_id = str(entry["dev_id"]).strip()
            self._slots.append(
                _BulbSlot(
                    slot=slot_num,
                    name=str(entry.get("name") or f"Bar {slot_num}"),
                    dev_id=dev_id,
                    ip=str(entry.get("ip") or "").strip(),
                    version=float(entry.get("version", 3.5)),
                    local_key=local_keys.get(dev_id, ""),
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
            raise RuntimeError("BarLightsDriver is not started.")
        return self._pool

    def _resolve_slots(self, slots: Iterable[int] | None) -> list[int]:
        if slots is None:
            return self.slot_numbers
        chosen: list[int] = []
        seen: set[int] = set()
        unknown: list[int] = []
        for raw in slots:
            num = int(raw)
            if num not in self._by_slot:
                unknown.append(num)
            elif num not in seen:
                seen.add(num)
                chosen.append(num)
        if unknown:
            raise ValueError(f"Unknown bar light slot(s): {unknown}")
        if not chosen:
            raise ValueError("At least one bar light slot must be selected.")
        return chosen

    def _mark_offline_locked(self, slot: _BulbSlot, error_text: str) -> bool:
        _close_quietly(slot.dev)
        slot.dev = None
        now = time.monotonic()
        with self._meta_lock:
            self._open_devs.pop(slot.slot, None)
            changed = slot.online or slot.last_error != error_text
            slot.online = False
            slot.last_error = error_text
            slot.fail_count += 1
            fail_count = slot.fail_count
            delay = min(60.0, 5.0 * (2 ** min(fail_count - 1, 4)))
            slot.next_retry_mono = now + delay
        if changed:
            logger.warning(
                "%s (slot %d) marked OFFLINE after %d failure(s) (next retry in %.0fs): %s",
                slot.name,
                slot.slot,
                fail_count,
                delay,
                error_text,
            )
        return changed

    def _mark_online_locked(self, slot: _BulbSlot, new_dps: dict[str, Any]) -> bool:
        now_mono = time.monotonic()
        now_iso = utc_now_iso()
        with self._meta_lock:
            was_online = slot.online
            prev_fails = slot.fail_count
            merged = {**slot.dps, **{str(k): v for k, v in new_dps.items()}}
            changed = (not slot.online) or (merged != slot.dps) or (slot.last_error is not None)
            slot.online = True
            slot.dps = merged
            slot.last_seen = now_iso
            slot.last_error = None
            slot.fail_count = 0
            slot.last_io_mono = now_mono
            slot.next_retry_mono = 0.0
        if (not was_online) and prev_fails > 0:
            logger.info(
                "%s (slot %d) back ONLINE after %d failure(s).",
                slot.name,
                slot.slot,
                prev_fails,
            )
        return changed

    def _drain_pending_locked(self, dev: Any, max_reads: int = 16) -> None:
        """Discard already-buffered unread frames without delaying idle sockets."""
        sock = getattr(dev, "socket", None)
        if sock is None or not hasattr(dev, "receive"):
            return
        try:
            if sock.fileno() < 0:
                return
        except (OSError, ValueError):
            return
        timeout_changed = False
        try:
            for _ in range(max_reads):
                readable, _, _ = select.select([sock], [], [], 0.0)
                if not readable:
                    break
                if not timeout_changed:
                    dev.set_socketTimeout(0.05)
                    timeout_changed = True
                pkt = dev.receive()
                if not pkt or (isinstance(pkt, dict) and "Err" in pkt):
                    break
        except Exception:
            pass
        finally:
            if timeout_changed:
                try:
                    dev.set_socketTimeout(self.timeout_s)
                except Exception:
                    pass

    def _open_slot_locked(
        self,
        slot: _BulbSlot,
        *,
        timeout_s: float | None = None,
        send_retries: int = 1,
    ) -> bool:
        """Open a persistent TinyTuya socket and read initial DPS (caller holds slot.lock)."""
        if not slot.local_key:
            return self._mark_offline_locked(slot, f"Missing local_key for {mask_dev_id(slot.dev_id)}")
        if not slot.ip:
            return self._mark_offline_locked(slot, "Missing IP address")

        if self._stop_event.is_set():
            return False
        eff_timeout = self.timeout_s if timeout_s is None else max(1.0, float(timeout_s))
        had_dev = slot.dev is not None
        _close_quietly(slot.dev)
        slot.dev = None
        with self._meta_lock:
            self._open_devs.pop(slot.slot, None)
        if had_dev and self.reconnect_pause_s > 0:
            if self._stop_event.wait(self.reconnect_pause_s):
                return False
        if self._stop_event.is_set():
            return False
        dev = tinytuya.Device(
            slot.dev_id,
            address=slot.ip,
            local_key=slot.local_key,
            version=slot.version,
            persist=True,
        )
        dev.set_socketPersistent(True)
        dev.set_socketTimeout(eff_timeout)
        dev.set_socketRetryLimit(1)
        if hasattr(dev, "set_sendRetryLimit"):
            dev.set_sendRetryLimit(max(0, int(send_retries)))

        with self._meta_lock:
            self._open_devs[slot.slot] = dev
        try:
            status = dev.status()
        except Exception as exc:
            with self._meta_lock:
                self._open_devs.pop(slot.slot, None)
            _close_quietly(dev)
            if self._stop_event.is_set():
                return False
            return self._mark_offline_locked(slot, f"{type(exc).__name__}: {exc}")

        if self._stop_event.is_set():
            with self._meta_lock:
                self._open_devs.pop(slot.slot, None)
            _close_quietly(dev)
            return False

        if isinstance(status, dict) and isinstance(status.get("dps"), dict):
            slot.dev = dev
            return self._mark_online_locked(slot, status["dps"])

        with self._meta_lock:
            self._open_devs.pop(slot.slot, None)
        _close_quietly(dev)
        err = f"Err {status.get('Err')}: {status.get('Error', status)}" if isinstance(status, dict) else str(status)
        return self._mark_offline_locked(slot, err)

    def _poll_slot(self, slot: _BulbSlot, force_reconnect: bool = False) -> bool:
        if not slot.lock.acquire(blocking=force_reconnect):
            return False
        try:
            if self._stop_event.is_set():
                return False
            if force_reconnect or slot.dev is None:
                return self._open_slot_locked(slot, send_retries=0)
            self._drain_pending_locked(slot.dev)
            slot.dev.set_socketTimeout(self.timeout_s)
            try:
                status = slot.dev.status()
            except Exception as exc:
                logger.debug("%s keepalive exception: %s", slot.name, exc)
                status = None
            if isinstance(status, dict) and isinstance(status.get("dps"), dict):
                return self._mark_online_locked(slot, status["dps"])
            if self._stop_event.is_set():
                return False
            logger.debug("%s keepalive missed reply; reconnecting.", slot.name)
            return self._open_slot_locked(slot, send_retries=0)
        finally:
            slot.lock.release()

    def _send_slot(
        self,
        slot: _BulbSlot,
        payload: dict[str, Any],
        *,
        nowait: bool,
        lock_wait_s: float | None = None,
    ) -> tuple[str | None, bool]:
        if self.mock:
            with slot.lock:
                changed = self._mark_online_locked(slot, payload)
            return None, changed

        wait_s = 0.0 if nowait else (self.lock_wait_s if lock_wait_s is None else max(0.0, float(lock_wait_s)))
        acquired = slot.lock.acquire(blocking=False) if wait_s <= 0.0 else slot.lock.acquire(timeout=wait_s)
        if not acquired:
            return "busy (previous command in flight)", False

        try:
            changed = False
            freshly_opened = False
            reopen_timeout = min(4.5, self.timeout_s)
            if slot.dev is None:
                if nowait:
                    return "offline", False
                now_m = time.monotonic()
                with self._meta_lock:
                    retry_in = slot.next_retry_mono - now_m
                    cached_err = slot.last_error or "offline"
                if retry_in > 0:
                    return f"offline (retrying in {int(retry_in) + 1}s: {cached_err})", False
                changed = self._open_slot_locked(slot, timeout_s=reopen_timeout, send_retries=0) or changed
                if slot.dev is None:
                    with self._meta_lock:
                        return slot.last_error or "offline", changed
                freshly_opened = True

            attempts = 1 if (nowait or freshly_opened) else 2
            frame_timeout = min(2.0, self.cmd_timeout_s) if nowait else self.cmd_timeout_s
            last_err = ""
            for attempt in range(attempts):
                dev = slot.dev
                if dev is None:
                    break
                if not nowait:
                    self._drain_pending_locked(dev)
                dev.set_socketTimeout(frame_timeout)
                if hasattr(dev, "set_sendRetryLimit"):
                    dev.set_sendRetryLimit(0)
                try:
                    reply = dev.set_multiple_values(payload, nowait=nowait)
                except Exception as exc:
                    last_err = f"{type(exc).__name__}: {exc}"
                else:
                    if not nowait and isinstance(reply, dict) and "Err" in reply:
                        last_err = f"Err {reply.get('Err')}: {reply.get('Error', reply)}"
                    else:
                        merged = dict(payload)
                        if isinstance(reply, dict) and isinstance(reply.get("dps"), dict):
                            merged.update(reply["dps"])
                        changed = self._mark_online_locked(slot, merged) or changed
                        return None, changed

                if attempt + 1 < attempts:
                    changed = self._open_slot_locked(slot, timeout_s=reopen_timeout, send_retries=0) or changed
                    if slot.dev is None:
                        with self._meta_lock:
                            return slot.last_error or last_err or "offline", changed

            if not nowait:
                changed = self._mark_offline_locked(slot, last_err or "send failed") or changed
            else:
                with self._meta_lock:
                    slot.last_error = last_err or "send failed"
            return last_err or "send failed", changed
        finally:
            slot.lock.release()

    def _drain_slot(self, slot: _BulbSlot, max_reads: int = 120) -> None:
        if self.mock:
            return
        if not slot.lock.acquire(timeout=0.5):
            return
        try:
            dev = slot.dev
            if dev is None or not hasattr(dev, "receive"):
                return
            dev.set_socketTimeout(0.05)
            try:
                for _ in range(max_reads):
                    try:
                        pkt = dev.receive()
                        if not pkt or (isinstance(pkt, dict) and "Err" in pkt):
                            break
                    except Exception:
                        break
            finally:
                dev.set_socketTimeout(self.timeout_s)
        finally:
            slot.lock.release()

    def _maintenance_loop(self) -> None:
        in_flight: dict[int, Any] = {}
        while not self._stop_event.wait(2.0):
            try:
                any_changed = False
                for slot_num in list(in_flight):
                    fut = in_flight[slot_num]
                    if not fut.done():
                        continue
                    del in_flight[slot_num]
                    try:
                        if fut.result():
                            any_changed = True
                    except Exception:
                        logger.exception("Unexpected error polling bar light slot %d", slot_num)
                if any_changed and not self._effect_active.is_set():
                    self._publish()

                if self._effect_active.is_set() or not self._slots or self._pool is None:
                    continue
                now = time.monotonic()
                with self._meta_lock:
                    due = [
                        slot
                        for slot in self._slots
                        if slot.slot not in in_flight
                        and (
                            (slot.online and (now - slot.last_io_mono) >= self.keepalive_s)
                            or ((not slot.online) and now >= slot.next_retry_mono)
                        )
                    ]
                for slot in due:
                    in_flight[slot.slot] = self._pool.submit(self._poll_slot, slot, False)
            except Exception:
                logger.exception("Unexpected error in bar lights keepalive loop")

    def start(self, connect_now: bool = True) -> dict[str, Any]:
        """Initialize sockets and start the background keepalive thread."""
        if self._started or not self.enabled:
            return self.get_state()
        self._started = True
        self._stop_event.clear()

        if self.mock:
            dp = self.dp_map
            default_dps = {
                dp["switch"]: False,
                dp["mode"]: "white",
                dp["brightness"]: 800,
                dp["colour_temp"]: 300,
                dp["colour_hsv"]: encode_hsv(205, 100, 1000),
            }
            for slot in self._slots:
                self._mark_online_locked(slot, default_dps)
            self._publish()
            logger.info("BarLightsDriver started in MOCK mode (%d bulbs).", len(self._slots))
            return self.get_state()

        self._pool = ThreadPoolExecutor(
            max_workers=max(1, len(self._slots)) * 4,
            thread_name_prefix="tuya-bar",
        )
        if connect_now and self._slots:
            self.refresh_all(force_reconnect=True)
        self._bg_thread = threading.Thread(
            target=self._maintenance_loop,
            name="tuya-bar-keepalive",
            daemon=True,
        )
        self._bg_thread.start()
        state = self.get_state()
        logger.info("BarLightsDriver started (%d/%d bulbs online).", state["online_count"], state["total_count"])
        return state

    def stop(self) -> None:
        """Stop the keepalive thread, abort in-flight sockets, and close bulb handles."""
        if not self._started:
            return
        self._started = False
        self._stop_event.set()
        with self._meta_lock:
            active_devs = list(self._open_devs.values())
        for dev in active_devs:
            sock = getattr(dev, "socket", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        if self._bg_thread is not None:
            self._bg_thread.join(timeout=3.0)
            self._bg_thread = None
        deadline = time.monotonic() + 3.0
        for slot in self._slots:
            rem = max(0.0, deadline - time.monotonic())
            if slot.lock.acquire(timeout=rem):
                try:
                    _close_quietly(slot.dev)
                    slot.dev = None
                    with self._meta_lock:
                        self._open_devs.pop(slot.slot, None)
                finally:
                    slot.lock.release()
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None
        logger.info("BarLightsDriver stopped.")

    def _format_bulb(self, slot: _BulbSlot) -> dict[str, Any]:
        with self._meta_lock:
            online = slot.online
            dps = dict(slot.dps)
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
            "last_seen": last_seen,
            "last_error": last_error,
        }

    def get_state(self) -> dict[str, Any]:
        """Return the latest cached snapshot for all mapped bar downlights."""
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
        """Poll every mapped bulb in parallel and broadcast the updated state."""
        if not self.enabled:
            return self.get_state()
        if self.mock:
            self._publish()
            return self.get_state()
        pool = self._require_pool()
        futures = [pool.submit(self._poll_slot, slot, force_reconnect) for slot in self._slots]
        for fut in as_completed(futures):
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
        """Dispatch {slot_number: {dp: value}} payloads in parallel; returns {slot: error}."""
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
        """Scale brightness cleanly whether each bulb is currently in white or colour mode."""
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
        """Reserve exclusive bar-light access for an animation sweep (non-blocking)."""
        with self._effect_guard:
            if self._effect_active.is_set():
                return False
            self._effect_active.set()
        self._publish()
        return True

    def release_effect(self) -> None:
        """Release exclusive animation access and resume keepalive polling."""
        with self._effect_guard:
            if not self._effect_active.is_set():
                return
            self._effect_active.clear()
        self._publish()

    def snapshot_dps(self, refresh: bool = False) -> dict[int, dict[str, Any]]:
        """Capture raw DPS copies for every currently online bulb before an effect."""
        if refresh:
            self.refresh_all(force_reconnect=False)
        snap: dict[int, dict[str, Any]] = {}
        with self._meta_lock:
            for slot in self._slots:
                if slot.online:
                    snap[slot.slot] = copy.deepcopy(slot.dps)
        return snap

    def build_restore_payload(self, orig_dps: dict[str, Any]) -> dict[str, Any]:
        """Build a minimal restore payload that avoids white/colour mode conflicts."""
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
        """Drain queued TCP ACK bytes across all bulbs after nowait animation sends."""
        if self.mock or not self._slots or self._pool is None:
            return
        futures = [self._pool.submit(self._drain_slot, slot, max_reads) for slot in self._slots]
        for fut in as_completed(futures):
            fut.result()

    def send_hsv_frame(self, slot_to_hex: dict[int, str], *, nowait: bool = True) -> dict[int, str]:
        """Send one delta-only HSV animation frame without triggering StateHub floods."""
        dp_hsv = self.dp_map["colour_hsv"]
        updates = {int(slot): {dp_hsv: hex_val} for slot, hex_val in slot_to_hex.items()}
        return self.apply_raw_dps(updates, nowait=nowait, publish=False)

    def restore_snapshot(
        self, snapshots: dict[int, dict[str, Any]], *, drain_first: bool = True
    ) -> dict[int, str]:
        """Drain stale replies (optional) and restore captured bulb states with ACK mode."""
        if drain_first:
            self.drain_all()
        updates = {
            slot: self.build_restore_payload(dps)
            for slot, dps in snapshots.items()
            if slot in self._by_slot
        }
        return self.apply_raw_dps(updates, nowait=False, publish=True)
