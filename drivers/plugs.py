"""Local TinyTuya v3.3 driver for active metered smart plugs."""

from __future__ import annotations

import asyncio
import json
import os
import urllib.request
try:
    from dotenv import dotenv_values
except ImportError:
    dotenv_values = None
try:
    from tapo import ApiClient as TapoApiClient
except ImportError:
    TapoApiClient = None

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import logging
import select
import threading
import time
from typing import Any

import tinytuya

from drivers.base import StateHub, clamp_int, mask_dev_id, utc_now_iso

logger = logging.getLogger("ha.drivers.plugs")

DEFAULT_DPS: dict[str, str] = {
    "switch": "1",
    "countdown": "9",
    "current_ma": "18",
    "power_raw": "19",
    "voltage_raw": "20",
    "relay_status": "38",
}
VALID_RELAY_STATUSES = ("off", "on", "memory")
TRANSIENT_TUYA_ERRS = frozenset({"901", "902", "904", "905"})


@dataclass
class _PlugSlot:
    slug: str
    label: str
    name: str
    dev_id: str
    ip: str
    version: float
    local_key: str
    switch_dp: str
    metering: bool
    groups: tuple[str, ...]
    locked: bool
    mock: bool
    lock: threading.Lock = field(default_factory=threading.Lock)
    online: bool = False
    dps: dict[str, Any] = field(default_factory=dict)
    last_seen: str | None = None
    last_error: str | None = None
    last_io_mono: float = 0.0
    next_retry_mono: float = 0.0
    fail_count: int = 0
    dev: tinytuya.Device | None = None
    provider: str = "tuya"
    rssi: int | None = None


def _close_quietly(dev: tinytuya.Device | None) -> None:
    if dev is not None and hasattr(dev, "close"):
        try:
            dev.close()
        except Exception:
            pass


def _num_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _is_transient_tuya_reply(reply: Any) -> bool:
    return (
        isinstance(reply, dict)
        and "Err" in reply
        and str(reply.get("Err", "")).strip() in TRANSIENT_TUYA_ERRS
    )


def _format_tuya_error(reply: Any) -> str:
    if isinstance(reply, dict):
        return f"Err {reply.get('Err')}: {reply.get('Error', reply)}"
    return str(reply)


