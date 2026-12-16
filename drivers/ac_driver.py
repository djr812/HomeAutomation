"""Async pychonet ECHONET Lite driver for the Mitsubishi Electric split A/C."""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from typing import Any

from drivers.base import StateHub, utc_now_iso

try:
    from pychonet import ECHONETAPIClient, Factory
    from pychonet.lib.udpserver import UDPServer
except ImportError:  # Handled inside start() so mock mode still works cleanly
    ECHONETAPIClient = None  # type: ignore[assignment]
    Factory = None  # type: ignore[assignment]
    UDPServer = None  # type: ignore[assignment]

logger = logging.getLogger("ha.drivers.ac_driver")

DEFAULT_EPCS: dict[str, int] = {
    "power": 0x80,
    "energy": 0x85,
    "fault_status": 0x88,
    "fault_code": 0x89,
    "power_saving": 0x8F,
    "runtime_sec": 0x9A,
    "fan_speed": 0xA0,
    "auto_direction": 0xA1,
    "swing": 0xA3,
    "vertical_vane": 0xA4,
    "horizontal_vane": 0xA5,
    "mode": 0xB0,
    "setpoint": 0xB3,
    "indoor_temp": 0xBB,
    "outdoor_temp": 0xBE,
}

# Raw single-byte ECHONET Lite EDT codes verified against live SG17B captures.
EDT_CODES: dict[str, dict[str, int]] = {
    "power": {"on": 0x30, "off": 0x31},
    "power_saving": {"on": 0x41, "off": 0x42},
    "mode": {
        "auto": 0x41,
        "cool": 0x42,
        "heat": 0x43,
        "dry": 0x44,
        "fan_only": 0x45,
    },
    "fan_speed": {
        "minimum": 0x31,
        "low": 0x32,
        "medium-low": 0x33,
        "medium-high": 0x35,
        "high": 0x36,
        "auto": 0x41,
    },
    "auto_direction": {"non-auto": 0x42, "auto-vert": 0x43},
    "swing": {"not-used": 0x31, "vert": 0x41, "horiz": 0x42, "vert-horiz": 0x43},
    "vertical_vane": {
        "upper": 0x41,
        "lower": 0x42,
        "central": 0x43,
        "upper-central": 0x44,
        "lower-central": 0x45,
    },
    "horizontal_vane": {
        "right": 0x51,
        "rc": 0x52,
        "center": 0x54,
        "lc": 0x58,
        "left": 0x60,
        "left-right": 0x61,
    },
}


def _to_int(value: Any) -> int:
    return int(value, 0) if isinstance(value, str) else int(value)


def _num_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _int_or_none(value: Any) -> int | None:
    num = _num_or_none(value)
    return int(round(num)) if num is not None else None


def _temp_or_none(value: Any) -> int | None:
    """Return measured ECHONET Lite temperature (°C), dropping sentinel codes like 0x7E (126)."""
    temp = _int_or_none(value)
    if temp is None or not (-127 <= temp <= 125):
        return None
    return temp


