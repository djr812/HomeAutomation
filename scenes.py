"""Bar/home scene runner, animated bar effects host, and timed A/C preset scheduler for HA."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
import os
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import math
import threading
import time
from typing import Any, Callable

from drivers.base import utc_now_iso
from drivers.manager import HardwareManager
from effects import LightningChaser
from scene_effects import (
    BarEffectRunner,
    CELEBRATE_DEFAULT_VARIANT,
    CELEBRATE_VARIANTS,
    GOAL_COMET_PALETTES,
    LATE_NIGHT_DEFAULT_VARIANT,
    LATE_NIGHT_VARIANTS,
    LOOP_SLUGS,
    MATCH_NIGHT_DEFAULT_PALETTE,
    MATCH_NIGHT_PALETTES,
    SERVERY_DEFAULT_VARIANT,
    SERVERY_VARIANTS,
    VALID_SPEEDS,
    build_late_night_payloads,
    build_match_night_payloads,
    build_scene_options_metadata,
    build_servery_payloads,
    validate_choice,
)

logger = logging.getLogger("ha.scenes")
MAX_PRESET_MINUTES = 720.0
SEASONAL_GROUP_CANDIDATES: tuple[str, ...] = ("seasonal", "christmas", "festive", "xmas")

SKIP_MESSAGES: dict[str, str] = {
    "effect_busy": "Bar lights are busy with another sweep or effect.",
    "already_running": "That effect is already running.",
    "burst_already_running": "A celebration burst is already running.",
    "no_online_bulbs": "No online bar downlights are available.",
    "bar_lights_disabled": "Bar lights driver is disabled.",
    "stop_timed_out": "Timed out stopping the active bar lighting effect.",
}


@dataclass(frozen=True)
class SceneSpec:
    slug: str
    label: str
    description: str
    action: str  # "white", "off", "servery", "late_night", "match_night", "loop", "burst"
    category: str = "mood"  # "everyday", "mood", "animated", "burst"
    pinned: bool = False
    brightness: int = 0
    colour_temp: int = 0
    darts_mode: bool = False
    supports_include_aircon: bool = False
    supports_speed: bool = False
    mutes_lightning: bool = False
    plugs_on: tuple[str, ...] = ()
    toggle_plug: str | None = None
    pool_table_brightness: int | None = None
    pool_table_temp: int | None = None
    custom: bool = False
    bar_mode: str = "white"  # "unchanged", "off", "white", "colour"
    bar_hue: int = 0
    bar_sat: int = 1000
    bar_val: int = 1000
    pool_table_mode: str = "unchanged"  # "unchanged", "off", "white"
    plugs_off: tuple[str, ...] = ()
    loop_effect: str | None = None
    yamaha_action: str | None = None  # "play_subwave" | "stop_subwave"
    yamaha_zone: str = "zone2"  # "main" | "zone2" | "both"
    bartv_action: str | None = None  # "home" | "firestick" | "dtv" | "kayo" | "ambient" | "mute" | "off"
    bartv_channel: str | None = None
    google_enabled: bool = False
    front_door_mode: str = "unchanged"  # "unchanged" | "on" | "off" | "auto"
    fosi_action: str = "unchanged"  # "unchanged" | "on" | "off" | "opt" | "rca" | "bt" | "aux"
    undercounter_led: str = "unchanged"  # "unchanged" | "on" | "off"
    bar_fans_action: str = "unchanged"  # "unchanged" | "on" | "off"
    media_fans_action: str = "unchanged"  # "unchanged" | "on" | "off"
    bar_floor_fans_action: str = "unchanged"  # "unchanged" | "on" | "off"
    ac_action: str = "unchanged"  # "unchanged" | "off" | "preset" | "manual"
    ac_preset: str | None = None
    ac_mode: str | None = None
    ac_temp: int | None = None

    @property
    def kind(self) -> str:
        if self.action == "loop":
            return "loop"
        if self.action == "burst":
            return "burst"
        return "static"


DEFAULT_SCENES: tuple[SceneSpec, ...] = (
    SceneSpec(
        slug="bar_on",
        label="All Bar On",
        description="Max warm white on Bar 1-7, 25% warm glow on Pool Table bulbs, plus BarLights1, BarLights2 & BarLights3.",
        action="white",
        category="everyday",
        pinned=True,
        brightness=1000,
        colour_temp=220,
        pool_table_brightness=250,
        pool_table_temp=150,
        plugs_on=("bar_lights_1", "bar_lights_2", "bar_lights_3", "bar_lights_4", "pool_table_lights"),
    ),
    SceneSpec(
        slug="pool_game",
        label="Pool Game",
        description="100% crisp white on Pool Table bulbs, Bar 1-7 at 50% warm white, plus BarLights1 & BarLights2.",
        action="white",
        category="everyday",
        pinned=True,
        brightness=500,
        colour_temp=300,
        pool_table_brightness=1000,
        pool_table_temp=850,
        plugs_on=("bar_lights_1", "bar_lights_2", "bar_lights_4", "pool_table_lights"),
    ),
    SceneSpec(
        slug="darts",
        label="All Darts On",
        description="DartsLights on, Pool Table bulbs at 20% warm white, Bar 1-7 at 30% natural white, lightning muted.",
        action="white",
        category="everyday",
        pinned=True,
        brightness=300,
        colour_temp=500,
        pool_table_brightness=200,
        pool_table_temp=200,
        darts_mode=True,
        mutes_lightning=True,
        plugs_on=("darts_lights", "pool_table_lights"),
    ),
    SceneSpec(
        slug="house_lights",
        label="House Lights",
        description="Toggle the overhead House Lights relay on or off.",
        action="toggle_plug",
        category="everyday",
        pinned=True,
        toggle_plug="house_lights",
    ),
    SceneSpec(
        slug="all_off",
        label="All Off",
        description="Turn off Bar 1-7, Pool Table bulbs, BarLights1/2, DartsLights, House Lights, Bar TV/Firestick, and Zone 2 audio (A/C optional).",
        action="off",
        category="everyday",
        pinned=True,
        supports_include_aircon=True,
        yamaha_action="stop_subwave",
        yamaha_zone="zone2",
        bartv_action="off",
    ),
    SceneSpec(
        slug="party_off",
        label="Party Off",
        description="Shut down bar lights, TV, and fans; turn on House Lights; play Closing Time on Zone 2; then turn off House Lights, Zone 2, and Fosi amp when the song ends.",
        action="party_off",
        category="everyday",
        pinned=True,
    ),
    SceneSpec(
        slug="spotify_liked",
        label="Spotify Liked",
        description="Shuffle your Spotify Liked Songs on Yamaha Zone 2 (leaves lights and Main Zone untouched).",
        action="audio",
        category="everyday",
        pinned=True,
        yamaha_action="play_spotify_liked",
        yamaha_zone="zone2",
    ),
    SceneSpec(
        slug="kayo_sports",
        label="Kayo Sports",
        description="Turn on the Kogan Bar TV, switch to the Firestick, and launch Kayo Sports (leaves lights untouched).",
        action="audio",
        category="everyday",
        pinned=True,
        bartv_action="kayo",
    ),
    SceneSpec(
        slug="media_cool_on",
        label="Media Cool On",
        description="Start Media Room A/C (Cool 23°C, Auto fan) and set both Media Room fans to Speed 3 (leaves lights and audio untouched).",
        action="climate",
        category="everyday",
        pinned=True,
    ),
    SceneSpec(
        slug="media_cool_off",
        label="Media Cool Off",
        description="Turn off Media Room A/C and both Media Room ceiling fans (leaves lights and audio untouched).",
        action="climate",
        category="everyday",
        pinned=True,
    ),
    SceneSpec(
        slug="servery_focus",
        label="Servery Focus",
        description="Crisp warm white on Bar 1\u20134 with a relaxed tapered accent on Bar 5\u20137.",
        action="servery",
        category="mood",
    ),
    SceneSpec(
        slug="warm_chill",
        label="Warm Chill",
        description="Relaxed warm ambient white glow across the bar.",
        action="white",
        category="mood",
        brightness=450,
        colour_temp=220,
    ),
    SceneSpec(
        slug="movie_dim",
        label="Movie / Dim",
        description="Low warm white bar glow for watching TV or films.",
        action="white",
        category="mood",
        brightness=140,
        colour_temp=120,
    ),
    SceneSpec(
        slug="late_night",
        label="Late Night",
        description="Low-glare amber or indigo glow for late drinks near screens.",
        action="late_night",
        category="mood",
    ),
    SceneSpec(
        slug="match_night",
        label="Match Night",
        description="Swappable team colour palettes across the bar, plus seasonal Festive.",
        action="match_night",
        category="mood",
    ),
    SceneSpec(
        slug="fireplace",
        label="Fireplace",
        description="Gentle ember drift between deep orange, amber, and soft gold.",
        action="loop",
        category="animated",
        supports_speed=True,
        mutes_lightning=True,
    ),
    SceneSpec(
        slug="party",
        label="Party",
        description="Vivid spaced random colours cycling into end-to-end chases.",
        action="loop",
        category="animated",
        supports_speed=True,
        mutes_lightning=True,
    ),
    SceneSpec(
        slug="lets_party",
        label="Let's Party",
        description="Bar Downlights Party effect, Darts Lights, BarLights1, BarLights2 & BarLights3 on, and Pool Table at 30% warm white.",
        action="loop",
        loop_effect="party",
        category="animated",
        pinned=True,
        supports_speed=True,
        mutes_lightning=True,
        pool_table_brightness=300,
        pool_table_temp=150,
        yamaha_action="play_spotify_liked",
        yamaha_zone="zone2",
        bartv_action="ambient",
        plugs_on=("darts_lights", "bar_lights_1", "bar_lights_2", "bar_lights_3", "bar_lights_4", "pool_table_lights"),
    ),
    SceneSpec(
        slug="celebrate",
        label="Celebrate",
        description="Short burst that flashes and restores your current lighting.",
        action="burst",
        category="burst",
    ),
)

EventCallback = Callable[[str, str, str], None]


def _validate_duration_minutes(raw: Any) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError("duration_minutes must be a number.")
    minutes = float(raw)
    if math.isnan(minutes) or math.isinf(minutes):
        raise ValueError("duration_minutes must be finite.")
    if minutes <= 0 or minutes > MAX_PRESET_MINUTES:
        raise ValueError(f"duration_minutes must be greater than 0 and at most {int(MAX_PRESET_MINUTES)}.")
    return minutes



CUSTOM_SCENES_PATH = Path(__file__).resolve().parent / "data" / "custom_scenes.json"


def _slugify_scene(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(label or "").strip().lower()).strip("_")
    return slug[:40] or "custom_scene"


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(round(float(val)))))
    except (TypeError, ValueError):
        return default


def _spec_to_custom_dict(spec: SceneSpec) -> dict[str, Any]:
    return {
        "slug": spec.slug,
        "label": spec.label,
        "description": spec.description,
        "category": spec.category,
        "pinned": bool(spec.pinned),
        "mutes_lightning": bool(spec.mutes_lightning),
        "bar_mode": spec.bar_mode,
        "brightness": int(spec.brightness),
        "colour_temp": int(spec.colour_temp),
        "bar_hue": int(spec.bar_hue),
        "bar_sat": int(spec.bar_sat),
        "bar_val": int(spec.bar_val),
        "pool_table_mode": spec.pool_table_mode,
        "pool_table_brightness": spec.pool_table_brightness,
        "pool_table_temp": spec.pool_table_temp,
        "plugs_on": list(spec.plugs_on),
        "plugs_off": list(spec.plugs_off),
        "bartv_action": spec.bartv_action,
        "bartv_channel": spec.bartv_channel,
        "yamaha_action": spec.yamaha_action,
        "yamaha_zone": spec.yamaha_zone,
        "google_enabled": bool(spec.google_enabled) if spec.custom else True,
        "front_door_mode": spec.front_door_mode,
        "fosi_action": spec.fosi_action,
        "undercounter_led": spec.undercounter_led,
        "bar_fans_action": spec.bar_fans_action,
        "media_fans_action": spec.media_fans_action,
        "bar_floor_fans_action": spec.bar_floor_fans_action,
        "ac_action": spec.ac_action,
        "ac_preset": spec.ac_preset,
        "ac_mode": spec.ac_mode,
        "ac_temp": spec.ac_temp,
    }


def _custom_dict_to_spec(data: dict[str, Any], *, slug_override: str | None = None) -> SceneSpec:
    label = str(data.get("label") or "").strip()
    if not label:
        raise ValueError("Scene name (label) is required.")
    slug = slug_override or str(data.get("slug") or "").strip().lower() or _slugify_scene(label)
    slug = _slugify_scene(slug)

    bar_mode = str(data.get("bar_mode") or "unchanged").strip().lower()
    if bar_mode not in ("unchanged", "off", "white", "colour"):
        bar_mode = "unchanged"

    pt_mode = str(data.get("pool_table_mode") or "unchanged").strip().lower()
    if pt_mode not in ("unchanged", "off", "white"):
        pt_mode = "unchanged"

    plugs_on = tuple(str(p).strip() for p in (data.get("plugs_on") or []) if str(p).strip())
    plugs_off = tuple(
        str(p).strip()
        for p in (data.get("plugs_off") or [])
        if str(p).strip() and str(p).strip() not in plugs_on
    )

    return SceneSpec(
        slug=slug,
        label=label[:60],
        description=str(data.get("description") or "").strip()[:200],
        action="custom",
        category=str(data.get("category") or "custom").strip().lower() or "custom",
        pinned=bool(data.get("pinned", False)),
        brightness=_clamp_int(data.get("brightness"), 10, 1000, 500),
        colour_temp=_clamp_int(data.get("colour_temp"), 0, 1000, 300),
        mutes_lightning=bool(data.get("mutes_lightning", False)),
        plugs_on=plugs_on,
        plugs_off=plugs_off,
        pool_table_brightness=_clamp_int(data.get("pool_table_brightness"), 10, 1000, 500) if pt_mode == "white" else None,
        pool_table_temp=_clamp_int(data.get("pool_table_temp"), 0, 1000, 300) if pt_mode == "white" else None,
        custom=True,
        bar_mode=bar_mode,
        bar_hue=_clamp_int(data.get("bar_hue"), 0, 360, 0),
        bar_sat=_clamp_int(data.get("bar_sat"), 0, 1000, 1000),
        bar_val=_clamp_int(data.get("bar_val"), 10, 1000, 1000),
        pool_table_mode=pt_mode,
        bartv_action=(
            str(data.get("bartv_action") or "").strip().lower()
            if str(data.get("bartv_action") or "").strip().lower()
            in ("home", "firestick", "dtv", "kayo", "ambient", "mute", "off")
            else None
        ),
        bartv_channel=(
            "".join(c for c in str(data.get("bartv_channel") or "") if c.isdigit())[:4] or None
            if str(data.get("bartv_action") or "").strip().lower() == "dtv"
            else None
        ),
        yamaha_action=(
            str(data.get("yamaha_action") or "").strip().lower()
            if str(data.get("yamaha_action") or "").strip().lower()
            in ("play_subwave", "stop_subwave", "play_spotify_liked", "stop_spotify")
            else None
        ),
        yamaha_zone=(
            str(data.get("yamaha_zone") or "zone2").strip().lower()
            if str(data.get("yamaha_zone") or "zone2").strip().lower()
            in ("zone2", "main", "both")
            else "zone2"
        ),
        google_enabled=bool(data.get("google_enabled", False)),
        front_door_mode=(
            str(data.get("front_door_mode") or "unchanged").strip().lower()
            if str(data.get("front_door_mode") or "unchanged").strip().lower()
            in ("unchanged", "on", "off", "auto")
            else "unchanged"
        ),
        fosi_action=(
            str(data.get("fosi_action") or "unchanged").strip().lower()
            if str(data.get("fosi_action") or "unchanged").strip().lower()
            in ("unchanged", "on", "off", "opt", "rca", "bt", "aux")
            else "unchanged"
        ),
        undercounter_led=(
            str(data.get("undercounter_led") or "unchanged").strip().lower()
            if str(data.get("undercounter_led") or "unchanged").strip().lower()
            in ("unchanged", "on", "off")
            else "unchanged"
        ),
        bar_fans_action=(
            str(data.get("bar_fans_action") or "unchanged").strip().lower()
            if str(data.get("bar_fans_action") or "unchanged").strip().lower()
            in ("unchanged", "on", "off")
            else "unchanged"
        ),
        media_fans_action=(
            str(data.get("media_fans_action") or "unchanged").strip().lower()
            if str(data.get("media_fans_action") or "unchanged").strip().lower()
            in ("unchanged", "on", "off")
            else "unchanged"
        ),
        bar_floor_fans_action=(
            str(data.get("bar_floor_fans_action") or "unchanged").strip().lower()
            if str(data.get("bar_floor_fans_action") or "unchanged").strip().lower()
            in ("unchanged", "on", "off")
            else "unchanged"
        ),
        ac_action=(
            str(data.get("ac_action") or "unchanged").strip().lower()
            if str(data.get("ac_action") or "unchanged").strip().lower()
            in ("unchanged", "off", "preset", "manual")
            else "unchanged"
        ),
        ac_preset=(
            str(data.get("ac_preset") or "").strip() or None
            if str(data.get("ac_action") or "").strip().lower() == "preset"
            else None
        ),
        ac_mode=(
            str(data.get("ac_mode") or "cool").strip().lower()
            if str(data.get("ac_action") or "").strip().lower() == "manual"
            and str(data.get("ac_mode") or "cool").strip().lower() in ("cool", "heat", "dry", "fan", "auto")
            else None
        ),
        ac_temp=(
            _clamp_int(data.get("ac_temp"), 16, 30, 23)
            if str(data.get("ac_action") or "").strip().lower() == "manual"
            else None
        ),
    )


class SceneEngine:
    """Executes lighting scenes, runs bar animation loops/bursts, and schedules A/C step-backs."""

    def __init__(
        self,
        hw: HardwareManager,
        chaser: LightningChaser,
        *,
        on_event: EventCallback | None = None,
    ) -> None:
        self._hw = hw
        self._chaser = chaser
        self._on_event = on_event
        self._builtin_slugs: set[str] = {spec.slug for spec in DEFAULT_SCENES}
        self._custom_scenes_path: Path = CUSTOM_SCENES_PATH
        self._scenes: dict[str, SceneSpec] = {spec.slug: spec for spec in DEFAULT_SCENES}
        self._load_custom_scenes()
        self._options_meta = build_scene_options_metadata()
        self._presets: dict[str, dict[str, Any]] = {
            str(slug): dict(spec)
            for slug, spec in (hw.aircon.presets or {}).items()
            if isinstance(spec, dict)
        }

        self._state_lock = threading.Lock()
        self._scene_lock = asyncio.Lock()
        self._active_scene: str | None = None
        self._pre_effect_scene: str | None = None
        self._pre_effect_darts_mode = False
        self._last_scene_at: str | None = None
        self._last_scene_source: str | None = None
        self._last_scene_errors: dict[str, Any] = {}

        self._servery_variant = SERVERY_DEFAULT_VARIANT
        self._late_night_variant = LATE_NIGHT_DEFAULT_VARIANT
        self._match_palette = MATCH_NIGHT_DEFAULT_PALETTE
        self._celebrate_variant = CELEBRATE_DEFAULT_VARIANT

        self._effects = BarEffectRunner(
            hw.bar_lights,
            on_change=self._on_effect_change,
        )

        self._ac_op_lock = asyncio.Lock()
        self._ac_task: asyncio.Task[None] | None = None
        self._ac_run_id: object | None = None
        self._active_ac: dict[str, Any] | None = None
        self._last_preset: str | None = None
        self._last_preset_at: str | None = None
        self._last_preset_completed_at: str | None = None
        self._last_preset_result: str | None = None

    @property
    def scene_slugs(self) -> tuple[str, ...]:
        return tuple(self._scenes.keys())

    @property
    def preset_slugs(self) -> tuple[str, ...]:
        return tuple(self._presets.keys())

    def _load_custom_scenes(self) -> None:
        if not self._custom_scenes_path.exists():
            return
        try:
            raw = json.loads(self._custom_scenes_path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning("Failed to read %s: %s", self._custom_scenes_path, exc)
            return
        items = raw.get("scenes", []) if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                spec = _custom_dict_to_spec(item)
                if spec.slug in self._builtin_slugs:
                    continue
                self._scenes[spec.slug] = spec
            except Exception as exc:
                log.warning("Skipping invalid custom scene entry: %s", exc)

    def _save_custom_scenes(self) -> None:
        self._custom_scenes_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "scenes": [
                _spec_to_custom_dict(s)
                for s in self._scenes.values()
                if s.custom
            ],
        }
        tmp = self._custom_scenes_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self._custom_scenes_path)

    def create_custom_scene(self, data: dict[str, Any]) -> dict[str, Any]:
        with self._state_lock:
            base_slug = _slugify_scene(str(data.get("slug") or data.get("label") or ""))
            slug = base_slug
            idx = 2
            while slug in self._scenes:
                slug = f"{base_slug}_{idx}"
                idx += 1
            spec = _custom_dict_to_spec(data, slug_override=slug)
            self._scenes[spec.slug] = spec
            self._save_custom_scenes()
        self._emit_event("scene_create", spec.slug, spec.label)
        self._publish()
        return _spec_to_custom_dict(spec)

    def update_custom_scene(self, slug: str, data: dict[str, Any]) -> dict[str, Any]:
        clean = str(slug or "").strip().lower()
        with self._state_lock:
            existing = self._scenes.get(clean)
            if existing is None:
                raise ValueError(f"Unknown scene {slug!r}.")
            if not existing.custom or clean in self._builtin_slugs:
                raise ValueError(f"Built-in scene {clean!r} cannot be modified.")
            spec = _custom_dict_to_spec(data, slug_override=clean)
            self._scenes[clean] = spec
            self._save_custom_scenes()
        self._emit_event("scene_update", clean, spec.label)
        self._publish()
        return _spec_to_custom_dict(spec)

    def delete_custom_scene(self, slug: str) -> dict[str, Any]:
        clean = str(slug or "").strip().lower()
        with self._state_lock:
            existing = self._scenes.get(clean)
            if existing is None:
                raise ValueError(f"Unknown scene {slug!r}.")
            if not existing.custom or clean in self._builtin_slugs:
                raise ValueError(f"Built-in scene {clean!r} cannot be deleted.")
            del self._scenes[clean]
            if self._active_scene == clean:
                self._active_scene = None
            self._save_custom_scenes()
        self._emit_event("scene_delete", clean, existing.label)
        self._publish()
        return {"deleted": clean, "label": existing.label}

    async def _run_extra_scene_actions(self, spec: SceneSpec, errors: dict[str, Any]) -> None:
        """Run optional Front Door, Broadlink (Fosi/LED/Fans), and Media Room A/C actions."""
        # Front Door Light
        fd = getattr(self._hw, "front_door_light", None)
        if fd is not None and spec.front_door_mode != "unchanged":
            try:
                if spec.front_door_mode == "on":
                    await asyncio.to_thread(fd.set_power, True)
                elif spec.front_door_mode == "off":
                    await asyncio.to_thread(fd.set_power, False)
                elif spec.front_door_mode == "auto":
                    await asyncio.to_thread(fd.set_auto_enabled, True)
            except Exception as exc:
                errors["front_door_light"] = str(exc)

        # Broadlink devices
        bl = getattr(self._hw, "broadlink", None)
        if bl is not None:
            if spec.fosi_action != "unchanged":
                try:
                    if spec.fosi_action == "on":
                        await asyncio.to_thread(bl.ensure_power, "fosi_amp", True)
                    elif spec.fosi_action == "off":
                        await asyncio.to_thread(bl.ensure_power, "fosi_amp", False)
                    else:
                        await asyncio.to_thread(bl.ensure_power_and_input, "fosi_amp", spec.fosi_action)
                except Exception as exc:
                    errors["fosi_amp"] = str(exc)

            if spec.undercounter_led != "unchanged":
                try:
                    await asyncio.to_thread(bl.ensure_power, "undercounter_led", spec.undercounter_led == "on")
                except Exception as exc:
                    errors["undercounter_led"] = str(exc)

            if spec.bar_fans_action != "unchanged":
                target = spec.bar_fans_action == "on"
                for dev in ("bar_fan_left", "bar_fan_right"):
                    try:
                        await asyncio.to_thread(bl.ensure_power, dev, target)
                    except Exception as exc:
                        errors[dev] = str(exc)

            if spec.media_fans_action != "unchanged":
                target = spec.media_fans_action == "on"
                for dev in ("media_fan_left", "media_fan_right"):
                    try:
                        await asyncio.to_thread(bl.ensure_power, dev, target)
                    except Exception as exc:
                        errors[dev] = str(exc)

            if spec.bar_floor_fans_action != "unchanged":
                try:
                    await asyncio.to_thread(bl.ensure_power, "bar_floor_fans", spec.bar_floor_fans_action == "on")
                except Exception as exc:
                    errors["bar_floor_fans"] = str(exc)

        # Media Room A/C
        ac = getattr(self._hw, "aircon", None)
        if ac is not None and spec.ac_action != "unchanged":
            try:
                if spec.ac_action == "off":
                    if hasattr(ac, "set_state"):
                        await asyncio.to_thread(ac.set_state, power=False)
                    elif hasattr(ac, "set_power"):
                        await asyncio.to_thread(ac.set_power, False)
                elif spec.ac_action == "preset" and spec.ac_preset:
                    await self.start_ac_preset(spec.ac_preset, source="scene")
                elif spec.ac_action == "manual":
                    if hasattr(ac, "set_state"):
                        await asyncio.to_thread(
                            ac.set_state,
                            power=True,
                            mode=spec.ac_mode or "cool",
                            setpoint=spec.ac_temp or 23,
                        )
            except Exception as exc:
                errors["aircon"] = str(exc)

    async def preview_custom_scene(self, data: dict[str, Any]) -> dict[str, Any]:
        payload = dict(data or {})
        if not str(payload.get("label") or "").strip():
            payload["label"] = "Preview"
        spec = _custom_dict_to_spec(payload, slug_override="_preview")
        errors: dict[str, Any] = {}

        async with self._scene_lock:
            tasks: list[tuple[str, Any]] = []
            if self._hw.bar_lights.enabled:
                if spec.bar_mode == "off":
                    tasks.append(("bar_lights", asyncio.to_thread(self._hw.bar_lights.set_power, False)))
                elif spec.bar_mode == "white":
                    tasks.append((
                        "bar_lights",
                        asyncio.to_thread(
                            self._hw.bar_lights.set_white,
                            spec.brightness,
                            spec.colour_temp,
                            turn_on=True,
                        ),
                    ))
                elif spec.bar_mode == "colour":
                    colour_fn = getattr(self._hw.bar_lights, "set_colour", None) or getattr(self._hw.bar_lights, "set_hsv", None)
                    if colour_fn is not None:
                        tasks.append((
                            "bar_lights",
                            asyncio.to_thread(colour_fn, spec.bar_hue, spec.bar_sat, spec.bar_val, turn_on=True),
                        ))

            if self._hw.pool_table_lights.enabled:
                if spec.pool_table_mode == "off":
                    tasks.append(("pool_table_lights", asyncio.to_thread(self._hw.pool_table_lights.set_power, False)))
                elif spec.pool_table_mode == "white" and spec.pool_table_brightness is not None:
                    tasks.append((
                        "pool_table_lights",
                        asyncio.to_thread(
                            self._hw.pool_table_lights.set_white,
                            spec.pool_table_brightness,
                            spec.pool_table_temp,
                            on=True,
                        ),
                    ))

            enabled_plugs = set(self._hw.plugs.slugs)
            for p_slug in spec.plugs_on:
                if p_slug in enabled_plugs:
                    tasks.append((f"plug:{p_slug}", asyncio.to_thread(self._hw.plugs.set_power, p_slug, True)))
            for p_slug in spec.plugs_off:
                if p_slug in enabled_plugs:
                    tasks.append((f"plug:{p_slug}", asyncio.to_thread(self._hw.plugs.set_power, p_slug, False)))

            if tasks:
                results = await asyncio.gather(*(coro for _, coro in tasks))
                plug_errs: dict[str, str] = {}
                for (tag, _), res in zip(tasks, results):
                    if tag == "bar_lights" and res:
                        errors["bar_lights"] = {str(k): str(v) for k, v in res.items()}
                    elif tag == "pool_table_lights" and res:
                        errors["pool_table_lights"] = {str(k): str(v) for k, v in res.items()}
                    elif tag.startswith("plug:") and res:
                        plug_errs[tag.split(":", 1)[1]] = str(res)
                if plug_errs:
                    errors["plugs"] = plug_errs

            await self._run_extra_scene_actions(spec, errors)

        return {"ok": len(errors) == 0, "errors": errors}



    @property
    def effects(self) -> BarEffectRunner:
        return self._effects

    def _on_effect_change(self, effect_state: dict[str, Any]) -> None:
        last_result = str(effect_state.get("last_result") or "")
        if effect_state.get("mode") is None and last_result.startswith("error:"):
            with self._state_lock:
                if self._active_scene in LOOP_SLUGS:
                    self._active_scene = None
                    self._pre_effect_scene = None
                    self._pre_effect_darts_mode = False
                self._last_scene_errors = {"effect": last_result}
        self._publish()

    def _publish(self) -> None:
        self._hw.hub.publish("scenes", self.get_state())

    def _emit_event(self, action: str, target: str, detail: str = "") -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(action, target, detail)
        except Exception:
            logger.exception("Scene event callback failed for %s (%s)", action, target)

    def clear_active_scene(self, *, clear_darts: bool = False) -> None:
        """Clear the highlighted scene after manual bar-light adjustments."""
        with self._state_lock:
            changed = self._active_scene is not None
            self._active_scene = None
            self._pre_effect_scene = None
            self._pre_effect_darts_mode = False
        if clear_darts:
            self._chaser.set_darts_mode(False)
        if changed:
            self._publish()

    def set_effect_speed(self, speed: str, *, effect: str | None = None) -> dict[str, Any]:
        """Update continuous loop speed live ('slow', 'med', or 'fast')."""
        clean_speed = validate_choice(speed, VALID_SPEEDS, field="speed", default="")
        res = self._effects.set_speed(clean_speed, effect=effect)
        st = self._effects.get_state()
        target = effect.strip().lower() if isinstance(effect, str) and effect.strip() else (
            st["active_effect"] if st.get("mode") == "loop" else None
        )
        return {**res, "effect": target}

    def _turn_on_seasonal_plugs(self) -> tuple[str | None, list[str], dict[str, Any]]:
        """Turn on the configured seasonal/festive smart-plug group if present."""
        plugs_state = self._hw.plugs.get_state()
        plug_list = plugs_state.get("plugs") or []
        group_map: dict[str, str] = {}
        for item in plug_list:
            if not isinstance(item, dict) or item.get("enabled") is False:
                continue
            for grp in item.get("groups") or ():
                raw = str(grp).strip()
                if raw:
                    group_map.setdefault(raw.lower(), raw)
        chosen = next((group_map[key] for key in SEASONAL_GROUP_CANDIDATES if key in group_map), None)
        if chosen is None:
            return None, [], {"plugs": "No seasonal plug group found in config.yaml."}
        res = self._hw.plugs.set_group_power(chosen, True)
        if not isinstance(res, dict):
            return chosen, [], {}
        skipped = list(res.get("skipped_locked") or [])
        errs = {"plugs": dict(res["errors"])} if res.get("errors") else {}
        return chosen, skipped, errs

    def get_state(self) -> dict[str, Any]:
        """Return a JSON-safe snapshot of scenes, active bar effect, options, and A/C countdown."""
        active_ac = self._active_ac
        active_ac_out: dict[str, Any] | None = None
        if active_ac is not None:
            remaining = max(0, int(math.ceil(active_ac["ends_mono"] - time.monotonic())))
            active_ac_out = {
                "slug": active_ac["slug"],
                "label": active_ac["label"],
                "source": active_ac["source"],
                "started_at": active_ac["started_at"],
                "ends_at": active_ac["ends_at"],
                "duration_seconds": active_ac["duration_seconds"],
                "remaining_seconds": remaining,
                "step_back": dict(active_ac["step_back"]),
            }

        with self._state_lock:
            active_scene = self._active_scene
            last_scene_at = self._last_scene_at
            last_scene_source = self._last_scene_source
            last_scene_errors = dict(self._last_scene_errors)
            selections = {
                "servery_focus": self._servery_variant,
                "late_night": self._late_night_variant,
                "match_night": self._match_palette,
                "celebrate": self._celebrate_variant,
            }

        effect_state = self._effects.get_state()
        return {
            "active_scene": active_scene,
            "darts_mode": bool(self._chaser.get_state().get("darts_mode", False)),
            "last_scene_at": last_scene_at,
            "last_scene_source": last_scene_source,
            "last_scene_errors": last_scene_errors,
            "effect": effect_state,
            "selections": selections,
            "options": self._options_meta,
            "scenes": [
                {
                    "slug": s.slug,
                    "label": s.label,
                    "description": s.description,
                    "category": s.category,
                    "kind": s.kind,
                    "pinned": s.pinned,
                    "darts_mode": s.darts_mode,
                    "supports_include_aircon": s.supports_include_aircon,
                    "supports_speed": s.supports_speed,
                    "mutes_lightning": s.mutes_lightning,
                    "supports_seasonal_plugs": s.slug == "match_night",
                    "custom": s.custom,
                    "google_enabled": bool(s.google_enabled) if s.custom else True,
                    "config": _spec_to_custom_dict(s),
                }
                for s in self._scenes.values()
            ],
            "ac_presets": [
                {
                    "slug": slug,
                    "label": str(spec.get("label") or slug),
                    "mode": spec.get("mode"),
                    "setpoint": spec.get("setpoint"),
                    "fan_speed": spec.get("fan_speed"),
                    "duration_minutes": spec.get("duration_minutes"),
                    "step_back_mode": spec.get("step_back_mode"),
                    "step_back_setpoint": spec.get("step_back_setpoint"),
                    "step_back_fan_speed": spec.get("step_back_fan_speed"),
                    "power_off_on_end": bool(spec.get("power_off_on_end", False)),
                }
                for slug, spec in self._presets.items()
            ],
            "active_ac_preset": active_ac_out,
            "last_preset": self._last_preset,
            "last_preset_at": self._last_preset_at,
            "last_preset_completed_at": self._last_preset_completed_at,
            "last_preset_result": self._last_preset_result,
        }

    async def stop_effect(
        self,
        *,
        restore: bool = True,
        drain: bool = True,
        timeout: float = 5.0,
        reason: str = "stopped",
        clear_darts: bool = False,
    ) -> dict[str, Any]:
        """Stop any active continuous loop or burst, optionally restoring captured bulb states."""
        restore_darts: bool | None = None
        should_publish = False
        async with self._scene_lock:
            stop_res = await asyncio.to_thread(
                self._effects.stop,
                restore=restore,
                drain=drain,
                timeout=timeout,
                reason=reason,
            )
            if stop_res["stopped"]:
                was_loop_effect = stop_res.get("effect") in LOOP_SLUGS
                with self._state_lock:
                    if was_loop_effect:
                        if restore:
                            self._active_scene = self._pre_effect_scene
                            restore_darts = self._pre_effect_darts_mode
                        else:
                            if self._active_scene in LOOP_SLUGS:
                                self._active_scene = None
                            if clear_darts:
                                restore_darts = False
                        self._pre_effect_scene = None
                        self._pre_effect_darts_mode = False
                    if stop_res.get("restore_errors"):
                        self._last_scene_errors = {"bar_lights": dict(stop_res["restore_errors"])}
                    elif restore:
                        self._last_scene_errors = {}
                if restore_darts is not None:
                    self._chaser.set_darts_mode(restore_darts)
                should_publish = True
            with self._state_lock:
                current_scene = self._active_scene

        if should_publish:
            self._publish()
        return {
            "ok": (not stop_res.get("timed_out")) and (not stop_res.get("restore_errors")),
            **stop_res,
            "active_scene": current_scene,
        }

    async def _run_yamaha_scene_action(self, spec: SceneSpec, errors: dict[str, Any]) -> None:
        action = (spec.yamaha_action or "").strip().lower()
        if not action or not hasattr(self._hw, "yamaha"):
            return
        zone = spec.yamaha_zone or "zone2"
        try:
            if action == "play_subwave":
                await self._hw.yamaha.play_subwave(zone=zone)
                if zone.strip().lower() in ("zone2", "both") and getattr(self._hw, "broadlink", None) and self._hw.broadlink.enabled:
                    try:
                        await asyncio.to_thread(self._hw.broadlink.ensure_power, "fosi_amp", True)
                    except Exception as exc:
                        errors["fosi_amp"] = str(exc)
            elif action == "stop_subwave":
                try:
                    await self._hw.yamaha.stop_subwave()
                except Exception:
                    pass
                await self._hw.yamaha.set_power(zone, False)
            elif action == "play_spotify_liked":
                zones = ["main", "zone2"] if zone == "both" else [zone]
                main_before: dict[str, Any] | None = None
                if zones == ["zone2"]:
                    try:
                        main_before = await self._hw.yamaha._yxc_get("main/getStatus")
                    except Exception:
                        main_before = None
                    try:
                        await self._hw.yamaha._yxc_get("system/setPartyMode?enable=false")
                    except Exception:
                        pass
                for zkey in zones:
                    await self._hw.yamaha.set_power(zkey, True)
                    await self._hw.yamaha.set_input(zkey, "spotify")
                if "zone2" in zones and getattr(self._hw, "broadlink", None) and self._hw.broadlink.enabled:
                    try:
                        await asyncio.to_thread(self._hw.broadlink.ensure_power, "fosi_amp", True)
                    except Exception as exc:
                        errors["fosi_amp"] = str(exc)
                dev = None
                for _ in range(3):
                    await asyncio.sleep(2.5)
                    dev = await self._hw.spotify.find_yamaha_device()
                    if dev:
                        break
                await self._hw.spotify.play_liked_songs(
                    device_id=(dev["id"] if dev else None),
                    shuffle=True,
                )
                if zones == ["zone2"] and isinstance(main_before, dict):
                    await asyncio.sleep(1.0)
                    prev_power = str(main_before.get("power") or "").lower()
                    prev_input = str(main_before.get("input") or "")
                    try:
                        if prev_power == "on":
                            if prev_input and prev_input != "spotify":
                                await self._hw.yamaha.set_input("main", prev_input)
                        else:
                            await self._hw.yamaha.set_power("main", False)
                        await self._hw.yamaha.set_input("zone2", "spotify")
                    except Exception as restore_exc:
                        logger.warning("Failed to restore Main Zone after Zone 2 Spotify start: %r", restore_exc)
                await self._hw.yamaha.refresh()
            elif action == "stop_spotify":
                if hasattr(self._hw, "spotify"):
                    try:
                        await self._hw.spotify.playback_control("pause")
                    except Exception:
                        pass
                    cached = getattr(self._hw.spotify, "_playback_cache", None)
                    if isinstance(cached, dict):
                        cached["is_playing"] = False
                zones = ["main", "zone2"] if zone == "both" else [zone]
                for zkey in zones:
                    await self._hw.yamaha.set_power(zkey, False)
                await self._hw.yamaha.refresh()
        except Exception as exc:
            errors["yamaha"] = str(exc)

    async def _run_bartv_scene_action(self, spec: SceneSpec, errors: dict[str, Any]) -> None:
        action = (spec.bartv_action or "").strip().lower()
        if not action:
            return
        has_tv = hasattr(self._hw, "bartv")
        has_fs = hasattr(self._hw, "firetv")
        if not has_tv and not has_fs:
            return
        try:
            if action == "off":
                if has_tv:
                    await self._hw.bartv.set_power(False)
                    self._hw.bartv._active_mode = None
                if has_fs:
                    try:
                        await self._hw.firetv.sleep()
                    except Exception:
                        pass
            elif action == "home":
                if has_tv:
                    self._hw.bartv._active_mode = "home"
                    prev_task = getattr(self, "_bartv_bg_task", None)
                    if prev_task and not prev_task.done():
                        prev_task.cancel()

                    async def _bg_home() -> None:
                        try:
                            tv_res = await self._hw.bartv.set_power(True)
                            await asyncio.sleep(5.0 if isinstance(tv_res, dict) and tv_res.get("via") == "ir" else 0.5)
                            for attempt in range(6):
                                try:
                                    await self._hw.bartv.send_key("HOME")
                                    break
                                except Exception as exc:
                                    if attempt == 5:
                                        logger.warning("BarTV bg home failed: %r", exc)
                                        return
                                    await asyncio.sleep(3.0)
                            await asyncio.sleep(3.5)
                            try:
                                await self._hw.bartv.send_key("HOME")
                            except Exception:
                                pass
                        except asyncio.CancelledError:
                            pass
                        except Exception as exc:
                            logger.warning("BarTV bg home error: %r", exc)

                    self._bartv_bg_task = asyncio.create_task(_bg_home())
            elif action == "firestick":
                if has_tv:
                    await self._hw.bartv.set_power(True)
                    self._hw.bartv._active_mode = "firestick"
                if has_fs:
                    await self._hw.firetv.send_key("home")
            elif action == "dtv":
                if has_tv:
                    self._hw.bartv._active_mode = "dtv"
                    ch = (spec.bartv_channel or "").strip()
                    prev_task = getattr(self, "_bartv_bg_task", None)
                    if prev_task and not prev_task.done():
                        prev_task.cancel()

                    async def _bg_dtv(target_ch: str) -> None:
                        try:
                            tv_res = await self._hw.bartv.set_power(True)
                            woke_ir = isinstance(tv_res, dict) and tv_res.get("via") == "ir"
                            await asyncio.sleep(5.0 if woke_ir else 0.5)
                            for attempt in range(6):
                                try:
                                    await self._hw.bartv.launch_dtv()
                                    break
                                except Exception as exc:
                                    if attempt == 5:
                                        logger.warning("BarTV bg launch_dtv failed: %r", exc)
                                        return
                                    await asyncio.sleep(3.0)
                            if target_ch:
                                await asyncio.sleep(3.5)
                                for attempt in range(3):
                                    try:
                                        await self._hw.bartv.tune_channel(target_ch)
                                        logger.info("BarTV bg tuned to channel %s", target_ch)
                                        break
                                    except Exception as exc:
                                        if attempt == 2:
                                            logger.warning("BarTV bg tune_channel(%s) failed: %r", target_ch, exc)
                                        else:
                                            await asyncio.sleep(2.0)
                        except asyncio.CancelledError:
                            pass
                        except Exception as exc:
                            logger.warning("BarTV bg dtv error: %r", exc)

                    self._bartv_bg_task = asyncio.create_task(_bg_dtv(ch))
            elif action == "mute":
                if has_tv:
                    await self._hw.bartv.mute()
            elif action == "kayo":
                if has_tv:
                    await self._hw.bartv.set_power(True)
                    self._hw.bartv._active_mode = "firestick"
                if has_fs:
                    await self._hw.firetv.launch_app("kayo")
            elif action == "ambient":
                if has_tv:
                    await self._hw.bartv.set_power(True)
                    self._hw.bartv._active_mode = "firestick"
                if has_fs:
                    await self._hw.firetv.send_key("home")
                    await asyncio.sleep(0.8)
                    await self._hw.firetv.launch_ambient()
                if has_tv:
                    await asyncio.sleep(0.5)
                    await self._hw.bartv.mute()
        except Exception as exc:
            logger.warning("BarTV scene action %r failed: %r", action, exc)
            errors["bartv"] = repr(exc)

    async def activate_scene(
        self,
        slug: str,
        *,
        source: str = "manual",
        include_aircon: bool = False,
        include_seasonal_plugs: bool = False,
        speed: str | None = None,
        variant: str | None = None,
        palette: str | None = None,
    ) -> dict[str, Any]:
        """Run a static scene, start/update an animated loop, or trigger a celebration burst."""
        clean = str(slug or "").strip().lower()
        spec = self._scenes.get(clean)
        if spec is None:
            raise ValueError(f"Unknown scene {slug!r}; allowed: {list(self._scenes)}.")

        with self._state_lock:
            cur_servery = self._servery_variant
            cur_late = self._late_night_variant
            cur_palette = self._match_palette
            cur_celebrate = self._celebrate_variant

        chosen_speed: str | None = None
        chosen_variant: str | None = None
        chosen_palette: str | None = None

        if spec.action == "servery":
            chosen_variant = validate_choice(variant, SERVERY_VARIANTS, field="variant", default=cur_servery)
        elif spec.action == "late_night":
            chosen_variant = validate_choice(variant, LATE_NIGHT_VARIANTS, field="variant", default=cur_late)
        elif spec.action == "match_night":
            chosen_palette = validate_choice(palette, MATCH_NIGHT_PALETTES, field="palette", default=cur_palette)
        elif spec.action == "loop":
            if speed is not None and str(speed).strip():
                chosen_speed = validate_choice(speed, VALID_SPEEDS, field="speed", default="med")
        elif spec.action == "burst":
            chosen_variant = validate_choice(variant, CELEBRATE_VARIANTS, field="variant", default=cur_celebrate)
            chosen_palette = validate_choice(palette, GOAL_COMET_PALETTES, field="palette", default=cur_palette)

        errors: dict[str, Any] = {}
        skipped_locked: list[str] = []
        cancelled_preset: str | None = None
        cancelled_effect = False
        seasonal_group: str | None = None

        async with self._scene_lock:
            if spec.action == "climate":
                cancelled_preset_local = None
                if spec.slug == "media_cool_on":
                    if self._hw.aircon.enabled:
                        ac_err = await self._hw.aircon.apply_state(
                            power=True, mode="cool", setpoint=23, fan_speed="auto"
                        )
                        if ac_err:
                            errors["aircon"] = ac_err
                    if getattr(self._hw, "broadlink", None) and self._hw.broadlink.enabled:
                        for idx, fan in enumerate(("media_fan_left", "media_fan_right")):
                            if idx > 0:
                                await asyncio.sleep(0.25)
                            try:
                                res = await asyncio.to_thread(self._hw.broadlink.send_command, fan, "speed_3")
                                if not res.get("ok"):
                                    errors[fan] = res.get("error", "send failed")
                            except Exception as exc:
                                errors[fan] = str(exc)
                elif spec.slug == "media_cool_off":
                    cancel_res = await self.cancel_ac_preset(reason="media_cool_off")
                    if cancel_res["cancelled"]:
                        cancelled_preset_local = cancel_res["preset"]
                    if self._hw.aircon.enabled:
                        ac_err = await self._hw.aircon.apply_state(power=False)
                        if ac_err:
                            errors["aircon"] = ac_err
                    if getattr(self._hw, "broadlink", None) and self._hw.broadlink.enabled:
                        for idx, fan in enumerate(("media_fan_left", "media_fan_right")):
                            if idx > 0:
                                await asyncio.sleep(0.25)
                            try:
                                res = await asyncio.to_thread(self._hw.broadlink.send_command, fan, "off")
                                if not res.get("ok"):
                                    errors[fan] = res.get("error", "send failed")
                            except Exception as exc:
                                errors[fan] = str(exc)

                with self._state_lock:
                    self._active_scene = spec.slug
                    self._last_scene_at = utc_now_iso()
                    self._last_scene_source = source
                    self._last_scene_errors = dict(errors)

                state = self.get_state()
                self._hw.hub.publish("scenes", state)
                return {
                    "ok": not errors,
                    "scene": spec.slug,
                    "label": spec.label,
                    "kind": spec.kind,
                    "darts_mode": bool(self._chaser.get_state().get("darts_mode", False)),
                    "cancelled_sweep": False,
                    "cancelled_effect": False,
                    "cancelled_preset": cancelled_preset_local,
                    "skipped_locked": [],
                    "errors": errors,
                }

            if spec.action == "audio":
                await self._run_yamaha_scene_action(spec, errors)
                await self._run_bartv_scene_action(spec, errors)
            if spec.action == "burst":
                loop_running = self._effects.get_state().get("mode") == "loop"
                cancelled_sweep = (
                    False
                    if loop_running
                    else await asyncio.to_thread(self._chaser.cancel, wait=True, timeout=5.0)
                )
                burst_res = await asyncio.to_thread(
                    self._effects.trigger_burst,
                    variant=chosen_variant or CELEBRATE_DEFAULT_VARIANT,
                    palette=chosen_palette or MATCH_NIGHT_DEFAULT_PALETTE,
                    source=source,
                )
                if not burst_res.get("accepted"):
                    reason = str(burst_res.get("reason") or "effect_busy")
                    return {
                        "ok": False,
                        "accepted": False,
                        "reason": reason,
                        "error": SKIP_MESSAGES.get(reason, f"Celebrate skipped: {reason}."),
                        "scene": spec.slug,
                        "label": spec.label,
                        "kind": spec.kind,
                        "variant": chosen_variant,
                        "palette": chosen_palette,
                        "darts_mode": bool(self._chaser.get_state().get("darts_mode", False)),
                        "cancelled_sweep": cancelled_sweep,
                        "cancelled_effect": False,
                        "cancelled_preset": None,
                        "skipped_locked": [],
                        "errors": {},
                    }
                with self._state_lock:
                    self._celebrate_variant = burst_res["variant"]
                    if palette is not None and str(palette).strip():
                        self._match_palette = burst_res["palette"]
                self._publish()
                return {
                    "ok": True,
                    "accepted": True,
                    "scene": spec.slug,
                    "label": spec.label,
                    "kind": spec.kind,
                    "variant": burst_res["variant"],
                    "palette": burst_res["palette"],
                    "queued_in_loop": bool(burst_res.get("queued_in_loop", False)),
                    "darts_mode": bool(self._chaser.get_state().get("darts_mode", False)),
                    "cancelled_sweep": cancelled_sweep,
                    "cancelled_effect": False,
                    "cancelled_preset": None,
                    "skipped_locked": [],
                    "errors": {},
                }

            if spec.action == "loop":
                was_loop = self._effects.get_state().get("mode") == "loop"
                with self._state_lock:
                    prev_scene = self._active_scene
                prev_darts = bool(self._chaser.get_state().get("darts_mode", False))
                cancelled_sweep = await asyncio.to_thread(self._chaser.cancel, wait=True, timeout=5.0)
                loop_res = await asyncio.to_thread(
                    self._effects.start_loop,
                    spec.loop_effect or spec.slug,
                    speed=chosen_speed,
                    source=source,
                    preserve_snapshot=True,
                )
                if not loop_res.get("accepted"):
                    reason = str(loop_res.get("reason") or "effect_busy")
                    return {
                        "ok": False,
                        "accepted": False,
                        "reason": reason,
                        "error": SKIP_MESSAGES.get(reason, f"Scene skipped: {reason}."),
                        "scene": spec.slug,
                        "label": spec.label,
                        "kind": spec.kind,
                        "speed": chosen_speed,
                        "darts_mode": prev_darts,
                        "cancelled_sweep": cancelled_sweep,
                        "cancelled_effect": False,
                        "cancelled_preset": None,
                        "skipped_locked": [],
                        "errors": {},
                    }
                await self._run_yamaha_scene_action(spec, errors)
                await self._run_bartv_scene_action(spec, errors)
                loop_tasks: list[tuple[str, Any]] = []
                if self._hw.pool_table_lights.enabled and spec.pool_table_brightness is not None:
                    loop_tasks.append((
                        "pool_table_lights",
                        asyncio.to_thread(
                            self._hw.pool_table_lights.set_white,
                            spec.pool_table_brightness,
                            spec.pool_table_temp,
                            on=True,
                        ),
                    ))
                if spec.plugs_on:
                    enabled_plugs = set(self._hw.plugs.slugs)
                    for p_slug in spec.plugs_on:
                        if p_slug in enabled_plugs:
                            loop_tasks.append((
                                f"plug:{p_slug}",
                                asyncio.to_thread(self._hw.plugs.set_power, p_slug, True),
                            ))
                if loop_tasks:
                    results = await asyncio.gather(*(t for _, t in loop_tasks), return_exceptions=True)
                    for (name, _), res in zip(loop_tasks, results):
                        if isinstance(res, Exception):
                            errors[name] = str(res)
                with self._state_lock:
                    if not was_loop:
                        self._pre_effect_scene = prev_scene
                        self._pre_effect_darts_mode = prev_darts
                    self._active_scene = spec.slug
                    self._last_scene_at = utc_now_iso()
                    self._last_scene_source = source
                    self._last_scene_errors = dict(errors)
                self._chaser.set_darts_mode(False)
                self._publish()
                return {
                    "ok": True,
                    "accepted": True,
                    "scene": spec.slug,
                    "label": spec.label,
                    "kind": spec.kind,
                    "speed": loop_res["speed"],
                    "updated": bool(loop_res.get("updated", False)),
                    "already_active": bool(loop_res.get("already_active", False)),
                    "darts_mode": False,
                    "cancelled_sweep": cancelled_sweep,
                    "cancelled_effect": was_loop and prev_scene != spec.slug,
                    "cancelled_preset": None,
                    "skipped_locked": [],
                    "errors": {},
                }

            if spec.action == "toggle_plug" and spec.toggle_plug:
                new_state = False
                if spec.toggle_plug in self._hw.plugs.slugs:
                    new_state, plug_err = await asyncio.to_thread(self._hw.plugs.toggle, spec.toggle_plug)
                    if plug_err:
                        errors["plugs"] = {spec.toggle_plug: str(plug_err)}
                else:
                    errors["plugs"] = {spec.toggle_plug: "Plug/relay is not enabled in config.yaml"}
                return {
                    "ok": not errors,
                    "accepted": True,
                    "scene": spec.slug,
                    "label": spec.label,
                    "kind": spec.kind,
                    "on": new_state,
                    "darts_mode": bool(self._chaser.get_state().get("darts_mode", False)),
                    "cancelled_sweep": False,
                    "cancelled_effect": False,
                    "cancelled_preset": None,
                    "skipped_locked": [],
                    "errors": errors,
                }

            # Static / off scenes stop any active loop or burst without restoring the old snapshot.
            cancelled_sweep = await asyncio.to_thread(self._chaser.cancel, wait=True, timeout=5.0)
            stop_res = await asyncio.to_thread(
                self._effects.stop,
                restore=False,
                drain=True,
                timeout=5.0,
                reason="replaced",
            )
            cancelled_effect = bool(stop_res.get("stopped"))
            if stop_res.get("timed_out"):
                return {
                    "ok": False,
                    "accepted": False,
                    "reason": "stop_timed_out",
                    "error": SKIP_MESSAGES["stop_timed_out"],
                    "scene": spec.slug,
                    "label": spec.label,
                    "kind": spec.kind,
                    "darts_mode": bool(self._chaser.get_state().get("darts_mode", False)),
                    "cancelled_sweep": cancelled_sweep,
                    "cancelled_effect": False,
                    "cancelled_preset": None,
                    "skipped_locked": [],
                    "errors": {},
                }

            if spec.action == "white":
                tasks: list[tuple[str, Any]] = []
                if self._hw.bar_lights.enabled:
                    tasks.append((
                        "bar_lights",
                        asyncio.to_thread(
                            self._hw.bar_lights.set_white,
                            spec.brightness,
                            spec.colour_temp,
                            turn_on=True,
                        ),
                    ))
                if self._hw.pool_table_lights.enabled and spec.pool_table_brightness is not None:
                    tasks.append((
                        "pool_table_lights",
                        asyncio.to_thread(
                            self._hw.pool_table_lights.set_white,
                            spec.pool_table_brightness,
                            spec.pool_table_temp,
                            on=True,
                        ),
                    ))
                enabled_plugs = set(self._hw.plugs.slugs)
                for p_slug in spec.plugs_on:
                    if p_slug in enabled_plugs:
                        tasks.append((f"plug:{p_slug}", asyncio.to_thread(self._hw.plugs.set_power, p_slug, True)))

                if tasks:
                    results = await asyncio.gather(*(coro for _, coro in tasks))
                    plug_errs: dict[str, str] = {}
                    for (tag, _), res in zip(tasks, results):
                        if tag == "bar_lights" and res:
                            errors["bar_lights"] = {str(k): str(v) for k, v in res.items()}
                        elif tag == "pool_table_lights" and res:
                            errors["pool_table_lights"] = {str(k): str(v) for k, v in res.items()}
                        elif tag.startswith("plug:") and res:
                            plug_errs[tag.split(":", 1)[1]] = str(res)
                    if plug_errs:
                        errors["plugs"] = plug_errs
            elif spec.action == "custom":
                tasks: list[tuple[str, Any]] = []
                if self._hw.bar_lights.enabled:
                    if spec.bar_mode == "off":
                        tasks.append(("bar_lights", asyncio.to_thread(self._hw.bar_lights.set_power, False)))
                    elif spec.bar_mode == "white":
                        tasks.append((
                            "bar_lights",
                            asyncio.to_thread(
                                self._hw.bar_lights.set_white,
                                spec.brightness,
                                spec.colour_temp,
                                turn_on=True,
                            ),
                        ))
                    elif spec.bar_mode == "colour":
                        colour_fn = getattr(self._hw.bar_lights, "set_colour", None) or getattr(self._hw.bar_lights, "set_hsv", None)
                        if colour_fn is not None:
                            tasks.append((
                                "bar_lights",
                                asyncio.to_thread(colour_fn, spec.bar_hue, spec.bar_sat, spec.bar_val, turn_on=True),
                            ))

                if self._hw.pool_table_lights.enabled:
                    if spec.pool_table_mode == "off":
                        tasks.append(("pool_table_lights", asyncio.to_thread(self._hw.pool_table_lights.set_power, False)))
                    elif spec.pool_table_mode == "white" and spec.pool_table_brightness is not None:
                        tasks.append((
                            "pool_table_lights",
                            asyncio.to_thread(
                                self._hw.pool_table_lights.set_white,
                                spec.pool_table_brightness,
                                spec.pool_table_temp,
                                on=True,
                            ),
                        ))

                enabled_plugs = set(self._hw.plugs.slugs)
                for p_slug in spec.plugs_on:
                    if p_slug in enabled_plugs:
                        tasks.append((f"plug:{p_slug}", asyncio.to_thread(self._hw.plugs.set_power, p_slug, True)))
                for p_slug in spec.plugs_off:
                    if p_slug in enabled_plugs:
                        tasks.append((f"plug:{p_slug}", asyncio.to_thread(self._hw.plugs.set_power, p_slug, False)))

                if tasks:
                    results = await asyncio.gather(*(coro for _, coro in tasks))
                    plug_errs: dict[str, str] = {}
                    for (tag, _), res in zip(tasks, results):
                        if tag == "bar_lights" and res:
                            errors["bar_lights"] = {str(k): str(v) for k, v in res.items()}
                        elif tag == "pool_table_lights" and res:
                            errors["pool_table_lights"] = {str(k): str(v) for k, v in res.items()}
                        elif tag.startswith("plug:") and res:
                            plug_errs[tag.split(":", 1)[1]] = str(res)
                    if plug_errs:
                        errors["plugs"] = plug_errs
                await self._run_extra_scene_actions(spec, errors)
            elif spec.action == "servery":
                if self._hw.bar_lights.enabled:
                    payloads = build_servery_payloads(
                        self._hw.bar_lights.slot_numbers,
                        self._hw.bar_lights.dp_map,
                        chosen_variant or SERVERY_DEFAULT_VARIANT,
                    )
                    bar_errs = await asyncio.to_thread(
                        self._hw.bar_lights.apply_raw_dps, payloads, nowait=False, publish=True
                    )
                    if bar_errs:
                        errors["bar_lights"] = {str(k): str(v) for k, v in bar_errs.items()}
                with self._state_lock:
                    self._servery_variant = chosen_variant or SERVERY_DEFAULT_VARIANT
            elif spec.action == "late_night":
                if self._hw.bar_lights.enabled:
                    payloads = build_late_night_payloads(
                        self._hw.bar_lights.slot_numbers,
                        self._hw.bar_lights.dp_map,
                        chosen_variant or LATE_NIGHT_DEFAULT_VARIANT,
                    )
                    bar_errs = await asyncio.to_thread(
                        self._hw.bar_lights.apply_raw_dps, payloads, nowait=False, publish=True
                    )
                    if bar_errs:
                        errors["bar_lights"] = {str(k): str(v) for k, v in bar_errs.items()}
                with self._state_lock:
                    self._late_night_variant = chosen_variant or LATE_NIGHT_DEFAULT_VARIANT
            elif spec.action == "match_night":
                pal_key = chosen_palette or MATCH_NIGHT_DEFAULT_PALETTE
                want_plugs = bool(
                    include_seasonal_plugs and MATCH_NIGHT_PALETTES[pal_key].get("supports_seasonal_plugs")
                )
                bar_task = None
                if self._hw.bar_lights.enabled:
                    payloads = build_match_night_payloads(
                        self._hw.bar_lights.slot_numbers,
                        self._hw.bar_lights.dp_map,
                        pal_key,
                    )
                    bar_task = asyncio.to_thread(
                        self._hw.bar_lights.apply_raw_dps, payloads, nowait=False, publish=True
                    )
                if bar_task is not None and want_plugs:
                    bar_errs, (seasonal_group, skipped_locked, plug_errs) = await asyncio.gather(
                        bar_task, asyncio.to_thread(self._turn_on_seasonal_plugs)
                    )
                    if bar_errs:
                        errors["bar_lights"] = {str(k): str(v) for k, v in bar_errs.items()}
                    errors.update(plug_errs)
                elif bar_task is not None:
                    bar_errs = await bar_task
                    if bar_errs:
                        errors["bar_lights"] = {str(k): str(v) for k, v in bar_errs.items()}
                elif want_plugs:
                    seasonal_group, skipped_locked, plug_errs = await asyncio.to_thread(
                        self._turn_on_seasonal_plugs
                    )
                    errors.update(plug_errs)
                with self._state_lock:
                    self._match_palette = pal_key
            elif spec.action == "party_off":
                CLOSING_TIME_URI = "spotify:track:1A5V1sxyCLpKJezp75tUXn"

                # Cancel any previous Party Off finisher task
                prev_po = getattr(self, "_party_off_task", None)
                if prev_po and not prev_po.done():
                    prev_po.cancel()

                # Stage 1: Bar downlights 1-7, BarLights 1-4, DartsLights, Pool Table bulbs 1-3, Kogan TV, Servery LED, Bar Fans (if on)
                po_tasks: list[tuple[str, Any]] = []
                if self._hw.bar_lights.enabled:
                    po_tasks.append(("bar_lights", asyncio.to_thread(self._hw.bar_lights.set_power, False)))

                enabled_plugs = set(self._hw.plugs.slugs)
                for p_slug in ("bar_lights_1", "bar_lights_2", "bar_lights_3", "bar_lights_4", "darts_lights"):
                    if p_slug in enabled_plugs:
                        po_tasks.append((f"plug:{p_slug}", asyncio.to_thread(self._hw.plugs.set_power, p_slug, False)))

                # Stage 2: Turn ON House Lights
                if "house_lights" in enabled_plugs:
                    po_tasks.append(("plug:house_lights", asyncio.to_thread(self._hw.plugs.set_power, "house_lights", True)))

                if getattr(self._hw, "bartv", None) is not None and getattr(self._hw.bartv, "enabled", True):
                    po_tasks.append(("bartv", self._hw.bartv.set_power(False)))
                if getattr(self._hw, "firetv", None) is not None and getattr(self._hw.firetv, "enabled", True):
                    po_tasks.append(("firetv", self._hw.firetv.sleep()))

                if getattr(self._hw, "broadlink", None) and self._hw.broadlink.enabled:
                    bl_state = self._hw.broadlink.get_state() if hasattr(self._hw.broadlink, "get_state") else {}
                    po_tasks.append(("undercounter_led", asyncio.to_thread(self._hw.broadlink.ensure_power, "undercounter_led", False)))
                    for fan_dev in ("bar_fan_left", "bar_fan_right", "bar_floor_fans"):
                        dev_st = bl_state.get(fan_dev) if isinstance(bl_state, dict) else None
                        if isinstance(dev_st, dict) and dev_st.get("power") is True:
                            po_tasks.append((fan_dev, asyncio.to_thread(self._hw.broadlink.ensure_power, fan_dev, False)))
                    # Ensure Fosi amp is on for Closing Time
                    po_tasks.append(("fosi_amp_on", asyncio.to_thread(self._hw.broadlink.ensure_power, "fosi_amp", True)))

                await asyncio.gather(*(coro for _, coro in po_tasks), return_exceptions=True)

                if self._hw.pool_table_lights.enabled:
                    await asyncio.sleep(0.4)
                    pt_res = await asyncio.to_thread(self._hw.pool_table_lights.set_power, False)
                    if pt_res:
                        await asyncio.sleep(0.6)
                        await asyncio.to_thread(self._hw.pool_table_lights.set_power, False)

                # Stage 3: Switch Zone 2 to Spotify & play Closing Time without impacting Main Zone
                if hasattr(self._hw, "yamaha") and hasattr(self._hw, "spotify") and self._hw.spotify.linked:
                    main_before: dict[str, Any] | None = None
                    try:
                        main_before = await self._hw.yamaha._yxc_get("main/getStatus")
                    except Exception:
                        main_before = None
                    try:
                        await self._hw.yamaha._yxc_get("system/setPartyMode?enable=false")
                    except Exception:
                        pass
                    try:
                        await self._hw.yamaha.set_power("zone2", True)
                        await self._hw.yamaha.set_input("zone2", "spotify")
                        await asyncio.sleep(1.5)
                        await self._hw.spotify.play_uri(CLOSING_TIME_URI, shuffle=False)
                    except Exception as exc:
                        logger.warning("Party Off Spotify play_uri failed: %r", exc)
                        errors["spotify"] = str(exc)
                    # Restore Main Zone if Yamaha woke or switched it
                    if main_before:
                        await asyncio.sleep(1.5)
                        try:
                            main_after = await self._hw.yamaha._yxc_get("main/getStatus")
                            if main_before.get("power") == "standby" and main_after.get("power") != "standby":
                                await self._hw.yamaha.set_power("main", False)
                            elif main_before.get("input") and main_after.get("input") != main_before.get("input"):
                                await self._hw.yamaha.set_input("main", main_before["input"])
                        except Exception:
                            pass

                # Stage 4: Background watcher using local Yamaha netusb/getPlayInfo (ZERO extra Spotify API calls)
                async def _party_off_finish() -> None:
                    try:
                        started = False
                        loop = asyncio.get_running_loop()
                        start_deadline = loop.time() + 20.0
                        deadline = loop.time() + 280.0  # 4m 40s hard fallback (song is 4:33)
                        await asyncio.sleep(5.0)
                        while loop.time() < deadline:
                            try:
                                info = await self._hw.yamaha.get_netusb_play_info()
                                track = (info.get("track") or "").lower()
                                playback = (info.get("playback") or "stop").lower()
                                if "closing time" in track and playback == "play":
                                    started = True
                                elif started and (playback != "play" or "closing time" not in track):
                                    break
                                elif not started and loop.time() >= start_deadline:
                                    logger.warning("Party Off: 'Closing Time' did not start within 20s — finishing scene.")
                                    break
                            except Exception:
                                pass
                            await asyncio.sleep(3.0)

                        # Turn off House Lights
                        if "house_lights" in set(self._hw.plugs.slugs):
                            await asyncio.to_thread(self._hw.plugs.set_power, "house_lights", False)
                        # Stop Spotify on Zone 2 without impacting Main Zone
                        if hasattr(self._hw, "yamaha"):
                            try:
                                await self._hw.yamaha._yxc_get("netusb/setPlayback?playback=stop")
                            except Exception:
                                pass
                            await self._hw.yamaha.set_power("zone2", False)
                        # Turn off Fosi amp
                        if getattr(self._hw, "broadlink", None) and self._hw.broadlink.enabled:
                            await asyncio.to_thread(self._hw.broadlink.ensure_power, "fosi_amp", False)
                    except asyncio.CancelledError:
                        pass
                    except Exception as exc:
                        logger.warning("Party Off Stage 4 finisher error: %r", exc)

                self._party_off_task = asyncio.create_task(_party_off_finish(), name="party_off_finisher")

            elif spec.action == "off":
                off_tasks: list[tuple[str, Any]] = []
                if self._hw.bar_lights.enabled:
                    off_tasks.append(("bar_lights", asyncio.to_thread(self._hw.bar_lights.set_power, False)))

                enabled_plugs = set(self._hw.plugs.slugs)
                for p_slug in ("bar_lights_1", "bar_lights_2", "bar_lights_3", "bar_lights_4", "darts_lights", "house_lights"):
                    if p_slug in enabled_plugs:
                        off_tasks.append((f"plug:{p_slug}", asyncio.to_thread(self._hw.plugs.set_power, p_slug, False)))

                off_results = await asyncio.gather(*(coro for _, coro in off_tasks))
                plug_res: dict[str, Any] = {}
                plug_errs: dict[str, str] = {}
                for (tag, _), res in zip(off_tasks, off_results):
                    if tag == "bar_lights" and res:
                        errors["bar_lights"] = {str(k): str(v) for k, v in res.items()}
                    elif tag == "pool_table_lights" and res:
                        await asyncio.sleep(0.6)
                        retry_res = await asyncio.to_thread(self._hw.pool_table_lights.set_power, False)
                        if retry_res:
                            errors["pool_table_lights"] = {str(k): str(v) for k, v in retry_res.items()}
                    elif tag.startswith("plug:") and res:
                        plug_errs[tag.split(":", 1)[1]] = str(res)
                if plug_errs:
                    errors["plugs"] = plug_errs
                skipped_locked = list(plug_res.get("skipped_locked", []))
                if plug_res.get("errors"):
                    errors["plugs"] = dict(plug_res["errors"])
                if self._hw.pool_table_lights.enabled:
                    await asyncio.sleep(0.4)
                    pt_res = await asyncio.to_thread(self._hw.pool_table_lights.set_power, False)
                    if pt_res:
                        await asyncio.sleep(0.6)
                        pt_res = await asyncio.to_thread(self._hw.pool_table_lights.set_power, False)
                        if pt_res:
                            errors["pool_table_lights"] = {str(k): str(v) for k, v in pt_res.items()}

                if include_aircon:
                    cancel_res = await self.cancel_ac_preset(reason="all_off")
                    if cancel_res["cancelled"]:
                        cancelled_preset = cancel_res["preset"]
                    if self._hw.aircon.enabled:
                        ac_err = await self._hw.aircon.apply_state(power=False)
                        if ac_err:
                            errors["aircon"] = ac_err

            await self._run_yamaha_scene_action(spec, errors)
            await self._run_bartv_scene_action(spec, errors)
            if spec.slug == "all_off" and getattr(self._hw, "broadlink", None) and self._hw.broadlink.enabled:
                try:
                    await asyncio.to_thread(self._hw.broadlink.ensure_power, "fosi_amp", False)
                except Exception as exc:
                    errors["fosi_amp"] = str(exc)
                try:
                    await asyncio.to_thread(self._hw.broadlink.send_command, "undercounter_led", "off")
                    import json as _json
                    from pathlib import Path as _Path
                    _sp = _Path(__file__).resolve().parent / "data" / "servery_light_state.json"
                    _sp.parent.mkdir(parents=True, exist_ok=True)
                    _sp.write_text(_json.dumps({"on": False}, indent=2) + "\n", encoding="utf-8")
                except Exception as exc:
                    errors["undercounter_led"] = str(exc)
            self._chaser.set_darts_mode(spec.darts_mode)
            with self._state_lock:
                self._pre_effect_scene = None
                self._pre_effect_darts_mode = False
                self._active_scene = spec.slug
                self._last_scene_at = utc_now_iso()
                self._last_scene_source = source
                self._last_scene_errors = dict(errors)

        state = self.get_state()
        self._hw.hub.publish("scenes", state)
        return {
            "ok": not errors,
            "scene": spec.slug,
            "label": spec.label,
            "kind": spec.kind,
            "variant": chosen_variant,
            "palette": chosen_palette,
            "seasonal_group": seasonal_group,
            "darts_mode": spec.darts_mode,
            "cancelled_sweep": cancelled_sweep,
            "cancelled_effect": cancelled_effect,
            "cancelled_preset": cancelled_preset,
            "skipped_locked": skipped_locked,
            "errors": errors,
        }

    def _detach_ac_task(self, reason: str) -> tuple[asyncio.Task[None] | None, str | None]:
        task = self._ac_task
        prev_slug = self._active_ac["slug"] if self._active_ac else None
        if task is None:
            return None, None
        self._ac_task = None
        self._ac_run_id = None
        self._active_ac = None
        self._last_preset_completed_at = utc_now_iso()
        self._last_preset_result = reason
        task.cancel()
        return task, prev_slug

    async def _ac_step_back_worker(
        self,
        run_id: object,
        slug: str,
        duration_s: float,
        step_kwargs: dict[str, Any],
    ) -> None:
        try:
            await asyncio.sleep(duration_s)
            if self._ac_run_id is not run_id:
                return

            ac_state = self._hw.aircon.get_state()
            if ac_state.get("online") and not ac_state.get("on"):
                self._ac_task = None
                self._ac_run_id = None
                self._active_ac = None
                self._last_preset_completed_at = utc_now_iso()
                self._last_preset_result = "skipped_ac_off"
                self._publish()
                self._emit_event("ac.preset_skipped", slug, "reason=ac_off")
                logger.info("Skipped A/C preset '%s' step-back because unit is already off.", slug)
                return

            err = await self._hw.aircon.apply_state(**step_kwargs)
            if self._ac_run_id is not run_id:
                return

            self._ac_task = None
            self._ac_run_id = None
            self._active_ac = None
            self._last_preset_completed_at = utc_now_iso()
            if err:
                self._last_preset_result = f"step_back_failed: {err}"
                logger.warning("A/C preset '%s' step-back failed: %s", slug, err)
                self._emit_event("ac.preset_failed", slug, err)
            else:
                self._last_preset_result = "stepped_back"
                detail = " ".join(f"{k}={v}" for k, v in step_kwargs.items())
                logger.info("A/C preset '%s' stepped back (%s).", slug, detail)
                self._emit_event("ac.preset_step_back", slug, detail)
            self._publish()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Unexpected error in A/C preset '%s' step-back task", slug)
            if self._ac_run_id is run_id:
                self._ac_task = None
                self._ac_run_id = None
                self._active_ac = None
                self._last_preset_completed_at = utc_now_iso()
                self._last_preset_result = f"error: {type(exc).__name__}"
                self._publish()
                self._emit_event("ac.preset_failed", slug, type(exc).__name__)

    async def start_ac_preset(
        self,
        slug: str,
        *,
        duration_minutes: int | float | None = None,
        source: str = "manual",
    ) -> dict[str, Any]:
        """Apply a configured A/C preset and start its timed step-back countdown."""
        clean = str(slug or "").strip().lower()
        spec = self._presets.get(clean)
        if spec is None:
            raise ValueError(f"Unknown A/C preset {slug!r}; allowed: {list(self._presets)}.")

        raw_duration = spec.get("duration_minutes") if duration_minutes is None else duration_minutes
        duration_s = 0.0
        if raw_duration is not None:
            duration_s = max(0.05, _validate_duration_minutes(raw_duration) * 60.0)

        if not self._hw.aircon.enabled:
            return {"ok": False, "preset": clean, "error": "A/C driver is disabled."}

        label = str(spec.get("label") or clean)
        start_kwargs: dict[str, Any] = {"power": True}
        for key in ("mode", "setpoint", "fan_speed", "power_saving", "vertical_vane", "horizontal_vane"):
            if spec.get(key) is not None:
                start_kwargs[key] = spec[key]

        if spec.get("power_off_on_end"):
            step_kwargs: dict[str, Any] = {"power": False}
        else:
            step_kwargs = {}
            for src_key, dst_key in (
                ("step_back_mode", "mode"),
                ("step_back_setpoint", "setpoint"),
                ("step_back_fan_speed", "fan_speed"),
            ):
                if spec.get(src_key) is not None:
                    step_kwargs[dst_key] = spec[src_key]

        async with self._ac_op_lock:
            old_task, _ = self._detach_ac_task("replaced")
            if old_task is not None:
                try:
                    await old_task
                except asyncio.CancelledError:
                    pass

            err = await self._hw.aircon.apply_state(**start_kwargs)
            now_dt = datetime.now(timezone.utc).replace(microsecond=0)
            self._last_preset = clean
            self._last_preset_at = now_dt.isoformat()

            if err:
                self._last_preset_completed_at = now_dt.isoformat()
                self._last_preset_result = f"start_failed: {err}"
                self._publish()
                return {"ok": False, "preset": clean, "label": label, "error": err}

            scheduled = bool(step_kwargs and duration_s > 0)
            ends_at: str | None = None
            if scheduled:
                run_id = object()
                ends_dt = now_dt + timedelta(seconds=round(duration_s))
                ends_at = ends_dt.isoformat()
                self._ac_run_id = run_id
                self._active_ac = {
                    "slug": clean,
                    "label": label,
                    "source": source,
                    "started_at": now_dt.isoformat(),
                    "ends_at": ends_at,
                    "ends_mono": time.monotonic() + duration_s,
                    "duration_seconds": round(duration_s, 2),
                    "step_back": step_kwargs,
                }
                self._last_preset_completed_at = None
                self._last_preset_result = "active"
                self._ac_task = asyncio.create_task(
                    self._ac_step_back_worker(run_id, clean, duration_s, step_kwargs),
                    name=f"ac-preset-{clean}",
                )
            else:
                self._last_preset_completed_at = now_dt.isoformat()
                self._last_preset_result = "applied"

        self._publish()
        return {
            "ok": True,
            "preset": clean,
            "label": label,
            "scheduled": scheduled,
            "ends_at": ends_at,
            "step_back": step_kwargs if scheduled else {},
        }

    async def cancel_ac_preset(self, *, reason: str = "cancelled") -> dict[str, Any]:
        """Cancel the running A/C step-back timer without changing the unit's current state."""
        async with self._ac_op_lock:
            task, prev_slug = self._detach_ac_task(reason)
            if task is not None:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        if task is not None:
            self._publish()
        return {"cancelled": task is not None, "preset": prev_slug}

    async def stop(self) -> None:
        """Stop any running bar effect and pending A/C countdown cleanly during shutdown."""
        await self.stop_effect(restore=False, drain=False, timeout=5.0, reason="shutdown")
        await self.cancel_ac_preset(reason="shutdown")