class PlugsDriver:
    """Thread-safe controller for enabled Tuya smart plugs using persistent sockets."""

    def __init__(
        self,
        plugs_cfg: dict[str, Any],
        defaults_cfg: dict[str, Any] | None,
        local_keys: dict[str, str],
        hub: StateHub | None = None,
        force_mock: bool = False,
    ) -> None:
        defaults = defaults_cfg or {}
        self.timeout_s = max(1.0, float(defaults.get("socket_timeout_seconds", 5.0)))
        self.poll_interval_s = max(5.0, float(defaults.get("poll_interval_seconds", 30.0)))
        self.transient_retries = max(0, int(defaults.get("transient_retries", 1)))
        self.retry_delay_s = max(0.0, float(defaults.get("retry_delay_seconds", 0.5)))
        self.offline_after_failures = max(1, int(defaults.get("offline_after_failures", 3)))
        self.power_scale = float(defaults.get("power_scale", 0.1))
        self.voltage_scale = float(defaults.get("voltage_scale", 0.1))
        self.dp_map = {**DEFAULT_DPS, **{k: str(v) for k, v in defaults.get("dps", {}).items()}}
        self._hub = hub
        env_file = dotenv_values(".env") if dotenv_values else {}
        self._tapo_user = (os.environ.get("TAPO_USERNAME") or env_file.get("TAPO_USERNAME") or "").strip()
        self._tapo_pass = os.environ.get("TAPO_PASSWORD") or env_file.get("TAPO_PASSWORD") or ""

        self._slots: list[_PlugSlot] = []
        self.spare_count = 0
        for slug, entry in (plugs_cfg or {}).items():
            if not isinstance(entry, dict):
                continue
            if not entry.get("enabled", False):
                self.spare_count += 1
                continue
            clean_slug = str(slug).strip()
            dev_id = str(entry.get("dev_id") or "").strip()
            raw_groups = entry.get("groups") or []
            self._slots.append(
                _PlugSlot(
                    slug=clean_slug,
                    label=str(entry.get("label") or clean_slug),
                    name=str(entry.get("name") or clean_slug),
                    dev_id=dev_id,
                    ip=str(entry.get("ip") or "").strip(),
                    version=float(entry.get("version", 3.3)),
                    local_key=local_keys.get(dev_id, ""),
                    switch_dp=str(entry.get("dp") or self.dp_map["switch"]).strip(),
                    metering=bool(entry.get("metering", False)),
                    groups=tuple(str(g).strip() for g in raw_groups if str(g).strip()),
                    locked=bool(entry.get("locked", False)),
                    mock=bool(force_mock or entry.get("mock", False)),
                    provider=str(entry.get("provider") or "tuya").strip().lower(),
                )
            )
        self._by_slug = {item.slug: item for item in self._slots}

        self._meta_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._pool: ThreadPoolExecutor | None = None
        self._bg_thread: threading.Thread | None = None
        self._started = False

    @property
    def slugs(self) -> list[str]:
        return [item.slug for item in self._slots]

    def _publish(self) -> None:
        if self._hub is not None:
            self._hub.publish("plugs", self.get_state())

    def _get_slot(self, slug: str, *, require_unlocked: bool = False) -> _PlugSlot:
        slot = self._by_slug.get(str(slug).strip())
        if slot is None:
            raise ValueError(f"Unknown or disabled plug: {slug!r}")
        if require_unlocked and slot.locked:
            raise PermissionError(f"Plug '{slot.name}' ({slot.slug}) is locked.")
        return slot

    def _require_started_for(self, slot: _PlugSlot) -> None:
        if not slot.mock and not self._started:
            raise RuntimeError("PlugsDriver is not started.")

    def _make_device(self, slot: _PlugSlot) -> tinytuya.Device:
        dev = tinytuya.Device(
            slot.dev_id,
            address=slot.ip,
            local_key=slot.local_key,
            version=slot.version,
            persist=True,
        )
        dev.set_socketPersistent(True)
        dev.set_socketTimeout(self.timeout_s)
        dev.set_socketRetryLimit(1)
        if hasattr(dev, "set_sendRetryLimit"):
            dev.set_sendRetryLimit(1)
        return dev

    def _get_or_create_device_locked(self, slot: _PlugSlot) -> tinytuya.Device:
        if slot.dev is None:
            slot.dev = self._make_device(slot)
        return slot.dev

    def _drop_device_locked(self, slot: _PlugSlot) -> None:
        dev = slot.dev
        slot.dev = None
        _close_quietly(dev)

    def _drain_device_locked(self, slot: _PlugSlot) -> None:
        dev = slot.dev
        sock = getattr(dev, "socket", None) if dev is not None else None
        if sock is None:
            return
        try:
            for _ in range(16):
                ready, _, _ = select.select([sock], [], [], 0.0)
                if not ready:
                    break
                chunk = sock.recv(4096)
                if not chunk:
                    self._drop_device_locked(slot)
                    return
        except OSError:
            self._drop_device_locked(slot)

    def _seasonal_state_path(self):
        from pathlib import Path as _Path
        return _Path("data/seasonal_plugs_state.json")

    def _is_seasonal_in_use(self) -> bool:
        val = getattr(self, "_seasonal_in_use", None)
        if val is None:
            import json as _json
            val = False
            try:
                sp = self._seasonal_state_path()
                if sp.exists():
                    val = bool(_json.loads(sp.read_text(encoding="utf-8")).get("in_use", False))
            except Exception:
                val = False
            self._seasonal_in_use = val
        return bool(val)

    def set_seasonal_in_use(self, in_use: bool) -> dict[str, Any]:
        """Toggle whether seasonal plugs are currently deployed and should trigger offline warnings."""
        import json as _json
        flag = bool(in_use)
        with self._meta_lock:
            self._seasonal_in_use = flag
            for slot in self._slots:
                if "seasonal" in slot.groups and not slot.online:
                    slot.next_retry_mono = 0.0
                    slot.last_error = None if not flag else slot.last_error
        try:
            sp = self._seasonal_state_path()
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_text(_json.dumps({"in_use": flag}, indent=2), encoding="utf-8")
        except Exception:
            logger.exception("Failed to persist seasonal_plugs_state.json")
        logger.info("Seasonal plugs 'In Use' set to %s.", flag)
        self._publish()
        return self.get_state()

    def _mark_offline_locked(
        self,
        slot: _PlugSlot,
        error_text: str,
        *,
        allow_buffer: bool = False,
    ) -> bool:
        now = time.monotonic()
        total_fails = 0
        is_seasonal = "seasonal" in slot.groups
        quiet_seasonal = is_seasonal and not self._is_seasonal_in_use()
        display_error = "Seasonal (stored)" if quiet_seasonal else error_text
        with self._meta_lock:
            slot.fail_count += 1
            if quiet_seasonal:
                delay = min(1800.0, 30.0 * (2 ** min(slot.fail_count - 1, 6)))
            else:
                delay = min(60.0, 5.0 * (2 ** min(slot.fail_count - 1, 4)))
            slot.next_retry_mono = now + delay
            if allow_buffer and slot.online and slot.fail_count < self.offline_after_failures:
                buffered_count = slot.fail_count
                changed = False
            else:
                buffered_count = 0
                changed = slot.online or slot.last_error != display_error
                slot.online = False
                slot.last_error = display_error
                total_fails = slot.fail_count
        if buffered_count:
            logger.warning(
                "Smart plug '%s' transient failure (%d/%d before offline; next check in %.0fs): %s",
                slot.slug,
                buffered_count,
                self.offline_after_failures,
                delay,
                error_text,
            )
        elif changed:
            if quiet_seasonal:
                logger.info(
                    "Seasonal plug '%s' is unplugged/offline (next quiet check in %.0fs).",
                    slot.slug,
                    delay,
                )
            else:
                logger.warning(
                    "Smart plug '%s' marked OFFLINE after %d failure(s) (next retry in %.0fs): %s",
                    slot.slug,
                    total_fails,
                    delay,
                    error_text,
                )
        return changed

    def _mark_online_locked(self, slot: _PlugSlot, new_dps: dict[str, Any]) -> bool:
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
        if prev_fails > 0:
            if was_online:
                logger.info(
                    "Smart plug '%s' recovered after %d buffered failure(s).",
                    slot.slug,
                    prev_fails,
                )
            else:
                logger.info(
                    "Smart plug '%s' back ONLINE after %d failure(s).",
                    slot.slug,
                    prev_fails,
                )
        return changed

    @staticmethod
    def _format_tapo_error(exc: Exception) -> str:
        raw = str(exc)
        low = raw.lower()
        if "hostunreachable" in low or "no route to host" in low:
            return "Host unreachable (unplugged or off Wi-Fi)"
        if "timedout" in low or "timed out" in low or "timeout" in low:
            return "Connection timed out"
        if "connectionrefused" in low or "connection refused" in low:
            return "Connection refused"
        if "connectionreset" in low or "connection reset" in low:
            return "Connection reset"
        if "invalidcredentials" in low or "403" in low or "401" in low:
            return "Authentication failed (check Tapo credentials)"
        text = f"{type(exc).__name__}: {raw}"
        return text if len(text) <= 120 else text[:117] + "..."

    def _poll_tapo_locked(self, slot: _PlugSlot) -> bool:
        if TapoApiClient is None:
            return self._mark_offline_locked(slot, "tapo package not installed")
        if not self._tapo_user or not self._tapo_pass:
            return self._mark_offline_locked(slot, "Missing TAPO_USERNAME/TAPO_PASSWORD in .env")
        if not slot.ip:
            return self._mark_offline_locked(slot, "Missing IP address")

        async def _fetch() -> dict[str, Any]:
            client = TapoApiClient(self._tapo_user, self._tapo_pass)
            dev = await client.p100(slot.ip)
            return (await dev.get_device_info()).to_dict()

        try:
            info = asyncio.run(_fetch())
            slot.rssi = info.get("rssi")
            return self._mark_online_locked(slot, {slot.switch_dp: bool(info.get("device_on", False))})
        except Exception as exc:
            return self._mark_offline_locked(slot, self._format_tapo_error(exc), allow_buffer=True)

    def _send_tapo_locked(self, slot: _PlugSlot, payload: dict[str, Any]) -> tuple[str | None, bool]:
        if TapoApiClient is None:
            return "tapo package not installed", self._mark_offline_locked(slot, "tapo package not installed")
        if not self._tapo_user or not self._tapo_pass:
            err = "Missing TAPO_USERNAME/TAPO_PASSWORD in .env"
            return err, self._mark_offline_locked(slot, err)
        if not slot.ip:
            return "Missing IP address", self._mark_offline_locked(slot, "Missing IP address")
        if slot.switch_dp not in payload:
            return "Only power On/Off is supported on Tapo P100", False

        turning_on = bool(payload[slot.switch_dp])

        async def _switch() -> None:
            client = TapoApiClient(self._tapo_user, self._tapo_pass)
            dev = await client.p100(slot.ip)
            if turning_on:
                await dev.on()
            else:
                await dev.off()

        try:
            asyncio.run(_switch())
            return None, self._mark_online_locked(slot, {slot.switch_dp: turning_on})
        except Exception as exc:
            err = self._format_tapo_error(exc)
            return err, self._mark_offline_locked(slot, err, allow_buffer=True)

    def _shelly_rpc(self, ip: str, path: str) -> dict[str, Any]:
        url = f"http://{ip}/rpc/{path}"
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=min(self.timeout_s, 3.0)) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _poll_shelly_locked(self, slot: _PlugSlot) -> bool:
        if not slot.ip:
            return self._mark_offline_locked(slot, "Missing IP address")
        try:
            data = self._shelly_rpc(slot.ip, "Switch.GetStatus?id=0")
            dps: dict[str, Any] = {slot.switch_dp: bool(data.get("output", False))}
            if slot.metering:
                if "apower" in data and data["apower"] is not None:
                    dps[self.dp_map["power_raw"]] = round(float(data["apower"]) / self.power_scale)
                if "voltage" in data and data["voltage"] is not None:
                    dps[self.dp_map["voltage_raw"]] = round(float(data["voltage"]) / self.voltage_scale)
                if "current" in data and data["current"] is not None:
                    dps[self.dp_map["current_ma"]] = round(float(data["current"]) * 1000)
            return self._mark_online_locked(slot, dps)
        except Exception as exc:
            return self._mark_offline_locked(slot, f"{type(exc).__name__}: {exc}", allow_buffer=True)

    def _send_shelly_locked(self, slot: _PlugSlot, payload: dict[str, Any]) -> tuple[str | None, bool]:
        if not slot.ip:
            return "Missing IP address", self._mark_offline_locked(slot, "Missing IP address")
        if slot.switch_dp not in payload:
            return "Only power On/Off is supported on Shelly relays", False
        turning_on = bool(payload[slot.switch_dp])
        on_str = "true" if turning_on else "false"
        try:
            self._shelly_rpc(slot.ip, f"Switch.Set?id=0&on={on_str}")
            return None, self._mark_online_locked(slot, {slot.switch_dp: turning_on})
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            return err, self._mark_offline_locked(slot, err, allow_buffer=True)

    def _poll_slot(self, slot: _PlugSlot) -> bool:
        if slot.mock:
            return False
        with slot.lock:
            if slot.provider == "tapo":
                return self._poll_tapo_locked(slot)
            if slot.provider == "shelly":
                return self._poll_shelly_locked(slot)
            if not slot.local_key:
                return self._mark_offline_locked(slot, f"Missing local_key for {mask_dev_id(slot.dev_id)}")
            if not slot.ip:
                return self._mark_offline_locked(slot, "Missing IP address")

            max_attempts = 1 + self.transient_retries
            err = "Unknown poll error"
            is_transient = False
            for attempt in range(1, max_attempts + 1):
                self._drain_device_locked(slot)
                dev = self._get_or_create_device_locked(slot)
                try:
                    status = dev.status()
                except OSError as exc:
                    err = f"{type(exc).__name__}: {exc}"
                    is_transient = True
                    self._drop_device_locked(slot)
                except Exception as exc:
                    err = f"{type(exc).__name__}: {exc}"
                    is_transient = False
                    self._drop_device_locked(slot)
                else:
                    if isinstance(status, dict) and isinstance(status.get("dps"), dict):
                        return self._mark_online_locked(slot, status["dps"])
                    err = _format_tuya_error(status)
                    is_transient = _is_transient_tuya_reply(status)
                    self._drop_device_locked(slot)

                if not is_transient or attempt >= max_attempts:
                    break
                logger.debug(
                    "Smart plug '%s' poll attempt %d/%d failed (%s); retrying in %.2fs.",
                    slot.slug,
                    attempt,
                    max_attempts,
                    err,
                    self.retry_delay_s,
                )
                if self.retry_delay_s > 0 and self._stop_event.wait(self.retry_delay_s):
                    break

            return self._mark_offline_locked(slot, err, allow_buffer=is_transient)

    def _send_slot_locked(self, slot: _PlugSlot, payload: dict[str, Any]) -> tuple[str | None, bool]:
        if slot.mock:
            merged = dict(payload)
            if slot.metering and slot.switch_dp in merged:
                turning_on = bool(merged[slot.switch_dp])
                merged.setdefault(self.dp_map["current_ma"], 180 if turning_on else 0)
                merged.setdefault(self.dp_map["power_raw"], 425 if turning_on else 0)
            return None, self._mark_online_locked(slot, merged)

        if slot.provider == "tapo":
            return self._send_tapo_locked(slot, payload)
        if slot.provider == "shelly":
            return self._send_shelly_locked(slot, payload)

        if not slot.local_key:
            err = f"Missing local_key for {mask_dev_id(slot.dev_id)}"
            return err, self._mark_offline_locked(slot, err)
        if not slot.ip:
            return "Missing IP address", self._mark_offline_locked(slot, "Missing IP address")

        max_attempts = 1 + self.transient_retries
        err = "Unknown write error"
        is_transient = False
        for attempt in range(1, max_attempts + 1):
            self._drain_device_locked(slot)
            dev = self._get_or_create_device_locked(slot)
            try:
                reply = dev.set_multiple_values(payload, nowait=False)
            except OSError as exc:
                err = f"{type(exc).__name__}: {exc}"
                is_transient = True
                self._drop_device_locked(slot)
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}"
                is_transient = False
                self._drop_device_locked(slot)
            else:
                if isinstance(reply, dict) and "Err" in reply:
                    err = _format_tuya_error(reply)
                    is_transient = _is_transient_tuya_reply(reply)
                    self._drop_device_locked(slot)
                else:
                    merged = dict(payload)
                    if isinstance(reply, dict) and isinstance(reply.get("dps"), dict):
                        merged.update(reply["dps"])
                    return None, self._mark_online_locked(slot, merged)

            if not is_transient or attempt >= max_attempts:
                break
            logger.debug(
                "Smart plug '%s' write attempt %d/%d failed (%s); retrying in %.2fs.",
                slot.slug,
                attempt,
                max_attempts,
                err,
                self.retry_delay_s,
            )
            if self.retry_delay_s > 0 and self._stop_event.wait(self.retry_delay_s):
                break

        return err, self._mark_offline_locked(slot, err, allow_buffer=is_transient)

    def _send_slot(self, slot: _PlugSlot, payload: dict[str, Any]) -> tuple[str | None, bool]:
        with slot.lock:
            return self._send_slot_locked(slot, payload)

    def _maintenance_loop(self) -> None:
        while not self._stop_event.wait(5.0):
            try:
                now = time.monotonic()
                due: list[_PlugSlot] = []
                with self._meta_lock:
                    for slot in self._slots:
                        if slot.mock:
                            continue
                        if slot.online and slot.fail_count == 0:
                            if (now - slot.last_io_mono) >= self.poll_interval_s:
                                due.append(slot)
                        elif now >= slot.next_retry_mono:
                            due.append(slot)
                if not due or self._pool is None:
                    continue
                futures = [self._pool.submit(self._poll_slot, slot) for slot in due]
                if any(fut.result() for fut in as_completed(futures)):
                    self._publish()
            except Exception:
                logger.exception("Unexpected error in smart plugs poll loop")

    def start(self, poll_now: bool = True) -> dict[str, Any]:
        """Seed mock plugs and start the background polling loop for active live plugs."""
        if self._started:
            return self.get_state()
        self._started = True
        self._stop_event.clear()

        dp = self.dp_map
        mock_seeded = False
        for slot in self._slots:
            if not slot.mock:
                continue
            seed: dict[str, Any] = {
                slot.switch_dp: False,
                dp["countdown"]: 0,
                dp["relay_status"]: "memory",
            }
            if slot.metering:
                seed[dp["current_ma"]] = 0
                seed[dp["power_raw"]] = 0
                seed[dp["voltage_raw"]] = 2380
            with slot.lock:
                self._mark_online_locked(slot, seed)
            mock_seeded = True

        live_slots = [slot for slot in self._slots if not slot.mock]
        if live_slots:
            self._pool = ThreadPoolExecutor(
                max_workers=len(live_slots),
                thread_name_prefix="tuya-plug",
            )
            if poll_now:
                self.refresh_all()
            self._bg_thread = threading.Thread(
                target=self._maintenance_loop,
                name="tuya-plug-poll",
                daemon=True,
            )
            self._bg_thread.start()
        elif mock_seeded:
            self._publish()

        state = self.get_state()
        logger.info(
            "PlugsDriver started (%d/%d active online, %d spares).",
            state["online_count"],
            state["total_count"],
            state["spare_count"],
        )
        return state

    def stop(self) -> None:
        """Stop background polling and wait for in-flight socket requests to exit."""
        if not self._started:
            return
        self._started = False
        self._stop_event.set()
        if self._bg_thread is not None:
            self._bg_thread.join(timeout=5.0)
            self._bg_thread = None
        if self._pool is not None:
            self._pool.shutdown(wait=True)
            self._pool = None
        for slot in self._slots:
            with slot.lock:
                self._drop_device_locked(slot)
        logger.info("PlugsDriver stopped.")

    def _format_plug(self, slot: _PlugSlot) -> dict[str, Any]:
        with self._meta_lock:
            online = slot.online
            dps = dict(slot.dps)
            last_seen = slot.last_seen
            last_error = slot.last_error

        dp = self.dp_map
        current_ma: int | None = None
        power_w: float | None = None
        voltage_v: float | None = None
        if slot.metering:
            raw_cur = _num_or_none(dps.get(dp["current_ma"]))
            raw_pwr = _num_or_none(dps.get(dp["power_raw"]))
            raw_volt = _num_or_none(dps.get(dp["voltage_raw"]))
            current_ma = int(round(raw_cur)) if raw_cur is not None else None
            power_w = round(raw_pwr * self.power_scale, 1) if raw_pwr is not None else None
            voltage_v = round(raw_volt * self.voltage_scale, 1) if raw_volt is not None else None

        return {
            "slug": slot.slug,
            "label": slot.label,
            "name": slot.name,
            "online": online,
            "on": bool(dps.get(slot.switch_dp, False)),
            "locked": slot.locked,
            "groups": list(slot.groups),
            "seasonal": "seasonal" in slot.groups,
            "metering": slot.metering,
            "mock": slot.mock,
            "provider": slot.provider,
            "rssi": slot.rssi,
            "power_w": power_w,
            "voltage_v": voltage_v,
            "current_ma": current_ma,
            "countdown": dps.get(dp["countdown"]),
            "relay_status": dps.get(dp["relay_status"]),
            "last_seen": last_seen,
            "last_error": last_error,
        }

    def get_plug(self, slug: str) -> dict[str, Any]:
        """Return the latest cached snapshot for one enabled plug."""
        return self._format_plug(self._get_slot(slug))

    def get_state(self) -> dict[str, Any]:
        """Return the latest cached snapshot and combined wattage for all active plugs."""
        plugs = [self._format_plug(slot) for slot in self._slots]
        watts = [p["power_w"] for p in plugs if p["online"] and p["power_w"] is not None]
        groups = sorted({g for p in plugs for g in p["groups"]})
        seasonal_in_use = self._is_seasonal_in_use()
        offline_alert_count = sum(
            1 for p in plugs if not p["online"] and (seasonal_in_use or not p["seasonal"])
        )
        return {
            "enabled": bool(self._slots),
            "online_count": sum(1 for p in plugs if p["online"]),
            "total_count": len(plugs),
            "offline_alert_count": offline_alert_count,
            "seasonal_in_use": seasonal_in_use,
            "spare_count": self.spare_count,
            "any_on": any(p["online"] and p["on"] for p in plugs),
            "total_power_w": round(sum(watts), 1),
            "groups": groups,
            "plugs": plugs,
        }

    def refresh_one(self, slug: str) -> dict[str, Any]:
        """Poll a single enabled plug immediately and broadcast if its state changed."""
        slot = self._get_slot(slug)
        self._require_started_for(slot)
        if self._poll_slot(slot):
            self._publish()
        return self._format_plug(slot)

    def refresh_all(self) -> dict[str, Any]:
        """Poll all enabled live plugs in parallel and broadcast the updated snapshot."""
        live_slots = [slot for slot in self._slots if not slot.mock]
        if live_slots:
            if not self._started or self._pool is None:
                raise RuntimeError("PlugsDriver is not started.")
            futures = [self._pool.submit(self._poll_slot, slot) for slot in live_slots]
            for fut in as_completed(futures):
                fut.result()
        self._publish()
        return self.get_state()

    def set_power(self, slug: str, on: bool) -> str | None:
        """Switch one unlocked enabled plug on or off; returns an error string or None."""
        slot = self._get_slot(slug, require_unlocked=True)
        self._require_started_for(slot)
        err, changed = self._send_slot(slot, {slot.switch_dp: bool(on)})
        if changed:
            self._publish()
        return err

    def toggle(self, slug: str) -> tuple[bool, str | None]:
        """Atomically flip one unlocked enabled plug; returns (target_state, error)."""
        slot = self._get_slot(slug, require_unlocked=True)
        self._require_started_for(slot)
        with slot.lock:
            with self._meta_lock:
                target = not bool(slot.dps.get(slot.switch_dp, False))
            err, changed = self._send_slot_locked(slot, {slot.switch_dp: target})
        if changed:
            self._publish()
        return target, err

    def set_countdown(self, slug: str, seconds: int) -> str | None:
        """Set or cancel (0) a plug's built-in hardware countdown timer (0-86400 s)."""
        slot = self._get_slot(slug, require_unlocked=True)
        self._require_started_for(slot)
        secs = clamp_int(seconds, 0, 86400)
        err, changed = self._send_slot(slot, {self.dp_map["countdown"]: secs})
        if changed:
            self._publish()
        return err

    def set_relay_status(self, slug: str, mode: str) -> str | None:
        """Set power-loss recovery mode ('off', 'on', or 'memory') on an unlocked plug."""
        clean = mode.strip().lower()
        if clean not in VALID_RELAY_STATUSES:
            raise ValueError(f"Invalid relay status {mode!r}; expected one of {VALID_RELAY_STATUSES}.")
        slot = self._get_slot(slug, require_unlocked=True)
        self._require_started_for(slot)
        err, changed = self._send_slot(slot, {self.dp_map["relay_status"]: clean})
        if changed:
            self._publish()
        return err

    def _set_many_power(self, targets: list[_PlugSlot], on: bool) -> dict[str, Any]:
        unlocked = [slot for slot in targets if not slot.locked]
        skipped = [slot.slug for slot in targets if slot.locked]
        if any(not slot.mock for slot in unlocked) and (not self._started or self._pool is None):
            raise RuntimeError("PlugsDriver is not started.")

        desired = bool(on)
        errors: dict[str, str] = {}
        any_changed = False
        if self._pool is None:
            for slot in unlocked:
                err, changed = self._send_slot(slot, {slot.switch_dp: desired})
                if err:
                    errors[slot.slug] = err
                any_changed = any_changed or changed
        else:
            futs = {
                self._pool.submit(self._send_slot, slot, {slot.switch_dp: desired}): slot.slug
                for slot in unlocked
            }
            for fut in as_completed(futs):
                slug = futs[fut]
                err, changed = fut.result()
                if err:
                    errors[slug] = err
                any_changed = any_changed or changed

        if any_changed:
            self._publish()
        updated = [slot.slug for slot in unlocked if slot.slug not in errors]
        return {"updated": updated, "skipped_locked": skipped, "errors": errors}

    def set_group_power(self, group: str, on: bool) -> dict[str, Any]:
        """Switch every unlocked enabled plug in a named group in parallel."""
        clean = group.strip()
        targets = [slot for slot in self._slots if clean in slot.groups]
        if not targets:
            raise ValueError(f"Unknown plug group: {group!r}")
        return self._set_many_power(targets, on)

    def all_off(self, exclude: tuple[str, ...] | set[str] | None = None) -> dict[str, Any]:
        """Turn off every unlocked enabled plug in parallel, skipping locked and excluded entries."""
        excluded = set(exclude or ())
        targets = [slot for slot in self._slots if slot.slug not in excluded]
        return self._set_many_power(targets, False)
