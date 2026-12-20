"""Tuya v3.5 tunable-white driver for the 3 overhead pool table bulbs.

DPS map (verified on PoolTable1 / 10.1.1.200, protocol 3.5):
  - DP 20: power (bool)
  - DP 21: mode ("white")
  - DP 22: brightness (10..1000)
  - DP 23: colour temperature (0=warm .. 1000=cool)
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import logging
import threading
import time
from typing import Any, Iterable

import tinytuya

from drivers.base import StateHub, clamp_int, mask_dev_id, utc_now_iso

log = logging.getLogger("ha.drivers.pool_table_lights")


@dataclass
class _PoolBulbSlot:
    slot: int
    label: str
    dev_id: str
    ip: str
    version: float
    local_key: str
    lock: threading.Lock = field(default_factory=threading.Lock)
    dev: tinytuya.BulbDevice | None = None
    online: bool = False
    dps: dict[str, Any] = field(default_factory=dict)
    last_seen: str | None = None
    last_error: str | None = None
    fail_count: int = 0
    next_retry_at: float = 0.0


def _close_quietly(dev: tinytuya.Device | None) -> None:
    if dev is None:
        return
    try:
        dev.close()
    except Exception:
        pass


class PoolTableLightsDriver:
    """Manages the 3 Tuya v3.5 tunable-white pool table bulbs."""

    DOMAIN = "pool_table_lights"

    def __init__(
        self,
        cfg: dict[str, Any] | None,
        local_keys: dict[str, str] | None = None,
        *,
        hub: StateHub | None = None,
    ) -> None:
        cfg = cfg or {}
        keys = local_keys or {}
        self.enabled: bool = bool(cfg.get("enabled", False))
        self.mock: bool = bool(cfg.get("mock", False))
        self.poll_interval_s: float = float(cfg.get("poll_interval_s", 30.0))
        self.timeout_s: float = float(cfg.get("timeout_s", 5.0))
        self.hub = hub

        self._slots: dict[int, _PoolBulbSlot] = {}
        for raw_slot, bcfg in (cfg.get("bulbs") or {}).items():
            if not isinstance(bcfg, dict):
                continue
            slot_num = int(raw_slot)
            dev_id = str(bcfg.get("dev_id", "")).strip()
            self._slots[slot_num] = _PoolBulbSlot(
                slot=slot_num,
                label=str(bcfg.get("label", f"Pool Table {slot_num}")),
                dev_id=dev_id,
                ip=str(bcfg.get("ip", "")).strip(),
                version=float(bcfg.get("version", 3.5)),
                local_key=keys.get(dev_id, ""),
            )

        self._pool: ThreadPoolExecutor | None = None
        self._stop_event = threading.Event()
        self._maint_thread: threading.Thread | None = None

    @property
    def slot_numbers(self) -> list[int]:
        return sorted(self._slots.keys())

    def _publish(self) -> None:
        if self.hub is not None:
            self.hub.publish(self.DOMAIN, self.get_state())

    def _require_pool(self) -> ThreadPoolExecutor:
        if self._pool is None:
            self._pool = ThreadPoolExecutor(
                max_workers=max(1, len(self._slots)),
                thread_name_prefix="pool-lights",
            )
        return self._pool

    def _resolve_slots(self, slots: Iterable[int] | None) -> list[int]:
        if slots is None:
            return self.slot_numbers
        return [int(s) for s in slots if int(s) in self._slots]

    def _mark_offline_locked(self, slot: _PoolBulbSlot, error_text: str) -> bool:
        was_online = slot.online
        slot.online = False
        slot.last_error = error_text
        slot.fail_count += 1
        backoff = min(60.0, 5.0 * (2 ** min(slot.fail_count - 1, 4)))
        slot.next_retry_at = time.monotonic() + backoff
        _close_quietly(slot.dev)
        slot.dev = None
        if was_online or slot.fail_count == 1:
            log.warning(
                "%s (slot %d) marked OFFLINE after %d failure(s) (next retry in %.0fs): %s",
                slot.label,
                slot.slot,
                slot.fail_count,
                backoff,
                error_text,
            )
        return was_online

    def _mark_online_locked(self, slot: _PoolBulbSlot, new_dps: dict[str, Any]) -> bool:
        was_offline = not slot.online
        prev_fails = slot.fail_count
        slot.online = True
        slot.last_error = None
        slot.fail_count = 0
        slot.next_retry_at = 0.0
        slot.last_seen = utc_now_iso()
        if new_dps:
            slot.dps.update(new_dps)
        if was_offline and prev_fails > 0:
            log.info("%s (slot %d) back ONLINE after %d failure(s).", slot.label, slot.slot, prev_fails)
        return was_offline

    def _open_slot_locked(self, slot: _PoolBulbSlot, force_reconnect: bool = False) -> tinytuya.BulbDevice:
        if force_reconnect and slot.dev is not None:
            _close_quietly(slot.dev)
            slot.dev = None
        if slot.dev is None:
            if not slot.local_key:
                raise RuntimeError(f"Missing Tuya local_key for {slot.label} ({mask_dev_id(slot.dev_id)})")
            dev = tinytuya.BulbDevice(slot.dev_id, slot.ip, slot.local_key, version=slot.version)
            dev.set_socketTimeout(self.timeout_s)
            dev.set_socketRetryLimit(1)
            dev.set_socketPersistent(True)
            slot.dev = dev
        return slot.dev

    def _poll_slot(self, slot: _PoolBulbSlot, force_reconnect: bool = False) -> bool:
        if self.mock:
            with slot.lock:
                if not slot.dps:
                    slot.dps = {"20": False, "21": "white", "22": 1000, "23": 500}
                self._mark_online_locked(slot, {})
            return True

        with slot.lock:
            try:
                dev = self._open_slot_locked(slot, force_reconnect=force_reconnect)
                res = dev.status()
                if isinstance(res, dict) and "dps" in res and isinstance(res["dps"], dict):
                    self._mark_online_locked(slot, res["dps"])
                    return True
                err = res.get("Error") if isinstance(res, dict) else str(res)
                self._mark_offline_locked(slot, str(err or "Empty status response"))
                return False
            except Exception as exc:
                self._mark_offline_locked(slot, str(exc))
                return False

    def _send_slot(self, slot: _PoolBulbSlot, payload: dict[str, Any]) -> str | None:
        if self.mock:
            with slot.lock:
                slot.dps.update(payload)
                self._mark_online_locked(slot, {})
            return None

        with slot.lock:
            for attempt in range(2):
                try:
                    dev = self._open_slot_locked(slot, force_reconnect=(attempt == 1))
                    res = dev.set_multiple_values(payload)
                    if isinstance(res, dict) and "Error" in res:
                        raise RuntimeError(str(res.get("Error")))
                    slot.dps.update(payload)
                    self._mark_online_locked(slot, {})
                    return None
                except Exception as exc:
                    if attempt == 0:
                        _close_quietly(slot.dev)
                        slot.dev = None
                        continue
                    self._mark_offline_locked(slot, str(exc))
                    return str(exc)
        return "Unknown error"

    def _maintenance_loop(self) -> None:
        while not self._stop_event.wait(timeout=2.0):
            now = time.monotonic()
            changed = False
            for slot in self._slots.values():
                if self._stop_event.is_set():
                    break
                if not slot.online and now >= slot.next_retry_at:
                    if self._poll_slot(slot, force_reconnect=True):
                        changed = True
            if changed:
                self._publish()

    def start(self, connect_now: bool = True) -> dict[str, Any]:
        if not self.enabled:
            return self.get_state()
        self._stop_event.clear()
        self._require_pool()
        if connect_now and self._slots:
            self.refresh_all(force_reconnect=False)
        if self._maint_thread is None or not self._maint_thread.is_alive():
            self._maint_thread = threading.Thread(
                target=self._maintenance_loop,
                name="pool-lights-maint",
                daemon=True,
            )
            self._maint_thread.start()
        self._publish()
        return self.get_state()

    def stop(self) -> None:
        self._stop_event.set()
        if self._maint_thread is not None and self._maint_thread.is_alive():
            self._maint_thread.join(timeout=3.0)
        self._maint_thread = None
        if self._pool is not None:
            self._pool.shutdown(wait=False)
            self._pool = None
        for slot in self._slots.values():
            with slot.lock:
                _close_quietly(slot.dev)
                slot.dev = None

    def _format_bulb(self, slot: _PoolBulbSlot) -> dict[str, Any]:
        with slot.lock:
            dps = dict(slot.dps)
            brightness = int(dps.get("22", 1000))
            temp = int(dps.get("23", 500))
            return {
                "slot": slot.slot,
                "label": slot.label,
                "ip": slot.ip,
                "dev_id_masked": mask_dev_id(slot.dev_id),
                "online": slot.online,
                "on": bool(dps.get("20", False)),
                "mode": str(dps.get("21", "white")),
                "brightness": brightness,
                "brightness_pct": clamp_int(round(brightness / 10), 1, 100),
                "temp": temp,
                "temp_pct": clamp_int(round(temp / 10), 0, 100),
                "last_seen": slot.last_seen,
                "last_error": slot.last_error,
            }

    def get_state(self) -> dict[str, Any]:
        bulbs = [self._format_bulb(self._slots[s]) for s in self.slot_numbers]
        online_count = sum(1 for b in bulbs if b["online"])
        on_count = sum(1 for b in bulbs if b["online"] and b["on"])
        return {
            "enabled": self.enabled,
            "mock": self.mock,
            "online_count": online_count,
            "total_count": len(bulbs),
            "on_count": on_count,
            "any_on": on_count > 0,
            "all_on": len(bulbs) > 0 and on_count == len(bulbs),
            "bulbs": bulbs,
            "updated_at": utc_now_iso(),
        }

    def refresh_all(self, force_reconnect: bool = False) -> dict[str, Any]:
        if not self.enabled or not self._slots:
            return self.get_state()
        pool = self._require_pool()
        futures = [pool.submit(self._poll_slot, self._slots[s], force_reconnect) for s in self.slot_numbers]
        for f in futures:
            f.result()
        self._publish()
        return self.get_state()

    def apply_raw_dps(
        self,
        payload: dict[str, Any],
        slots: Iterable[int] | None = None,
    ) -> dict[int, str]:
        if not self.enabled:
            return {}
        target_slots = self._resolve_slots(slots)
        if not target_slots:
            return {}
        pool = self._require_pool()
        futs = {s: pool.submit(self._send_slot, self._slots[s], dict(payload)) for s in target_slots}
        errors: dict[int, str] = {}
        for s, fut in futs.items():
            err = fut.result()
            if err:
                errors[s] = err
        self._publish()
        return errors

    def set_power(self, on: bool, slots: Iterable[int] | None = None) -> dict[int, str]:
        import time
        errs = self.apply_raw_dps({"20": bool(on)}, slots=slots)
        if not on or errs:
            time.sleep(0.35)
            errs = self.apply_raw_dps({"20": bool(on)}, slots=slots)
        return errs

    def set_white(
        self,
        brightness: int | None = None,
        temp: int | None = None,
        *,
        on: bool = True,
        slots: Iterable[int] | None = None,
    ) -> dict[int, str]:
        payload: dict[str, Any] = {"20": bool(on), "21": "white"}
        if brightness is not None:
            payload["22"] = clamp_int(brightness, 10, 1000)
        if temp is not None:
            payload["23"] = clamp_int(temp, 0, 1000)
        return self.apply_raw_dps(payload, slots=slots)

    def set_brightness(self, brightness: int, *, slots: Iterable[int] | None = None) -> dict[int, str]:
        return self.set_white(brightness=brightness, on=True, slots=slots)

    def set_temp(self, temp: int, *, slots: Iterable[int] | None = None) -> dict[int, str]:
        return self.set_white(temp=temp, on=True, slots=slots)