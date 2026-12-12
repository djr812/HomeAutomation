"""Bar/home scene runner and timed A/C preset scheduler for HA."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import math
import time
from typing import Any, Callable

from drivers.base import utc_now_iso
from drivers.manager import HardwareManager
from effects import LightningChaser

logger = logging.getLogger("ha.scenes")
MAX_PRESET_MINUTES = 720.0


@dataclass(frozen=True)
class SceneSpec:
    slug: str
    label: str
    description: str
    action: str  # "white" or "off"
    brightness: int = 0
    colour_temp: int = 0
    darts_mode: bool = False
    supports_include_aircon: bool = False


DEFAULT_SCENES: tuple[SceneSpec, ...] = (
    SceneSpec(
        slug="bar_on",
        label="Bar On",
        description="Bright warm-neutral white across all bar downlights.",
        action="white",
        brightness=900,
        colour_temp=450,
    ),
    SceneSpec(
        slug="darts",
        label="Darts",
        description="Full crisp lighting with automated lightning sweeps muted.",
        action="white",
        brightness=1000,
        colour_temp=650,
        darts_mode=True,
    ),
    SceneSpec(
        slug="warm_chill",
        label="Warm Chill",
        description="Relaxed warm ambient glow across the bar.",
        action="white",
        brightness=450,
        colour_temp=220,
    ),
    SceneSpec(
        slug="movie_dim",
        label="Movie / Dim",
        description="Low warm bar glow for watching TV or films.",
        action="white",
        brightness=140,
        colour_temp=120,
    ),
    SceneSpec(
        slug="all_off",
        label="All Off",
        description="Turn off bar downlights and unlocked smart plugs (A/C optional).",
        action="off",
        supports_include_aircon=True,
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


class SceneEngine:
    """Executes lighting scenes cleanly and manages timed A/C step-back presets."""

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
        self._scenes = {spec.slug: spec for spec in DEFAULT_SCENES}
        self._presets: dict[str, dict[str, Any]] = {
            str(slug): dict(spec)
            for slug, spec in (hw.aircon.presets or {}).items()
            if isinstance(spec, dict)
        }

        self._scene_lock = asyncio.Lock()
        self._active_scene: str | None = None
        self._last_scene_at: str | None = None
        self._last_scene_source: str | None = None
        self._last_scene_errors: dict[str, Any] = {}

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
        changed = self._active_scene is not None
        self._active_scene = None
        if clear_darts:
            self._chaser.set_darts_mode(False)
        if changed:
            self._publish()

    def get_state(self) -> dict[str, Any]:
        """Return a JSON-safe snapshot of scenes, A/C presets, and any active countdown."""
        active_ac_out: dict[str, Any] | None = None
        if self._active_ac is not None:
            remaining = max(0, int(math.ceil(self._active_ac["ends_mono"] - time.monotonic())))
            active_ac_out = {
                "slug": self._active_ac["slug"],
                "label": self._active_ac["label"],
                "source": self._active_ac["source"],
                "started_at": self._active_ac["started_at"],
                "ends_at": self._active_ac["ends_at"],
                "duration_seconds": self._active_ac["duration_seconds"],
                "remaining_seconds": remaining,
                "step_back": dict(self._active_ac["step_back"]),
            }

        return {
            "active_scene": self._active_scene,
            "darts_mode": bool(self._chaser.get_state().get("darts_mode", False)),
            "last_scene_at": self._last_scene_at,
            "last_scene_source": self._last_scene_source,
            "last_scene_errors": dict(self._last_scene_errors),
            "scenes": [
                {
                    "slug": s.slug,
                    "label": s.label,
                    "description": s.description,
                    "darts_mode": s.darts_mode,
                    "supports_include_aircon": s.supports_include_aircon,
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

    async def activate_scene(
        self,
        slug: str,
        *,
        source: str = "manual",
        include_aircon: bool = False,
    ) -> dict[str, Any]:
        """Run a named scene after cancelling any overlapping lightning sweep."""
        clean = str(slug or "").strip().lower()
        spec = self._scenes.get(clean)
        if spec is None:
            raise ValueError(f"Unknown scene {slug!r}; allowed: {list(self._scenes)}.")

        errors: dict[str, Any] = {}
        skipped_locked: list[str] = []
        cancelled_preset: str | None = None

        async with self._scene_lock:
            cancelled_sweep = await asyncio.to_thread(self._chaser.cancel, wait=True, timeout=5.0)

            if spec.action == "white":
                if self._hw.bar_lights.enabled:
                    bar_errs = await asyncio.to_thread(
                        self._hw.bar_lights.set_white,
                        spec.brightness,
                        spec.colour_temp,
                        turn_on=True,
                    )
                    if bar_errs:
                        errors["bar_lights"] = {str(k): v for k, v in bar_errs.items()}
            elif spec.action == "off":
                bar_task = (
                    asyncio.to_thread(self._hw.bar_lights.set_power, False)
                    if self._hw.bar_lights.enabled
                    else None
                )
                plug_task = asyncio.to_thread(self._hw.plugs.all_off)
                if bar_task is not None:
                    bar_errs, plug_res = await asyncio.gather(bar_task, plug_task)
                    if bar_errs:
                        errors["bar_lights"] = {str(k): v for k, v in bar_errs.items()}
                else:
                    plug_res = await plug_task

                skipped_locked = list(plug_res.get("skipped_locked", []))
                if plug_res.get("errors"):
                    errors["plugs"] = dict(plug_res["errors"])

                if include_aircon:
                    cancel_res = await self.cancel_ac_preset(reason="all_off")
                    if cancel_res["cancelled"]:
                        cancelled_preset = cancel_res["preset"]
                    if self._hw.aircon.enabled:
                        ac_err = await self._hw.aircon.apply_state(power=False)
                        if ac_err:
                            errors["aircon"] = ac_err

            self._chaser.set_darts_mode(spec.darts_mode)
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
            "darts_mode": spec.darts_mode,
            "cancelled_sweep": cancelled_sweep,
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
        """Cancel any pending A/C countdown cleanly during server shutdown."""
        await self.cancel_ac_preset(reason="shutdown")
