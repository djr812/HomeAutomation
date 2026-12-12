"""Background Lightning Chaser sweep engine built on BarLightsDriver."""

from __future__ import annotations

import copy
import logging
import math
import threading
import time
from typing import Any

from drivers.bar_lights import BarLightsDriver
from drivers.base import StateHub, clamp_int, encode_hsv, utc_now_iso

logger = logging.getLogger("ha.effects")

# 3-globe comet tails as (hue 0-360, saturation 0-1000, value 10-1000): [lead, mid, tail]
COMET_PALETTES: dict[str, list[tuple[int, int, int]]] = {
    "far": [(220, 700, 750), (226, 900, 500), (230, 1000, 250)],
    "mid": [(205, 100, 1000), (200, 750, 700), (228, 1000, 300)],
    "close": [(205, 50, 1000), (200, 750, 750), (228, 1000, 350)],
}
DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "close": {"max_km": 10.0, "step_ms": 160, "bounce": True},
    "mid": {"max_km": 20.0, "step_ms": 200, "bounce": False},
    "far": {"max_km": 40.0, "step_ms": 280, "bounce": False},
}
BACKDROP_HUE = 228
BACKDROP_SAT = 1000


def _validate_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number.")
    num = float(value)
    if math.isnan(num) or math.isinf(num):
        raise ValueError(f"{name} must be finite.")
    return num


def _normalize_profiles(raw_profiles: Any) -> dict[str, dict[str, Any]]:
    source = raw_profiles if isinstance(raw_profiles, dict) else {}
    normalized: dict[str, dict[str, Any]] = {}
    for name, defaults in DEFAULT_PROFILES.items():
        override = source.get(name) if isinstance(source.get(name), dict) else {}
        merged = {**defaults, **override}
        normalized[name] = {
            "max_km": max(0.1, float(merged["max_km"])),
            "step_ms": clamp_int(merged["step_ms"], 50, 2000),
            "bounce": bool(merged["bounce"]),
        }
    return dict(sorted(normalized.items(), key=lambda item: item[1]["max_km"]))


def build_comet_frames(
    slots: list[int],
    *,
    bounce: bool,
    reverse: bool,
    palette_hex: list[str],
    bg_hex: str,
) -> list[dict[int, str]]:
    """Precompute target HSV hex values keyed by physical bulb slot for each step."""
    path = list(slots)
    if reverse:
        path.reverse()
    if bounce and len(path) > 1:
        path = path + path[-2::-1]

    tail_len = len(palette_hex)
    frames: list[dict[int, str]] = []
    for step in range(len(path) + tail_len):
        frame = {slot: bg_hex for slot in slots}
        # Apply tail first so the brightest lead spark stays on top during a bounce.
        for offset in range(tail_len - 1, -1, -1):
            pos = step - offset
            if 0 <= pos < len(path):
                frame[path[pos]] = palette_hex[offset]
        frames.append(frame)
    return frames


