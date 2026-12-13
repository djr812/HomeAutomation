"""Static multi-zone bar presets, continuous loops, and one-shot celebration bursts.

Keeps LightningChaser in effects.py untouched while reusing its comet-frame generator
and BarLightsDriver's exclusive acquire_effect() lock.
"""

from __future__ import annotations

import copy
import logging
import random
import threading
import time
from typing import Any, Callable, Iterable

from drivers.bar_lights import BarLightsDriver
from drivers.base import clamp_int, encode_hsv, utc_now_iso
from effects import build_comet_frames

logger = logging.getLogger("ha.scene_effects")

HSV = tuple[int, int, int]
StateCallback = Callable[[dict[str, Any]], None]

VALID_SPEEDS: tuple[str, ...] = ("slow", "med", "fast")
DEFAULT_SPEED = "med"
SPEED_LABELS: dict[str, str] = {
    "slow": "Slow",
    "med": "Med",
    "fast": "Fast",
}

LOOP_SLUGS: tuple[str, ...] = ("fireplace", "party")
PARTY_CHASE_PASSES = 2
DEFAULT_PRIME_SETTLE_S = 0.20
DEFAULT_DRAIN_INTERVAL_S = 25.0
DEFAULT_KEEPALIVE_TOUCH_S = 25.0
DRAIN_MAX_READS = 40

PARTY_SPEEDS: dict[str, dict[str, Any]] = {
    "slow": {"random_hold_s": 1.35, "random_steps": 12, "chase_step_ms": 230},
    "med": {"random_hold_s": 0.90, "random_steps": 13, "chase_step_ms": 160},
    "fast": {"random_hold_s": 0.55, "random_steps": 15, "chase_step_ms": 130},
}

FIREPLACE_SPEEDS: dict[str, tuple[float, float]] = {
    "slow": (2.8, 4.2),
    "med": (1.8, 3.0),
    "fast": (1.0, 1.8),
}

FIREPLACE_INITIAL: tuple[HSV, ...] = (
    (12, 990, 280),  # Bar 1: low ember
    (20, 970, 440),  # Bar 2: deep orange
    (28, 930, 560),  # Bar 3: warm amber
    (34, 880, 660),  # Bar 4: soft gold corner heart
    (12, 990, 280),  # Bar 5: low ember
    (20, 970, 440),  # Bar 6: deep orange
    (28, 930, 560),  # Bar 7: warm amber
)

FIREPLACE_POOL: tuple[tuple[HSV, int], ...] = (
    ((10, 1000, 220), 20),  # Deep coal
    ((18, 980, 380), 30),   # Ember orange
    ((26, 940, 540), 30),   # Warm flame
    ((35, 860, 700), 20),   # Soft gold flare
)

SERVERY_DEFAULT_VARIANT = "amber"
SERVERY_VARIANTS: dict[str, dict[str, Any]] = {
    "amber": {
        "label": "Warm amber",
        "white_brightness": 880,
        "white_temp": 300,
        "return_hsv": ((28, 860, 340), (25, 920, 260), (22, 950, 210)),
    },
    "blue": {
        "label": "Deep blue",
        "white_brightness": 880,
        "white_temp": 300,
        "return_hsv": ((224, 960, 380), (228, 980, 320), (232, 1000, 260)),
    },
}

LATE_NIGHT_DEFAULT_VARIANT = "amber"
LATE_NIGHT_VARIANTS: dict[str, dict[str, Any]] = {
    "amber": {"label": "Warm amber", "mode": "flat", "hsv": (20, 960, 140)},
    "taper": {
        "label": "Corner taper",
        "mode": "taper",
        "center": (22, 950, 160),
        "mid": (20, 960, 130),
        "outer": (18, 980, 110),
    },
    "indigo": {"label": "Deep indigo", "mode": "flat", "hsv": (238, 1000, 120)},
}

MATCH_NIGHT_DEFAULT_PALETTE = "maroon_blue_gold"
MATCH_NIGHT_PALETTES: dict[str, dict[str, Any]] = {
    "maroon_blue_gold": {
        "label": "Maroon \u00b7 Blue \u00b7 Gold",
        "swatches": (
            (346, 980, 400),
            (226, 1000, 720),
            (40, 950, 880),
            (346, 980, 400),
            (40, 950, 880),
            (226, 1000, 720),
            (346, 980, 400),
        ),
        "supports_seasonal_plugs": False,
    },
    "maroon_gold": {
        "label": "Maroon & Gold",
        "swatches": (
            (346, 980, 420),
            (346, 980, 420),
            (346, 980, 420),
            (40, 950, 900),
            (346, 980, 420),
            (346, 980, 420),
            (346, 980, 420),
        ),
        "supports_seasonal_plugs": False,
    },
    "green_gold": {
        "label": "Green & Gold",
        "swatches": (
            (132, 980, 720),
            (40, 960, 900),
            (132, 980, 720),
            (40, 960, 900),
            (132, 980, 720),
            (40, 960, 900),
            (132, 980, 720),
        ),
        "supports_seasonal_plugs": False,
    },
    "festive": {
        "label": "Festive (Xmas)",
        "swatches": (
            (0, 1000, 760),
            (128, 1000, 620),
            (0, 1000, 760),
            (36, 720, 880),
            (128, 1000, 620),
            (0, 1000, 760),
            (128, 1000, 620),
        ),
        "supports_seasonal_plugs": True,
    },
}