class AirconDriver:
    """Async controller providing batched ECHONET Lite polling and validated writes."""

    def __init__(self, ac_cfg: dict[str, Any], hub: StateHub | None = None) -> None:
        cfg = ac_cfg or {}
        self.enabled = bool(cfg.get("enabled", True))
        self.mock = bool(cfg.get("mock", False))
        self.name = str(cfg.get("name") or "Living/Media Room A/C")
        self.model = str(cfg.get("model") or "")
        self.ip = str(cfg.get("ip") or "").strip()
        self.port = int(cfg.get("port", 3610))
        raw_eoj = cfg.get("eoj") or [1, 48, 1]
        self.eoj = (int(raw_eoj[0]), int(raw_eoj[1]), int(raw_eoj[2]))
        self.batch_size = max(1, int(cfg.get("batch_size", 8)))
        self.poll_interval_s = max(5.0, float(cfg.get("poll_interval_seconds", 15.0)))
        self.timeout_s = max(1.0, float(cfg.get("socket_timeout_seconds", 5.0)))
        self.mode_change_delay_s = max(0.0, float(cfg.get("mode_change_delay_seconds", 1.0)))
        self.min_temp = int(cfg.get("min_temp", 16))
        self.max_temp = int(cfg.get("max_temp", 31))
        self.temp_step = max(1, int(cfg.get("temp_step", 1)))
        self.energy_scale_kwh = float(cfg.get("energy_scale_kwh", 0.001))

        self.epcs = {**DEFAULT_EPCS, **{k: _to_int(v) for k, v in (cfg.get("epcs") or {}).items()}}
        self._all_epcs = list(dict.fromkeys(self.epcs.values()))
        self._poll_epcs = list(self._all_epcs)

        self.modes: list[dict[str, Any]] = copy.deepcopy(cfg.get("modes") or [])
        self.fan_speeds: list[dict[str, Any]] = copy.deepcopy(cfg.get("fan_speeds") or [])
        self.vertical_vanes: list[dict[str, Any]] = copy.deepcopy(cfg.get("vertical_vanes") or [])
        self.horizontal_vanes: list[dict[str, Any]] = copy.deepcopy(cfg.get("horizontal_vanes") or [])
        self.presets: dict[str, Any] = copy.deepcopy(cfg.get("presets") or {})

        auto_cfg = cfg.get("auto_direction") or {}
        self._auto_vert = str(auto_cfg.get("auto_vert") or "auto-vert")
        self._auto_manual = str(auto_cfg.get("manual") or "non-auto")

        swing_cfg = cfg.get("swing_matrix") or {}
        self._swing_off = str(swing_cfg.get("off") or "not-used")
        self._swing_vert = str(swing_cfg.get("vert") or "vert")
        self._swing_horiz = str(swing_cfg.get("horiz") or "horiz")
        self._swing_both = str(swing_cfg.get("both") or "vert-horiz")

        self._valid_modes = {str(m["value"]) for m in self.modes if "value" in m}
        self._valid_fans = {str(f["value"]) for f in self.fan_speeds if "value" in f}
        self._vert_lookup, self._vert_val_to_key = self._index_vanes(self.vertical_vanes)
        self._horiz_lookup, self._horiz_val_to_key = self._index_vanes(self.horizontal_vanes)

        self._hub = hub
        self._udp: Any = None
        self._client: Any = None
        self._device: Any = None
        self._io_lock = asyncio.Lock()
        self._stop_event: asyncio.Event | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._started = False

        self._online = False
        self._raw: dict[int, Any] = {}
        self._last_seen: str | None = None
        self._last_error: str | None = None
        self._fail_count = 0

    @staticmethod
    def _index_vanes(
        entries: list[dict[str, Any]],
    ) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        lookup: dict[str, dict[str, Any]] = {}
        val_to_key: dict[str, str] = {}
        for item in entries:
            key = str(item["key"])
            lookup[key] = item
            val = item.get("value")
            if val is not None:
                val_str = str(val)
                lookup[val_str] = item
                if item.get("kind") == "fixed":
                    val_to_key[val_str] = key
        return lookup, val_to_key

    def _split_swing(self, swing_val: Any) -> tuple[bool, bool]:
        return (
            swing_val in (self._swing_vert, self._swing_both),
            swing_val in (self._swing_horiz, self._swing_both),
        )

    def _compose_swing(self, vert: bool, horiz: bool) -> str:
        if vert and horiz:
            return self._swing_both
        if vert:
            return self._swing_vert
        if horiz:
            return self._swing_horiz
        return self._swing_off

    @staticmethod
    def _encode_field(field: str, value: str) -> int:
        code = EDT_CODES[field].get(value)
        if code is None:
            raise ValueError(f"No raw ECHONET Lite byte mapping for {field}={value!r}.")
        return code

    def _publish(self) -> None:
        if self._hub is not None:
            self._hub.publish("aircon", self.get_state())

    def _mark_offline(self, error_text: str) -> bool:
        changed = self._online or self._last_error != error_text
        self._online = False
        self._last_error = error_text
        self._fail_count += 1
        if self._fail_count >= 3:
            self._device = None
        return changed

    def _mark_online(self, updates: dict[int, Any]) -> bool:
        merged = {**self._raw, **updates}
        changed = (not self._online) or (merged != self._raw) or (self._last_error is not None)
        self._online = True
        self._raw = merged
        self._last_seen = utc_now_iso()
        self._last_error = None
        self._fail_count = 0
        return changed

    def _close_transport(self) -> None:
        if self._client is not None and hasattr(self._client, "unregister_host"):
            try:
                self._client.unregister_host(self.ip)
            except Exception:
                pass
        if self._udp is not None:
            for target, method in (
                (self._udp, "stop"),
                (self._udp, "close"),
                (getattr(self._udp, "_sock", None), "close"),
            ):
                fn = getattr(target, method, None)
                if callable(fn):
                    try:
                        fn()
                        break
                    except Exception:
                        pass
        self._device = None
        self._client = None
        self._udp = None

    def _ensure_transport_locked(self) -> bool:
        if self._client is not None:
            return True
        if UDPServer is None or ECHONETAPIClient is None or Factory is None:
            self._mark_offline("pychonet is not installed (run: pip install pychonet).")
            return False
        try:
            loop = asyncio.get_running_loop()
            udp = UDPServer()
            udp.run("0.0.0.0", self.port, loop=loop)
            client = ECHONETAPIClient(server=udp)
            if hasattr(client, "configure"):
                client.configure(
                    message_timeout=max(10, int(round(self.timeout_s * 10))),
                    logger=logger.debug,
                )
            self._udp = udp
            self._client = client
            logger.info("AirconDriver ECHONET Lite UDP listener ready on 0.0.0.0:%d.", self.port)
            return True
        except Exception as exc:
            self._close_transport()
            self._mark_offline(f"{type(exc).__name__}: {exc}")
            return False

    async def _connect_locked(self) -> bool:
        if self._device is not None:
            return True
        if not self.ip:
            self._mark_offline("Missing A/C IP address")
            return False
        if self._client is None and not self._ensure_transport_locked():
            return False
        try:
            await asyncio.wait_for(self._client.discover(self.ip), timeout=self.timeout_s)
            await asyncio.wait_for(
                self._client.getAllPropertyMaps(self.ip, *self.eoj),
                timeout=self.timeout_s * 2,
            )
            device = Factory(self.ip, self._client, *self.eoj)
        except Exception as exc:
            if isinstance(exc, OSError):
                self._close_transport()
            self._mark_offline(f"{type(exc).__name__}: {exc}")
            return False

        get_map_fn = getattr(device, "getGetMap", None)
        if callable(get_map_fn):
            supported = get_map_fn() or []
            if supported:
                supported_set = {_to_int(epc) for epc in supported}
                filtered = [epc for epc in self._all_epcs if epc in supported_set]
                if filtered:
                    self._poll_epcs = filtered
        self._device = device
        return True

    async def _poll_locked(self, force_reconnect: bool = False) -> bool:
        if self.mock:
            return False
        if not self._online:
            self._device = None
            if self._client is not None and (force_reconnect or self._fail_count >= 2):
                self._close_transport()
        elif force_reconnect:
            self._device = None
        if not await self._connect_locked():
            return True

        collected: dict[int, Any] = {}
        for idx in range(0, len(self._poll_epcs), self.batch_size):
            chunk = self._poll_epcs[idx : idx + self.batch_size]
            try:
                reply = await asyncio.wait_for(self._device.update(chunk), timeout=self.timeout_s)
            except Exception as exc:
                if isinstance(exc, OSError):
                    self._close_transport()
                return self._mark_offline(f"{type(exc).__name__}: {exc}")
            if isinstance(reply, dict) and reply:
                for key, val in reply.items():
                    collected[_to_int(key)] = val
            elif len(chunk) == 1 and reply is not None and reply is not False:
                collected[chunk[0]] = reply
            else:
                return self._mark_offline(f"Empty reply reading EPC batch starting at 0x{chunk[0]:02X}")

        return self._mark_online(collected)

    async def _send_writes_locked(
        self, writes: list[tuple[int, Any, int]]
    ) -> tuple[str | None, bool]:
        """Write ordered (epc, decoded_value, raw_edt) tuples sequentially."""
        if not writes:
            return None, False
        if self.mock:
            return None, self._mark_online({epc: val for epc, val, _ in writes})
        if not self._started:
            raise RuntimeError("AirconDriver is not started.")
        if not await self._connect_locked():
            return self._last_error or "offline", True

        applied: dict[int, Any] = {}
        for epc, decoded_val, raw_edt in writes:
            try:
                result = await asyncio.wait_for(
                    self._device.setMessage(epc, raw_edt),
                    timeout=self.timeout_s,
                )
            except (TypeError, ValueError) as exc:
                err = f"{type(exc).__name__}: {exc}"
                if applied:
                    self._mark_online(applied)
                self._last_error = err
                return err, True
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}"
                if isinstance(exc, OSError):
                    self._close_transport()
                changed = self._mark_online(applied) if applied else False
                return err, self._mark_offline(err) or changed
            if result is False:
                err = f"Adapter rejected write to EPC 0x{epc:02X}"
                changed = self._mark_online(applied) if applied else False
                self._last_error = err
                return err, True if not changed else changed
            applied[epc] = decoded_val

        return None, self._mark_online(applied)

    def _next_poll_delay(self) -> float:
        if self._online or self._fail_count == 0:
            return self.poll_interval_s
        return min(60.0, 5.0 * (2 ** min(self._fail_count - 1, 4)))

    async def _poll_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._next_poll_delay())
                break
            except asyncio.TimeoutError:
                pass
            try:
                async with self._io_lock:
                    changed = await self._poll_locked()
                if changed:
                    self._publish()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unexpected error in A/C poll loop")

    async def start(self, poll_now: bool = True) -> dict[str, Any]:
        """Open the ECHONET Lite UDP listener (or seed mock state) and start polling."""
        if self._started or not self.enabled:
            return self.get_state()
        self._started = True
        self._stop_event = asyncio.Event()

        if self.mock:
            epc = self.epcs
            self._mark_online(
                {
                    epc["power"]: "off",
                    epc["energy"]: 46100,
                    epc["fault_status"]: "off",
                    epc["fault_code"]: {"fault classification": "No fault", "error code": 0},
                    epc["power_saving"]: "off",
                    epc["runtime_sec"]: 92040,
                    epc["fan_speed"]: "low",
                    epc["auto_direction"]: self._auto_manual,
                    epc["swing"]: self._swing_off,
                    epc["vertical_vane"]: "upper",
                    epc["horizontal_vane"]: "center",
                    epc["mode"]: "cool",
                    epc["setpoint"]: 24,
                    epc["indoor_temp"]: 24,
                    epc["outdoor_temp"]: 30,
                }
            )
            self._publish()
            logger.info("AirconDriver started in MOCK mode (%s).", self.name)
            return self.get_state()

        if UDPServer is None or ECHONETAPIClient is None or Factory is None:
            self._started = False
            raise RuntimeError("pychonet is not installed (run: pip install pychonet).")

        async with self._io_lock:
            bound = self._ensure_transport_locked()

        if bound and poll_now:
            await self.refresh(force_reconnect=True)
        elif not bound:
            self._publish()
        self._poll_task = asyncio.create_task(self._poll_loop(), name="echonet-ac-poll")
        logger.info(
            "AirconDriver started (%s @ %s:%d, online=%s, listener=%s).",
            self.name,
            self.ip,
            self.port,
            self._online,
            self._client is not None,
        )
        return self.get_state()

    async def stop(self) -> None:
        """Cancel background polling and release the UDP 3610 listener."""
        if not self._started:
            return
        self._started = False
        if self._stop_event is not None:
            self._stop_event.set()
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None
        async with self._io_lock:
            self._close_transport()
        logger.info("AirconDriver stopped.")

    def get_state(self) -> dict[str, Any]:
        """Return the latest cached A/C telemetry, vane selection, and UI metadata."""
        epc = self.epcs
        raw = self._raw
        power = raw.get(epc["power"])
        power_saving = raw.get(epc["power_saving"])
        auto_dir = raw.get(epc["auto_direction"])
        swing = raw.get(epc["swing"])
        vert_swing, horiz_swing = self._split_swing(swing)
        vert_raw = raw.get(epc["vertical_vane"])
        horiz_raw = raw.get(epc["horizontal_vane"])

        if auto_dir == self._auto_vert:
            vert_key: str | None = "auto"
        elif vert_swing:
            vert_key = "swing"
        else:
            vert_key = self._vert_val_to_key.get(str(vert_raw)) if vert_raw is not None else None

        if horiz_swing:
            horiz_key: str | None = "swing"
        else:
            horiz_key = self._horiz_val_to_key.get(str(horiz_raw)) if horiz_raw is not None else None

        raw_energy = _num_or_none(raw.get(epc["energy"]))
        energy_kwh = round(raw_energy * self.energy_scale_kwh, 3) if raw_energy is not None else None
        fault_status = raw.get(epc["fault_status"])

        return {
            "enabled": self.enabled,
            "mock": self.mock,
            "name": self.name,
            "model": self.model,
            "online": self._online,
            "on": power == "on",
            "mode": raw.get(epc["mode"]),
            "setpoint": _int_or_none(raw.get(epc["setpoint"])),
            "indoor_temp": _temp_or_none(raw.get(epc["indoor_temp"])),
            "outdoor_temp": _temp_or_none(raw.get(epc["outdoor_temp"])),
            "fan_speed": raw.get(epc["fan_speed"]),
            "power_saving": (power_saving == "on") if power_saving is not None else None,
            "auto_direction": auto_dir,
            "swing": swing,
            "vertical_swing": vert_swing,
            "horizontal_swing": horiz_swing,
            "vertical_vane": vert_raw,
            "vertical_vane_key": vert_key,
            "horizontal_vane": horiz_raw,
            "horizontal_vane_key": horiz_key,
            "energy_kwh": energy_kwh,
            "runtime_sec": _int_or_none(raw.get(epc["runtime_sec"])),
            "fault": fault_status not in (None, "off", False, 0x42),
            "fault_code": copy.deepcopy(raw.get(epc["fault_code"])),
            "min_temp": self.min_temp,
            "max_temp": self.max_temp,
            "temp_step": self.temp_step,
            "options": {
                "modes": copy.deepcopy(self.modes),
                "fan_speeds": copy.deepcopy(self.fan_speeds),
                "vertical_vanes": copy.deepcopy(self.vertical_vanes),
                "horizontal_vanes": copy.deepcopy(self.horizontal_vanes),
                "presets": copy.deepcopy(self.presets),
            },
            "last_seen": self._last_seen,
            "last_error": self._last_error,
        }

    async def refresh(self, force_reconnect: bool = False) -> dict[str, Any]:
        """Poll all configured EPC batches immediately and broadcast the snapshot."""
        if not self.enabled:
            return self.get_state()
        async with self._io_lock:
            await self._poll_locked(force_reconnect=force_reconnect)
        self._publish()
        return self.get_state()

    def _validate_inputs(
        self,
        *,
        mode: str | None,
        setpoint: int | float | None,
        fan_speed: str | None,
        vertical_vane: str | None,
        horizontal_vane: str | None,
    ) -> tuple[int | None, dict[str, Any] | None, dict[str, Any] | None]:
        if mode is not None and mode not in self._valid_modes:
            raise ValueError(f"Unsupported A/C mode {mode!r}; allowed: {sorted(self._valid_modes)}.")
        if fan_speed is not None and fan_speed not in self._valid_fans:
            raise ValueError(f"Unsupported fan speed {fan_speed!r}; allowed: {sorted(self._valid_fans)}.")

        target_temp: int | None = None
        if setpoint is not None:
            if isinstance(setpoint, bool) or not isinstance(setpoint, (int, float)):
                raise ValueError("Setpoint temperature must be a whole number.")
            target_temp = int(round(setpoint))
            if target_temp != setpoint:
                raise ValueError("Setpoint temperature must be a whole degree in °C.")
            if not (self.min_temp <= target_temp <= self.max_temp):
                raise ValueError(f"Setpoint must be between {self.min_temp} and {self.max_temp} °C.")

        vert_spec: dict[str, Any] | None = None
        if vertical_vane is not None:
            vert_spec = self._vert_lookup.get(vertical_vane.strip())
            if vert_spec is None:
                raise ValueError(f"Unsupported vertical vane {vertical_vane!r}.")

        horiz_spec: dict[str, Any] | None = None
        if horizontal_vane is not None:
            horiz_spec = self._horiz_lookup.get(horizontal_vane.strip())
            if horiz_spec is None:
                raise ValueError(f"Unsupported horizontal vane {horizontal_vane!r}.")

        return target_temp, vert_spec, horiz_spec

    async def apply_state(
        self,
        *,
        power: bool | None = None,
        mode: str | None = None,
        setpoint: int | float | None = None,
        fan_speed: str | None = None,
        power_saving: bool | None = None,
        vertical_vane: str | None = None,
        horizontal_vane: str | None = None,
    ) -> str | None:
        """Apply one or more validated A/C settings, honouring the mode settle delay."""
        if not self.enabled:
            return None
        target_temp, vert_spec, horiz_spec = self._validate_inputs(
            mode=mode,
            setpoint=setpoint,
            fan_speed=fan_speed,
            vertical_vane=vertical_vane,
            horizontal_vane=horizontal_vane,
        )

        epc = self.epcs
        async with self._io_lock:
            prev_mode = self._raw.get(epc["mode"])
            mode_changed = mode is not None and mode != prev_mode
            phase1: list[tuple[int, Any, int]] = []
            phase2: list[tuple[int, Any, int]] = []

            if power is True:
                phase1.append((epc["power"], "on", self._encode_field("power", "on")))
            if mode is not None:
                phase1.append((epc["mode"], mode, self._encode_field("mode", mode)))

            if target_temp is not None:
                phase2.append((epc["setpoint"], target_temp, target_temp))
            if fan_speed is not None:
                phase2.append((epc["fan_speed"], fan_speed, self._encode_field("fan_speed", fan_speed)))
            if power_saving is not None:
                ps_val = "on" if power_saving else "off"
                phase2.append((epc["power_saving"], ps_val, self._encode_field("power_saving", ps_val)))

            if vert_spec is not None or horiz_spec is not None:
                cur_swing = self._raw.get(epc["swing"])
                vert_swing, horiz_swing = self._split_swing(cur_swing)
                clear_auto = False
                set_auto = False
                swing_touched = False

                if vert_spec is not None:
                    kind = vert_spec["kind"]
                    if kind == "auto":
                        set_auto = True
                        if vert_swing or cur_swing is None:
                            vert_swing = False
                            swing_touched = True
                    elif kind == "swing":
                        clear_auto = True
                        vert_swing = True
                        swing_touched = True
                    else:
                        clear_auto = True
                        vert_swing = False
                        swing_touched = True

                if horiz_spec is not None:
                    horiz_swing = horiz_spec["kind"] == "swing"
                    swing_touched = True

                if clear_auto:
                    phase2.append((epc["auto_direction"], self._auto_manual, self._encode_field("auto_direction", self._auto_manual)))
                if swing_touched:
                    new_swing = self._compose_swing(vert_swing, horiz_swing)
                    phase2.append((epc["swing"], new_swing, self._encode_field("swing", new_swing)))
                if set_auto:
                    phase2.append((epc["auto_direction"], self._auto_vert, self._encode_field("auto_direction", self._auto_vert)))
                if vert_spec is not None and vert_spec["kind"] == "fixed":
                    v_val = str(vert_spec["value"])
                    phase2.append((epc["vertical_vane"], v_val, self._encode_field("vertical_vane", v_val)))
                if horiz_spec is not None and horiz_spec["kind"] == "fixed":
                    h_val = str(horiz_spec["value"])
                    phase2.append((epc["horizontal_vane"], h_val, self._encode_field("horizontal_vane", h_val)))

            if power is False:
                phase2.append((epc["power"], "off", self._encode_field("power", "off")))

            err1, changed1 = await self._send_writes_locked(phase1)
            if err1:
                if changed1:
                    self._publish()
                return err1

            if mode_changed and self.mode_change_delay_s > 0:
                if phase2 or not self.mock:
                    await asyncio.sleep(self.mode_change_delay_s)

            err2, changed2 = await self._send_writes_locked(phase2)
            polled = False
            if not err2 and mode_changed and not phase2 and not self.mock:
                polled = await self._poll_locked()

        if changed1 or changed2 or polled:
            self._publish()
        return err2

    async def set_power(self, on: bool) -> str | None:
        return await self.apply_state(power=bool(on))

    async def set_mode(self, mode: str) -> str | None:
        return await self.apply_state(mode=mode)

    async def set_temperature(self, temp_c: int) -> str | None:
        return await self.apply_state(setpoint=temp_c)

    async def set_fan_speed(self, fan_speed: str) -> str | None:
        return await self.apply_state(fan_speed=fan_speed)

    async def set_power_saving(self, enabled: bool) -> str | None:
        return await self.apply_state(power_saving=bool(enabled))

    async def set_vertical_vane(self, vane: str) -> str | None:
        return await self.apply_state(vertical_vane=vane)

    async def set_horizontal_vane(self, vane: str) -> str | None:
        return await self.apply_state(horizontal_vane=vane)