class LightningChaser:
    """Coordinates guarded, non-overlapping comet sweeps across the bar downlights."""

    def __init__(
        self,
        bar_lights: BarLightsDriver,
        hub: StateHub | None = None,
        *,
        prime_settle_s: float = 0.25,
    ) -> None:
        self._bar = bar_lights
        self._hub = hub
        self._prime_settle_s = max(0.0, float(prime_settle_s))

        cfg = bar_lights.chaser_cfg if isinstance(bar_lights.chaser_cfg, dict) else {}
        self._enabled = bool(cfg.get("enabled", True))
        self._only_when_on = bool(cfg.get("only_when_on", True))
        self._mute_in_darts = bool(cfg.get("mute_in_darts", True))
        self._cooldown_s = clamp_int(cfg.get("cooldown_seconds", 45), 0, 3600)
        self._bg_v = clamp_int(cfg.get("bg_v", 40), 10, 1000)
        self._reverse = bool(cfg.get("reverse", False))
        self._profiles = _normalize_profiles(cfg.get("profiles"))

        self._darts_mode = False
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._running = False
        self._active_profile: str | None = None
        self._active_thread: threading.Thread | None = None

        self._last_triggered_mono: float | None = None
        self._last_triggered_at: str | None = None
        self._last_completed_at: str | None = None
        self._last_profile: str | None = None
        self._last_distance_km: float | None = None
        self._last_source: str | None = None
        self._last_result: str | None = None
        self._last_duration_ms: float | None = None
        self._last_overruns = 0
        self._last_skip_reason: str | None = None
        self._last_skip_at: str | None = None

    @property
    def profile_names(self) -> tuple[str, ...]:
        return tuple(self._profiles.keys())

    def _publish(self) -> None:
        if self._hub is not None:
            self._hub.publish("lightning", self.get_state())

    def _cooldown_remaining_locked(self) -> float:
        if self._last_triggered_mono is None or self._cooldown_s <= 0:
            return 0.0
        elapsed = time.monotonic() - self._last_triggered_mono
        return max(0.0, self._cooldown_s - elapsed)

    def cooldown_remaining(self) -> float:
        """Return remaining automated-trigger cooldown in seconds."""
        with self._lock:
            return self._cooldown_remaining_locked()

    def select_profile(self, distance_km: float) -> str | None:
        """Pick the closest sweep profile matching distance_km, or None if out of range."""
        dist = _validate_number(distance_km, "distance_km")
        if dist < 0:
            raise ValueError("distance_km must be 0 or greater.")
        for name, spec in self._profiles.items():
            if dist <= spec["max_km"]:
                return name
        return None

    def set_darts_mode(self, active: bool) -> dict[str, Any]:
        """Record whether Darts mode is active (used to mute automated storm sweeps)."""
        desired = bool(active)
        with self._lock:
            changed = self._darts_mode != desired
            self._darts_mode = desired
        state = self.get_state()
        if changed:
            self._publish()
        return state

    def update_settings(
        self,
        *,
        enabled: bool | None = None,
        only_when_on: bool | None = None,
        mute_in_darts: bool | None = None,
        cooldown_seconds: int | float | None = None,
        bg_v: int | float | None = None,
        reverse: bool | None = None,
    ) -> dict[str, Any]:
        """Update mutable runtime settings for automated and manual sweeps."""
        new_cd = clamp_int(_validate_number(cooldown_seconds, "cooldown_seconds"), 0, 3600) if cooldown_seconds is not None else None
        new_bg = clamp_int(_validate_number(bg_v, "bg_v"), 10, 1000) if bg_v is not None else None

        with self._lock:
            changed = False
            for attr, val in (
                ("_enabled", bool(enabled) if enabled is not None else None),
                ("_only_when_on", bool(only_when_on) if only_when_on is not None else None),
                ("_mute_in_darts", bool(mute_in_darts) if mute_in_darts is not None else None),
                ("_cooldown_s", new_cd),
                ("_bg_v", new_bg),
                ("_reverse", bool(reverse) if reverse is not None else None),
            ):
                if val is not None and getattr(self, attr) != val:
                    setattr(self, attr, val)
                    changed = True

        state = self.get_state()
        if changed:
            self._publish()
        return state

    def get_state(self) -> dict[str, Any]:
        """Return a JSON-safe snapshot of chaser configuration and last run stats."""
        with self._lock:
            return {
                "enabled": self._enabled,
                "only_when_on": self._only_when_on,
                "mute_in_darts": self._mute_in_darts,
                "darts_mode": self._darts_mode,
                "cooldown_seconds": self._cooldown_s,
                "cooldown_remaining_s": round(self._cooldown_remaining_locked(), 1),
                "bg_v": self._bg_v,
                "reverse": self._reverse,
                "running": self._running,
                "active_profile": self._active_profile,
                "profiles": copy.deepcopy(self._profiles),
                "last_triggered_at": self._last_triggered_at,
                "last_completed_at": self._last_completed_at,
                "last_profile": self._last_profile,
                "last_distance_km": self._last_distance_km,
                "last_source": self._last_source,
                "last_result": self._last_result,
                "last_duration_ms": self._last_duration_ms,
                "last_overruns": self._last_overruns,
                "last_skip_reason": self._last_skip_reason,
                "last_skip_at": self._last_skip_at,
            }

    def _record_skip(self, reason: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            self._last_skip_reason = reason
            self._last_skip_at = utc_now_iso()
        self._publish()
        return {"accepted": False, "reason": reason, **(extra or {})}

    def trigger(
        self,
        *,
        profile: str | None = None,
        distance_km: float | None = None,
        source: str = "manual",
        force: bool = False,
        step_ms_override: int | None = None,
        reverse_override: bool | None = None,
        bg_v_override: int | None = None,
        blocking: bool = False,
    ) -> dict[str, Any]:
        """Validate guardrails and run one lightning sweep (async daemon thread by default)."""
        dist: float | None = None
        if distance_km is not None:
            dist = round(_validate_number(distance_km, "distance_km"), 2)
            if dist < 0:
                raise ValueError("distance_km must be 0 or greater.")

        if profile is not None:
            prof_name = profile.strip().lower()
            if prof_name not in self._profiles:
                raise ValueError(f"Unknown lightning profile {profile!r}; allowed: {list(self._profiles)}.")
        elif dist is not None:
            matched = self.select_profile(dist)
            if matched is None:
                max_km = max(spec["max_km"] for spec in self._profiles.values())
                return self._record_skip("out_of_range", {"distance_km": dist, "max_km": max_km})
            prof_name = matched
        else:
            prof_name = "mid"

        spec = self._profiles[prof_name]
        step_ms = (
            clamp_int(_validate_number(step_ms_override, "step_ms_override"), 50, 2000)
            if step_ms_override is not None
            else int(spec["step_ms"])
        )
        override_bg = (
            clamp_int(_validate_number(bg_v_override, "bg_v_override"), 10, 1000)
            if bg_v_override is not None
            else None
        )
        bounce = bool(spec["bounce"])

        if not self._bar.enabled:
            return self._record_skip("bar_lights_disabled")

        bar_state = self._bar.get_state()
        with self._lock:
            if not force:
                if not self._enabled:
                    reason, extra = "disabled", None
                elif self._mute_in_darts and self._darts_mode:
                    reason, extra = "muted_in_darts", None
                elif (rem := self._cooldown_remaining_locked()) > 0:
                    reason, extra = "cooldown", {"retry_after_s": round(rem, 1)}
                else:
                    reason, extra = "", None
                if reason:
                    self._last_skip_reason = reason
                    self._last_skip_at = utc_now_iso()
                    should_publish_skip = True
                else:
                    should_publish_skip = False
            else:
                reason, extra, should_publish_skip = "", None, False

            if not should_publish_skip:
                if self._running:
                    reason, extra = "already_running", {"active_profile": self._active_profile}
                    self._last_skip_reason = reason
                    self._last_skip_at = utc_now_iso()
                    should_publish_skip = True
                elif bar_state["online_count"] == 0:
                    reason, extra = "no_online_bulbs", None
                    self._last_skip_reason = reason
                    self._last_skip_at = utc_now_iso()
                    should_publish_skip = True
                elif (not force) and self._only_when_on and (not bar_state["any_on"]):
                    reason, extra = "lights_off", None
                    self._last_skip_reason = reason
                    self._last_skip_at = utc_now_iso()
                    should_publish_skip = True
                else:
                    self._running = True
                    self._active_profile = prof_name
                    reverse = self._reverse if reverse_override is None else bool(reverse_override)
                    bg_v = self._bg_v if override_bg is None else override_bg

        if should_publish_skip:
            self._publish()
            return {"accepted": False, "reason": reason, **(extra or {})}

        if not self._bar.acquire_effect():
            with self._lock:
                self._running = False
                self._active_profile = None
            return self._record_skip("effect_busy")

        now_iso = utc_now_iso()
        with self._lock:
            self._cancel_event.clear()
            self._last_triggered_at = now_iso
            self._last_profile = prof_name
            self._last_distance_km = dist
            self._last_source = source
            self._last_skip_reason = None
            self._last_skip_at = None
            # Only automated (non-forced) triggers arm the storm cooldown window.
            if not force:
                self._last_triggered_mono = time.monotonic()

            run_args = (prof_name, step_ms, bounce, reverse, bg_v)
            if blocking:
                worker = None
                self._active_thread = threading.current_thread()
            else:
                worker = threading.Thread(
                    target=self._execute_sweep,
                    args=run_args,
                    name=f"lightning-{prof_name}",
                    daemon=True,
                )
                self._active_thread = worker

        self._publish()
        if worker is not None:
            worker.start()
        else:
            self._execute_sweep(*run_args)

        return {
            "accepted": True,
            "profile": prof_name,
            "step_ms": step_ms,
            "bounce": bounce,
            "reverse": reverse,
            "bg_v": bg_v,
            "distance_km": dist,
            "source": source,
        }

    def _execute_sweep(
        self,
        prof_name: str,
        step_ms: int,
        bounce: bool,
        reverse: bool,
        bg_v: int,
    ) -> None:
        snapshots: dict[int, dict[str, Any]] = {}
        primed = False
        result = "ok"
        overruns = 0
        started_mono = time.monotonic()

        try:
            snapshots = self._bar.snapshot_dps(refresh=False)
            if not snapshots:
                result = "no_online_bulbs"
                return

            dp = self._bar.dp_map
            bg_hex = encode_hsv(BACKDROP_HUE, BACKDROP_SAT, bg_v)
            prime_payload = {
                dp["switch"]: True,
                dp["mode"]: "colour",
                dp["colour_hsv"]: bg_hex,
            }
            primed = True
            prime_errs = self._bar.apply_raw_dps(
                {slot: prime_payload for slot in snapshots},
                nowait=False,
                publish=False,
            )
            if prime_errs:
                logger.warning("Lightning prime warnings (%s): %s", prof_name, prime_errs)

            if self._prime_settle_s > 0 and self._cancel_event.wait(self._prime_settle_s):
                result = "cancelled"
                return

            palette_hex = [encode_hsv(h, s, v) for h, s, v in COMET_PALETTES[prof_name]]
            frames = build_comet_frames(
                self._bar.slot_numbers,
                bounce=bounce,
                reverse=reverse,
                palette_hex=palette_hex,
                bg_hex=bg_hex,
            )
            online_set = set(snapshots.keys())
            last_sent = {slot: bg_hex for slot in online_set}
            step_s = step_ms / 1000.0
            next_tick = time.monotonic()

            for idx, frame in enumerate(frames):
                if self._cancel_event.is_set():
                    result = "cancelled"
                    return
                updates = {
                    slot: hex_val
                    for slot, hex_val in frame.items()
                    if slot in online_set and last_sent.get(slot) != hex_val
                }
                if updates:
                    t0 = time.monotonic()
                    self._bar.send_hsv_frame(updates, nowait=True)
                    elapsed_ms = (time.monotonic() - t0) * 1000.0
                    if elapsed_ms > step_ms:
                        overruns += 1
                    last_sent.update(updates)

                if idx + 1 < len(frames):
                    next_tick += step_s
                    remaining = next_tick - time.monotonic()
                    if remaining > 0:
                        if self._cancel_event.wait(remaining):
                            result = "cancelled"
                            return
                    else:
                        next_tick = time.monotonic()
        except Exception as exc:
            logger.exception("Lightning sweep '%s' failed", prof_name)
            result = f"error: {type(exc).__name__}"
        finally:
            if primed and snapshots:
                try:
                    restore_errs = self._bar.restore_snapshot(snapshots, drain_first=True)
                    if restore_errs:
                        logger.warning("Lightning restore warnings (%s): %s", prof_name, restore_errs)
                        if result == "ok":
                            result = f"ok_restore_warn ({len(restore_errs)})"
                except Exception:
                    logger.exception("Failed restoring bar lights after lightning sweep '%s'", prof_name)
                    if result == "ok":
                        result = "restore_failed"

            duration_ms = round((time.monotonic() - started_mono) * 1000.0, 1)
            self._bar.release_effect()
            with self._lock:
                self._running = False
                self._active_profile = None
                self._active_thread = None
                self._last_completed_at = utc_now_iso()
                self._last_result = result
                self._last_duration_ms = duration_ms
                self._last_overruns = overruns
            self._publish()

    def cancel(self, *, wait: bool = False, timeout: float = 5.0) -> bool:
        """Abort an in-flight sweep so bulbs restore immediately; returns True if active."""
        with self._lock:
            was_running = self._running
            thread = self._active_thread
            if was_running:
                self._cancel_event.set()
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        return was_running

    def wait(self, timeout: float = 10.0) -> bool:
        """Wait for the active sweep thread (if any) to finish and restore bulbs."""
        with self._lock:
            thread = self._active_thread
        if thread is None or thread is threading.current_thread():
            return True
        thread.join(timeout=timeout)
        return not thread.is_alive()

    def stop(self, timeout: float = 5.0) -> None:
        """Cancel any active sweep and block until bar lights finish restoring."""
        self.cancel(wait=True, timeout=timeout)