CELEBRATE_DEFAULT_VARIANT = "180"
CELEBRATE_VARIANTS: dict[str, dict[str, str]] = {
    "180": {"label": "180 Burst"},
    "goal": {"label": "Goal / Try"},
}

GOAL_COMET_STEP_S = 0.13
GOAL_COMET_PALETTES: dict[str, dict[str, Any]] = {
    "maroon_blue_gold": {
        "comet": ((40, 450, 1000), (40, 960, 900), (226, 1000, 700)),
        "bg": (346, 980, 180),
    },
    "maroon_gold": {
        "comet": ((42, 300, 1000), (40, 960, 920), (346, 980, 520)),
        "bg": (346, 980, 160),
    },
    "green_gold": {
        "comet": ((44, 300, 1000), (40, 960, 920), (132, 980, 720)),
        "bg": (132, 980, 140),
    },
    "festive": {
        "comet": ((38, 300, 1000), (0, 1000, 850), (128, 1000, 680)),
        "bg": (36, 900, 140),
    },
}


def _ordered_slots(slots: Iterable[int]) -> list[int]:
    return sorted(int(s) for s in slots)


def _hue_distance(a: int, b: int) -> int:
    diff = abs(int(a) - int(b)) % 360
    return min(diff, 360 - diff)


def _colour_dp_payload(dp_map: dict[str, str], hsv_hex: str) -> dict[str, Any]:
    return {
        dp_map["switch"]: True,
        dp_map["mode"]: "colour",
        dp_map["colour_hsv"]: hsv_hex,
    }


def validate_choice(raw: Any, allowed: Iterable[str], *, field: str, default: str) -> str:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if not isinstance(raw, str):
        raise ValueError(f"'{field}' must be a string.")
    clean = raw.strip().lower()
    allowed_tuple = tuple(allowed)
    if clean not in allowed_tuple:
        raise ValueError(f"Unknown {field} {raw!r}; allowed: {list(allowed_tuple)}.")
    return clean


def build_scene_options_metadata() -> dict[str, Any]:
    """Return UI-ready option descriptors so frontend controls stay synced with backend rules."""
    return {
        "speeds": [{"value": key, "label": SPEED_LABELS[key]} for key in VALID_SPEEDS],
        "servery_variants": [
            {"value": key, "label": spec["label"]}
            for key, spec in SERVERY_VARIANTS.items()
        ],
        "late_night_variants": [
            {"value": key, "label": spec["label"]}
            for key, spec in LATE_NIGHT_VARIANTS.items()
        ],
        "match_night_palettes": [
            {
                "value": key,
                "label": spec["label"],
                "supports_seasonal_plugs": bool(spec.get("supports_seasonal_plugs", False)),
            }
            for key, spec in MATCH_NIGHT_PALETTES.items()
        ],
        "celebrate_variants": [
            {"value": key, "label": spec["label"]}
            for key, spec in CELEBRATE_VARIANTS.items()
        ],
    }


def build_servery_payloads(
    slots: Iterable[int],
    dp_map: dict[str, str],
    variant: str = SERVERY_DEFAULT_VARIANT,
) -> dict[int, dict[str, Any]]:
    """Build mixed white (Bar 1-4) and tapered HSV accent (Bar 5-7) DP payloads."""
    key = validate_choice(variant, SERVERY_VARIANTS, field="variant", default=SERVERY_DEFAULT_VARIANT)
    spec = SERVERY_VARIANTS[key]
    ordered = _ordered_slots(slots)
    split = min(4, max(1, (len(ordered) + 1) // 2))
    white_payload: dict[str, Any] = {
        dp_map["switch"]: True,
        dp_map["mode"]: "white",
        dp_map["brightness"]: clamp_int(spec["white_brightness"], 10, 1000),
        dp_map["colour_temp"]: clamp_int(spec["white_temp"], 0, 1000),
    }
    accent_list: tuple[HSV, ...] = spec["return_hsv"]
    out: dict[int, dict[str, Any]] = {}
    for idx, slot in enumerate(ordered):
        if idx < split:
            out[slot] = dict(white_payload)
        else:
            hsv = accent_list[min(idx - split, len(accent_list) - 1)]
            out[slot] = _colour_dp_payload(dp_map, encode_hsv(*hsv))
    return out


def build_late_night_payloads(
    slots: Iterable[int],
    dp_map: dict[str, str],
    variant: str = LATE_NIGHT_DEFAULT_VARIANT,
) -> dict[int, dict[str, Any]]:
    """Build dim, low-glare static HSV DP payloads across all bar downlights."""
    key = validate_choice(variant, LATE_NIGHT_VARIANTS, field="variant", default=LATE_NIGHT_DEFAULT_VARIANT)
    spec = LATE_NIGHT_VARIANTS[key]
    ordered = _ordered_slots(slots)
    mid = len(ordered) // 2
    out: dict[int, dict[str, Any]] = {}
    for idx, slot in enumerate(ordered):
        if spec["mode"] == "flat":
            hsv = spec["hsv"]
        else:
            dist = abs(idx - mid)
            if dist == 0:
                hsv = spec["center"]
            elif dist <= 2:
                hsv = spec["mid"]
            else:
                hsv = spec["outer"]
        out[slot] = _colour_dp_payload(dp_map, encode_hsv(*hsv))
    return out


def build_match_night_payloads(
    slots: Iterable[int],
    dp_map: dict[str, str],
    palette: str = MATCH_NIGHT_DEFAULT_PALETTE,
) -> dict[int, dict[str, Any]]:
    """Build static team or seasonal Festive HSV DP payloads across Bar 1-7."""
    key = validate_choice(palette, MATCH_NIGHT_PALETTES, field="palette", default=MATCH_NIGHT_DEFAULT_PALETTE)
    swatches: tuple[HSV, ...] = MATCH_NIGHT_PALETTES[key]["swatches"]
    ordered = _ordered_slots(slots)
    return {
        slot: _colour_dp_payload(dp_map, encode_hsv(*swatches[idx % len(swatches)]))
        for idx, slot in enumerate(ordered)
    }


def build_fireplace_initial_frame(slots: Iterable[int]) -> dict[int, str]:
    ordered = _ordered_slots(slots)
    return {
        slot: encode_hsv(*FIREPLACE_INITIAL[idx % len(FIREPLACE_INITIAL)])
        for idx, slot in enumerate(ordered)
    }


def pick_party_random_frame(
    slots: Iterable[int],
    prev_hues: dict[int, int],
    rng: random.Random,
) -> tuple[dict[int, str], dict[int, int]]:
    """Pick vivid, evenly spaced hues around the wheel while avoiding repeat hues per bulb."""
    ordered = _ordered_slots(slots)
    count = len(ordered)
    if count == 0:
        return {}, {}
    base = rng.randrange(360)
    step = 360.0 / count
    hues = [round(base + idx * step + rng.randint(-12, 12)) % 360 for idx in range(count)]

    best_perm = list(hues)
    best_score = -1
    for _ in range(8):
        cand = list(hues)
        rng.shuffle(cand)
        score = sum(
            1
            for slot, hue in zip(ordered, cand)
            if slot not in prev_hues or _hue_distance(prev_hues[slot], hue) >= 40
        )
        if score > best_score:
            best_score = score
            best_perm = cand
            if score == count:
                break

    frame: dict[int, str] = {}
    new_hues: dict[int, int] = {}
    for slot, hue in zip(ordered, best_perm):
        sat = rng.randint(920, 1000)
        val = rng.randint(880, 1000)
        frame[slot] = encode_hsv(hue, sat, val)
        new_hues[slot] = hue
    return frame, new_hues


def pick_party_chase_palette(prev_hue: int | None, rng: random.Random) -> tuple[int, str, list[str]]:
    """Pick a vivid comet palette with a dim complementary backdrop separated from prev_hue."""
    hue = rng.randrange(360)
    if prev_hue is not None:
        for _ in range(12):
            cand = rng.randrange(360)
            if _hue_distance(prev_hue, cand) >= 70:
                hue = cand
                break
    lead = encode_hsv(hue, 220, 1000)
    mid = encode_hsv(hue, 980, 960)
    tail = encode_hsv((hue + 28) % 360, 1000, 560)
    bg_hex = encode_hsv((hue + 180) % 360, 1000, 140)
    return hue, bg_hex, [lead, mid, tail]


def build_180_frames(slots: Iterable[int]) -> tuple[str, list[tuple[dict[int, str], float]]]:
    """Two outward gold-and-champagne pulses from the corner (Bar 4) plus a twinkle finale."""
    ordered = _ordered_slots(slots)
    bg_hex = encode_hsv(32, 950, 120)
    if not ordered:
        return bg_hex, []
    lead_hex = encode_hsv(42, 320, 1000)
    trail_hex = encode_hsv(40, 950, 920)
    shimmer_a = encode_hsv(42, 250, 1000)
    shimmer_b = encode_hsv(40, 950, 1000)

    mid = len(ordered) // 2
    max_ring = max(abs(idx - mid) for idx in range(len(ordered)))
    timed: list[tuple[dict[int, str], float]] = []

    for _ in range(2):
        for ring in range(max_ring + 2):
            frame: dict[int, str] = {}
            for idx, slot in enumerate(ordered):
                dist = abs(idx - mid)
                if dist == ring:
                    frame[slot] = lead_hex
                elif dist == ring - 1:
                    frame[slot] = trail_hex
                else:
                    frame[slot] = bg_hex
            timed.append((frame, 0.15))
        timed.append(({slot: bg_hex for slot in ordered}, 0.12))

    for flip in range(3):
        frame = {
            slot: (shimmer_a if (idx + flip) % 2 == 0 else shimmer_b)
            for idx, slot in enumerate(ordered)
        }
        timed.append((frame, 0.18))

    return bg_hex, timed


def build_goal_frames(
    slots: Iterable[int],
    palette: str = MATCH_NIGHT_DEFAULT_PALETTE,
) -> tuple[str, list[tuple[dict[int, str], float]]]:
    """Three brisk alternating comet sweeps matching the active team or Festive palette."""
    key = validate_choice(palette, GOAL_COMET_PALETTES, field="palette", default=MATCH_NIGHT_DEFAULT_PALETTE)
    spec = GOAL_COMET_PALETTES[key]
    ordered = _ordered_slots(slots)
    bg_hex = encode_hsv(*spec["bg"])
    if not ordered:
        return bg_hex, []
    palette_hex = [encode_hsv(*hsv) for hsv in spec["comet"]]
    timed: list[tuple[dict[int, str], float]] = []
    for reverse in (False, True, False):
        pass_frames = build_comet_frames(
            ordered,
            bounce=False,
            reverse=reverse,
            palette_hex=palette_hex,
            bg_hex=bg_hex,
        )
        for frame in pass_frames:
            if timed and timed[-1][0] == frame:
                continue
            timed.append((frame, GOAL_COMET_STEP_S))
    return bg_hex, timed


class BarEffectRunner:
    """Thread-safe runner for continuous bar downlight loops and one-shot bursts."""

    def __init__(
        self,
        bar_lights: BarLightsDriver,
        *,
        on_change: StateCallback | None = None,
        prime_settle_s: float = DEFAULT_PRIME_SETTLE_S,
        drain_interval_s: float = DEFAULT_DRAIN_INTERVAL_S,
        keepalive_touch_s: float = DEFAULT_KEEPALIVE_TOUCH_S,
        rng: random.Random | None = None,
    ) -> None:
        self._bar = bar_lights
        self._on_change = on_change
        self._prime_settle_s = max(0.0, float(prime_settle_s))
        self._drain_interval_s = max(0.05, float(drain_interval_s))
        self._keepalive_touch_s = max(1.0, float(keepalive_touch_s))
        self._rng = rng

        self._op_lock = threading.Lock()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

        self._thread: threading.Thread | None = None
        self._run_id: object | None = None
        self._mode: str | None = None  # "loop", "burst", or None
        self._active_effect: str | None = None
        self._speed: str = DEFAULT_SPEED
        self._effect_speeds: dict[str, str] = {slug: DEFAULT_SPEED for slug in LOOP_SLUGS}

        self._pending_burst: tuple[str, str] | None = None
        self._burst_active = False
        self._burst_variant: str | None = None
        self._burst_palette: str | None = None

        self._snapshots: dict[int, dict[str, Any]] = {}
        self._restore_on_exit = True
        self._drain_on_exit = True
        self._stop_reason = "stopped"

        self._last_started_at: str | None = None
        self._last_completed_at: str | None = None
        self._last_source: str | None = None
        self._last_result: str | None = None
        self._last_restored = False
        self._last_restore_errors: dict[str, str] = {}

    def _notify(self) -> None:
        if self._on_change is None:
            return
        try:
            self._on_change(self.get_state())
        except Exception:
            logger.exception("BarEffectRunner state callback failed")

    def _get_speed(self) -> str:
        with self._lock:
            return self._speed

    def _wait_interruptible(self, seconds: float) -> str:
        if self._stop_event.is_set():
            return "stop"
        triggered = self._wake_event.wait(timeout=max(0.0, float(seconds)))
        if self._stop_event.is_set():
            return "stop"
        if triggered:
            self._wake_event.clear()
            return "stop" if self._stop_event.is_set() else "wake"
        return "timeout"

    def _maybe_drain(self, last_drain_mono: float) -> float:
        now_m = time.monotonic()
        if (now_m - last_drain_mono) >= self._drain_interval_s and not self._stop_event.is_set():
            try:
                self._bar.drain_all(max_reads=DRAIN_MAX_READS)
            except Exception as exc:
                logger.warning("Periodic bulb socket drain warning: %s", exc)
            return time.monotonic()
        return last_drain_mono

    def _pop_pending_burst(self) -> tuple[str, str] | None:
        with self._lock:
            pending = self._pending_burst
            self._pending_burst = None
            return pending

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            speed = self._speed
            return {
                "running": self._mode is not None,
                "mode": self._mode,
                "active_effect": self._active_effect,
                "speed": speed,
                "speed_label": SPEED_LABELS.get(speed, speed),
                "effect_speeds": dict(self._effect_speeds),
                "burst_active": self._burst_active,
                "burst_variant": self._burst_variant if self._burst_active else None,
                "burst_palette": self._burst_palette if self._burst_active else None,
                "last_started_at": self._last_started_at,
                "last_completed_at": self._last_completed_at,
                "last_source": self._last_source,
                "last_result": self._last_result,
            }

    def set_speed(self, speed: str, *, effect: str | None = None) -> dict[str, Any]:
        clean_speed = validate_choice(speed, VALID_SPEEDS, field="speed", default=DEFAULT_SPEED)
        clean_effect = (
            validate_choice(effect, LOOP_SLUGS, field="effect", default="")
            if effect is not None
            else None
        )
        changed = False
        with self._lock:
            if clean_effect:
                if self._effect_speeds.get(clean_effect) != clean_speed:
                    self._effect_speeds[clean_effect] = clean_speed
                    changed = True
                if self._mode == "loop" and self._active_effect == clean_effect and self._speed != clean_speed:
                    self._speed = clean_speed
                    self._wake_event.set()
                    changed = True
            elif self._mode == "loop" and self._active_effect in self._effect_speeds:
                if self._speed != clean_speed or self._effect_speeds[self._active_effect] != clean_speed:
                    self._speed = clean_speed
                    self._effect_speeds[self._active_effect] = clean_speed
                    self._wake_event.set()
                    changed = True
            else:
                if self._speed != clean_speed:
                    self._speed = clean_speed
                    changed = True
        if changed:
            self._notify()
        return {"ok": True, "speed": clean_speed, "changed": changed}

    def _stop_locked_op(
        self,
        *,
        restore: bool,
        drain: bool,
        timeout: float,
        reason: str,
    ) -> dict[str, Any]:
        with self._lock:
            thread = self._thread
            prev_effect = self._active_effect
            if thread is None:
                return {
                    "stopped": False,
                    "effect": None,
                    "restored": False,
                    "restore_errors": {},
                    "timed_out": False,
                }
            self._restore_on_exit = bool(restore)
            self._drain_on_exit = bool(drain)
            self._stop_reason = reason
            self._pending_burst = None
            self._stop_event.set()
            self._wake_event.set()

        thread.join(timeout=max(0.1, float(timeout)))
        if thread.is_alive():
            logger.warning("Timed out waiting %.1fs for bar effect '%s' to stop.", timeout, prev_effect)
            return {
                "stopped": False,
                "effect": prev_effect,
                "restored": False,
                "restore_errors": {},
                "timed_out": True,
            }

        with self._lock:
            return {
                "stopped": True,
                "effect": prev_effect,
                "restored": self._last_restored,
                "restore_errors": dict(self._last_restore_errors),
                "timed_out": False,
            }

    def stop(
        self,
        *,
        restore: bool = True,
        drain: bool = True,
        timeout: float = 5.0,
        reason: str = "stopped",
    ) -> dict[str, Any]:
        """Stop any active loop or burst, optionally draining ACKs and restoring bulb snapshots."""
        with self._op_lock:
            return self._stop_locked_op(restore=restore, drain=drain, timeout=timeout, reason=reason)

    def start_loop(
        self,
        effect: str,
        *,
        speed: str | None = None,
        source: str = "manual",
        preserve_snapshot: bool = True,
    ) -> dict[str, Any]:
        """Start a continuous bar lighting loop ('party' or 'fireplace')."""
        clean_effect = validate_choice(effect, LOOP_SLUGS, field="effect", default="party")
        with self._lock:
            fallback_speed = self._effect_speeds.get(clean_effect, DEFAULT_SPEED)
        clean_speed = (
            validate_choice(speed, VALID_SPEEDS, field="speed", default=fallback_speed)
            if speed is not None
            else fallback_speed
        )

        with self._op_lock:
            with self._lock:
                same_running = (
                    self._mode == "loop"
                    and self._active_effect == clean_effect
                    and self._thread is not None
                    and self._thread.is_alive()
                )
                if same_running:
                    updated = self._speed != clean_speed
                    self._speed = clean_speed
                    self._effect_speeds[clean_effect] = clean_speed
                    self._last_source = source
                    if updated:
                        self._wake_event.set()
                    result = {
                        "accepted": True,
                        "effect": clean_effect,
                        "speed": clean_speed,
                        "updated": updated,
                        "already_active": not updated,
                    }
                else:
                    result = None
                    other_running = self._thread is not None and self._thread.is_alive()
                    carried_snaps = (
                        copy.deepcopy(self._snapshots)
                        if (preserve_snapshot and other_running and self._snapshots)
                        else None
                    )

            if result is not None:
                if result["updated"]:
                    self._notify()
                return result

            if other_running:
                stop_res = self._stop_locked_op(restore=False, drain=True, timeout=5.0, reason="replaced")
                if stop_res["timed_out"]:
                    return {"accepted": False, "reason": "stop_timed_out"}

            if not self._bar.enabled:
                return {"accepted": False, "reason": "bar_lights_disabled"}

            if not self._bar.acquire_effect():
                return {"accepted": False, "reason": "effect_busy"}

            fresh_snaps = self._bar.snapshot_dps(refresh=False)
            if carried_snaps:
                snapshots = carried_snaps
                for slot, dps in fresh_snaps.items():
                    if slot not in snapshots:
                        snapshots[slot] = copy.deepcopy(dps)
                online_set = set(fresh_snaps.keys()) or set(snapshots.keys())
            else:
                snapshots = fresh_snaps
                online_set = set(fresh_snaps.keys())

            if not snapshots or not online_set:
                self._bar.release_effect()
                return {"accepted": False, "reason": "no_online_bulbs"}

            ordered_slots = _ordered_slots(self._bar.slot_numbers or snapshots.keys())
            run_id = object()
            worker = threading.Thread(
                target=self._loop_worker,
                args=(run_id, clean_effect, ordered_slots, online_set, copy.deepcopy(snapshots)),
                name=f"bar-effect-{clean_effect}",
                daemon=True,
            )
            with self._lock:
                self._stop_event.clear()
                self._wake_event.clear()
                self._run_id = run_id
                self._thread = worker
                self._mode = "loop"
                self._active_effect = clean_effect
                self._speed = clean_speed
                self._effect_speeds[clean_effect] = clean_speed
                self._pending_burst = None
                self._burst_active = False
                self._burst_variant = None
                self._burst_palette = None
                self._snapshots = copy.deepcopy(snapshots)
                self._restore_on_exit = True
                self._drain_on_exit = True
                self._stop_reason = "stopped"
                self._last_started_at = utc_now_iso()
                self._last_source = source
                self._last_restored = False
                self._last_restore_errors = {}

            try:
                worker.start()
            except Exception:
                with self._lock:
                    if self._run_id is run_id:
                        self._thread = None
                        self._run_id = None
                        self._mode = None
                        self._active_effect = None
                        self._snapshots = {}
                self._bar.release_effect()
                raise

        self._notify()
        return {
            "accepted": True,
            "effect": clean_effect,
            "speed": clean_speed,
            "updated": False,
            "already_active": False,
        }

    def trigger_burst(
        self,
        *,
        variant: str = CELEBRATE_DEFAULT_VARIANT,
        palette: str = MATCH_NIGHT_DEFAULT_PALETTE,
        source: str = "manual",
    ) -> dict[str, Any]:
        """Play a one-shot celebration burst, resuming any active continuous loop afterward."""
        clean_variant = validate_choice(
            variant, CELEBRATE_VARIANTS, field="variant", default=CELEBRATE_DEFAULT_VARIANT
        )
        clean_palette = validate_choice(
            palette, GOAL_COMET_PALETTES, field="palette", default=MATCH_NIGHT_DEFAULT_PALETTE
        )

        with self._op_lock:
            with self._lock:
                alive = self._thread is not None and self._thread.is_alive()
                if alive and self._mode == "loop":
                    if self._burst_active or self._pending_burst is not None:
                        return {"accepted": False, "reason": "burst_already_running"}
                    self._pending_burst = (clean_variant, clean_palette)
                    self._last_source = source
                    self._wake_event.set()
                    queued = True
                elif alive and self._mode == "burst":
                    return {"accepted": False, "reason": "already_running"}
                else:
                    queued = False

            if queued:
                self._notify()
                return {
                    "accepted": True,
                    "effect": "celebrate",
                    "variant": clean_variant,
                    "palette": clean_palette,
                    "queued_in_loop": True,
                }

            if not self._bar.enabled:
                return {"accepted": False, "reason": "bar_lights_disabled"}

            if not self._bar.acquire_effect():
                return {"accepted": False, "reason": "effect_busy"}

            snapshots = self._bar.snapshot_dps(refresh=False)
            if not snapshots:
                self._bar.release_effect()
                return {"accepted": False, "reason": "no_online_bulbs"}

            ordered_slots = _ordered_slots(self._bar.slot_numbers or snapshots.keys())
            run_id = object()
            worker = threading.Thread(
                target=self._burst_worker,
                args=(run_id, clean_variant, clean_palette, ordered_slots, set(snapshots.keys()), copy.deepcopy(snapshots)),
                name=f"bar-burst-{clean_variant}",
                daemon=True,
            )
            with self._lock:
                self._stop_event.clear()
                self._wake_event.clear()
                self._run_id = run_id
                self._thread = worker
                self._mode = "burst"
                self._active_effect = "celebrate"
                self._pending_burst = None
                self._burst_active = True
                self._burst_variant = clean_variant
                self._burst_palette = clean_palette
                self._snapshots = copy.deepcopy(snapshots)
                self._restore_on_exit = True
                self._drain_on_exit = True
                self._stop_reason = "cancelled"
                self._last_started_at = utc_now_iso()
                self._last_source = source
                self._last_restored = False
                self._last_restore_errors = {}

            try:
                worker.start()
            except Exception:
                with self._lock:
                    if self._run_id is run_id:
                        self._thread = None
                        self._run_id = None
                        self._mode = None
                        self._active_effect = None
                        self._burst_active = False
                        self._burst_variant = None
                        self._burst_palette = None
                        self._snapshots = {}
                self._bar.release_effect()
                raise

        self._notify()
        return {
            "accepted": True,
            "effect": "celebrate",
            "variant": clean_variant,
            "palette": clean_palette,
            "queued_in_loop": False,
        }

    def _play_burst_frames(
        self,
        ordered_slots: list[int],
        online_set: set[int],
        variant: str,
        palette: str,
        *,
        already_primed_bg: bool,
    ) -> None:
        if variant == "180":
            bg_hex, timed_frames = build_180_frames(ordered_slots)
        else:
            bg_hex, timed_frames = build_goal_frames(ordered_slots, palette)

        last_sent = {slot: bg_hex for slot in online_set}
        if not already_primed_bg:
            self._bar.send_hsv_frame(dict(last_sent), nowait=True)
            if self._stop_event.wait(0.08):
                return

        next_tick = time.monotonic()
        for frame, hold_s in timed_frames:
            if self._stop_event.is_set():
                return
            updates = {
                slot: hex_val
                for slot, hex_val in frame.items()
                if slot in online_set and last_sent.get(slot) != hex_val
            }
            if updates:
                self._bar.send_hsv_frame(updates, nowait=True)
                last_sent.update(updates)
            next_tick += hold_s
            remaining = next_tick - time.monotonic()
            if remaining > 0:
                if self._stop_event.wait(remaining):
                    return
            else:
                next_tick = time.monotonic()

    def _maybe_run_pending_burst(
        self,
        ordered_slots: list[int],
        online_set: set[int],
        last_sent: dict[int, str],
    ) -> bool:
        pending = self._pop_pending_burst()
        if pending is None:
            return False
        variant, palette = pending
        with self._lock:
            self._burst_active = True
            self._burst_variant = variant
            self._burst_palette = palette
        self._notify()
        try:
            self._play_burst_frames(ordered_slots, online_set, variant, palette, already_primed_bg=False)
        finally:
            last_sent.clear()
            with self._lock:
                self._burst_active = False
                self._burst_variant = None
                self._burst_palette = None
            if not self._stop_event.is_set():
                self._notify()
        return True

    def _run_party(
        self,
        ordered_slots: list[int],
        online_set: set[int],
        initial_hues: dict[int, int],
        last_sent: dict[int, str],
        rng: random.Random,
        last_drain: float,
    ) -> None:
        prev_hues = dict(initial_hues)
        last_chase_hue: int | None = None
        first_cycle = True

        while not self._stop_event.is_set():
            step_idx = 0
            while not self._stop_event.is_set():
                cfg = PARTY_SPEEDS[self._get_speed()]
                if step_idx >= cfg["random_steps"]:
                    break
                if first_cycle and step_idx == 0:
                    first_cycle = False
                else:
                    frame, prev_hues = pick_party_random_frame(ordered_slots, prev_hues, rng)
                    updates = {
                        slot: hex_val
                        for slot, hex_val in frame.items()
                        if slot in online_set and last_sent.get(slot) != hex_val
                    }
                    if updates:
                        self._bar.send_hsv_frame(updates, nowait=True)
                        last_sent.update(updates)
                step_idx += 1
                last_drain = self._maybe_drain(last_drain)
                if self._wait_interruptible(cfg["random_hold_s"]) == "stop":
                    return
                if self._maybe_run_pending_burst(ordered_slots, online_set, last_sent):
                    if self._stop_event.is_set():
                        return

            for _ in range(PARTY_CHASE_PASSES):
                if self._stop_event.is_set():
                    return
                last_chase_hue, bg_hex, palette_hex = pick_party_chase_palette(last_chase_hue, rng)
                frames = build_comet_frames(
                    ordered_slots,
                    bounce=True,
                    reverse=False,
                    palette_hex=palette_hex,
                    bg_hex=bg_hex,
                )
                next_tick = time.monotonic()
                for idx, frame in enumerate(frames):
                    if self._stop_event.is_set():
                        return
                    if self._maybe_run_pending_burst(ordered_slots, online_set, last_sent):
                        break
                    updates = {
                        slot: hex_val
                        for slot, hex_val in frame.items()
                        if slot in online_set and last_sent.get(slot) != hex_val
                    }
                    if updates:
                        self._bar.send_hsv_frame(updates, nowait=True)
                        last_sent.update(updates)
                    if idx + 1 < len(frames):
                        step_s = PARTY_SPEEDS[self._get_speed()]["chase_step_ms"] / 1000.0
                        next_tick += step_s
                        remaining = next_tick - time.monotonic()
                        if remaining > 0:
                            res = self._wait_interruptible(remaining)
                            if res == "stop":
                                return
                            if res == "wake":
                                next_tick = time.monotonic()
                        else:
                            next_tick = time.monotonic()
                last_drain = self._maybe_drain(last_drain)

    def _run_fireplace(
        self,
        ordered_slots: list[int],
        online_set: set[int],
        current_map: dict[int, str],
        last_sent: dict[int, str],
        rng: random.Random,
        last_drain: float,
    ) -> None:
        online_list = [slot for slot in ordered_slots if slot in online_set]
        swatches = [encode_hsv(*hsv) for hsv, _ in FIREPLACE_POOL]
        weights = [weight for _, weight in FIREPLACE_POOL]
        now_m = time.monotonic()
        last_written = {slot: now_m for slot in online_list}

        while not self._stop_event.is_set():
            min_s, max_s = FIREPLACE_SPEEDS[self._get_speed()]
            if self._wait_interruptible(rng.uniform(min_s, max_s)) == "stop":
                return
            if self._maybe_run_pending_burst(ordered_slots, online_set, last_sent):
                if self._stop_event.is_set():
                    return
                repaint = {slot: current_map[slot] for slot in online_list if slot in current_map}
                if repaint:
                    self._bar.send_hsv_frame(repaint, nowait=True)
                    last_sent.update(repaint)
                    refreshed_m = time.monotonic()
                    for slot in repaint:
                        last_written[slot] = refreshed_m
                continue

            now_m = time.monotonic()
            stale = [slot for slot in online_list if (now_m - last_written.get(slot, 0.0)) >= self._keepalive_touch_s]
            target_count = min(len(online_list), rng.choice((2, 2, 3)))
            chosen = list(stale)
            if len(chosen) < target_count:
                pool = [slot for slot in online_list if slot not in chosen]
                chosen.extend(rng.sample(pool, target_count - len(chosen)))

            updates: dict[int, str] = {}
            for slot in chosen:
                prev_hex = current_map.get(slot)
                picked = rng.choices(swatches, weights=weights, k=1)[0]
                for _ in range(4):
                    if picked != prev_hex:
                        break
                    picked = rng.choices(swatches, weights=weights, k=1)[0]
                updates[slot] = picked
                current_map[slot] = picked
                last_written[slot] = now_m

            if updates:
                self._bar.send_hsv_frame(updates, nowait=True)
                last_sent.update(updates)
            last_drain = self._maybe_drain(last_drain)

    def _finalize_worker(
        self,
        run_id: object,
        label: str,
        primed: bool,
        snapshots: dict[int, dict[str, Any]],
        result: str,
    ) -> None:
        with self._lock:
            should_restore = self._restore_on_exit
            should_drain = self._drain_on_exit
            stop_reason = self._stop_reason
            stopped = self._stop_event.is_set()

        if stopped and result == "ok":
            result = stop_reason

        restored = False
        restore_errors: dict[str, str] = {}
        if primed and snapshots:
            try:
                if should_restore:
                    raw_errs = self._bar.restore_snapshot(snapshots, drain_first=should_drain)
                    restored = not raw_errs
                    if raw_errs:
                        restore_errors = {str(k): str(v) for k, v in raw_errs.items()}
                        logger.warning("Bar effect '%s' restore warnings: %s", label, restore_errors)
                        result = f"{result}_restore_warn"
                elif should_drain:
                    self._bar.drain_all()
            except Exception:
                logger.exception("Failed finalizing bar effect '%s'", label)
                result = "restore_failed" if should_restore else "drain_failed"

        self._bar.release_effect()
        with self._lock:
            if self._run_id is run_id:
                self._thread = None
                self._run_id = None
                self._mode = None
                self._active_effect = None
                self._pending_burst = None
                self._burst_active = False
                self._burst_variant = None
                self._burst_palette = None
                self._snapshots = {}
                self._last_completed_at = utc_now_iso()
                self._last_result = result
                self._last_restored = restored
                self._last_restore_errors = restore_errors
        self._notify()

    def _loop_worker(
        self,
        run_id: object,
        effect: str,
        ordered_slots: list[int],
        online_set: set[int],
        snapshots: dict[int, dict[str, Any]],
    ) -> None:
        rng = self._rng if self._rng is not None else random.Random()
        dp_map = self._bar.dp_map
        primed = False
        result = "ok"
        try:
            if effect == "party":
                initial_frame, initial_hues = pick_party_random_frame(ordered_slots, {}, rng)
            else:
                initial_frame = build_fireplace_initial_frame(ordered_slots)
                initial_hues = {}

            prime_payloads = {
                slot: _colour_dp_payload(dp_map, initial_frame[slot])
                for slot in ordered_slots
                if slot in online_set and slot in initial_frame
            }
            primed = True
            prime_errs = self._bar.apply_raw_dps(prime_payloads, nowait=False, publish=False)
            if prime_errs:
                logger.warning("Bar effect '%s' prime warnings: %s", effect, prime_errs)

            if self._prime_settle_s > 0 and self._stop_event.wait(self._prime_settle_s):
                return

            last_sent = {slot: initial_frame[slot] for slot in online_set if slot in initial_frame}
            last_drain = time.monotonic()
            if effect == "party":
                self._run_party(ordered_slots, online_set, initial_hues, last_sent, rng, last_drain)
            else:
                self._run_fireplace(ordered_slots, online_set, dict(initial_frame), last_sent, rng, last_drain)
        except Exception as exc:
            logger.exception("Bar effect loop '%s' failed", effect)
            result = f"error: {type(exc).__name__}"
        finally:
            self._finalize_worker(run_id, effect, primed, snapshots, result)

    def _burst_worker(
        self,
        run_id: object,
        variant: str,
        palette: str,
        ordered_slots: list[int],
        online_set: set[int],
        snapshots: dict[int, dict[str, Any]],
    ) -> None:
        dp_map = self._bar.dp_map
        primed = False
        result = "ok"
        try:
            if variant == "180":
                bg_hex, _ = build_180_frames(ordered_slots)
            else:
                bg_hex, _ = build_goal_frames(ordered_slots, palette)

            prime_payloads = {slot: _colour_dp_payload(dp_map, bg_hex) for slot in online_set}
            primed = True
            prime_errs = self._bar.apply_raw_dps(prime_payloads, nowait=False, publish=False)
            if prime_errs:
                logger.warning("Celebrate burst '%s' prime warnings: %s", variant, prime_errs)

            if self._prime_settle_s > 0 and self._stop_event.wait(self._prime_settle_s):
                return

            self._play_burst_frames(ordered_slots, online_set, variant, palette, already_primed_bg=True)
        except Exception as exc:
            logger.exception("Celebrate burst '%s' failed", variant)
            result = f"error: {type(exc).__name__}"
        finally:
            self._finalize_worker(run_id, f"celebrate:{variant}", primed, snapshots, result)
