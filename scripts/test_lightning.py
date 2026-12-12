#!/usr/bin/env python3
"""Run a live Lightning Chaser sweep across the mapped bar downlights (1-7).

Reads bulb layout, Data Point IDs, and sweep profile timing from ~/ha/config.yaml
and matches secret local_key values from ~/ha/devices.json (never printed).

Close the Tuya phone app before running so each bulb's single local TCP socket is
available. Leave the bar wall switch ON; bulbs that are off in software will be
briefly woken for the sweep and switched back off afterward.

Examples:
  python scripts/test_lightning.py --profile all --loop --nowait          # Demo loop until Ctrl+C
  python scripts/test_lightning.py --profile mid --loop --pause 3 --nowait
  python scripts/test_lightning.py --profile close --loop --bg-v 80 --nowait
  python scripts/test_lightning.py --profile all --nowait                 # Single pass of all 3
  python scripts/test_lightning.py --reverse                              # Sweep 7 -> 1 instead
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from pathlib import Path
from typing import Any

import tinytuya
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = PROJECT_ROOT / "config.yaml"

# 3-globe comet tails as (hue 0-360, saturation 0-1000, value 10-1000)
# Order: [lead spark, mid trail, fade tail]
COMET_PALETTES: dict[str, list[tuple[int, int, int]]] = {
    "far": [(220, 700, 750), (226, 900, 500), (230, 1000, 250)],
    "mid": [(205, 100, 1000), (200, 750, 700), (228, 1000, 300)],
    "close": [(205, 50, 1000), (200, 750, 750), (228, 1000, 350)],
}
DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "far": {"step_ms": 280, "bounce": False},
    "mid": {"step_ms": 200, "bounce": False},
    "close": {"step_ms": 160, "bounce": True},
}
BACKDROP_HUE = 228
BACKDROP_SAT = 1000


def _handle_stop_signal(signum: int, _frame: Any) -> None:
    """Convert SIGTERM/SIGHUP into KeyboardInterrupt so bulbs still restore."""
    raise KeyboardInterrupt()


def encode_hsv(hue: int, sat: int, val: int) -> str:
    """Encode HSV into Tuya Type B 12-character hex format (HHHHSSSSVVVV)."""
    h_clamped = max(0, min(360, int(hue)))
    s_clamped = max(0, min(1000, int(sat)))
    v_clamped = max(10, min(1000, int(val)))
    return f"{h_clamped:04x}{s_clamped:04x}{v_clamped:04x}"


def load_local_keys(devices_path: Path) -> dict[str, str]:
    raw = json.loads(devices_path.read_text(encoding="utf-8"))
    entries = raw if isinstance(raw, list) else raw.get("devices", [])
    keys: dict[str, str] = {}
    for item in entries:
        dev_id = item.get("id")
        key = item.get("key")
        if dev_id and key:
            keys[str(dev_id)] = str(key)
    return keys


def connect_and_snapshot(
    bulb_cfg: dict[str, Any], local_key: str, timeout: float
) -> tuple[tinytuya.Device | None, dict[str, Any] | None, str | None]:
    """Open a persistent TCP socket (performing the v3.5 handshake) and save DPs."""
    dev = tinytuya.Device(
        str(bulb_cfg["dev_id"]),
        address=str(bulb_cfg["ip"]),
        local_key=local_key,
        version=float(bulb_cfg.get("version", 3.5)),
        persist=True,
    )
    dev.set_socketPersistent(True)
    dev.set_socketTimeout(timeout)
    dev.set_socketRetryLimit(1)

    status = dev.status()
    if isinstance(status, dict) and "dps" in status:
        return dev, dict(status["dps"]), None

    if hasattr(dev, "close"):
        dev.close()
    return None, None, str(status)


def send_dps(dev: tinytuya.Device, payload: dict[str, Any], nowait: bool) -> str | None:
    try:
        reply = dev.set_multiple_values(payload, nowait=nowait)
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    if not nowait and isinstance(reply, dict) and "Err" in reply:
        return f"Err {reply.get('Err')}: {reply.get('Error', reply)}"
    return None


def drain_socket(dev: tinytuya.Device, restore_timeout: float, max_reads: int = 100) -> None:
    """Clear queued ACK bytes left behind by --nowait sends, then restore timeout."""
    if not hasattr(dev, "receive"):
        return
    dev.set_socketTimeout(0.05)
    try:
        for _ in range(max_reads):
            try:
                if not dev.receive():
                    break
            except Exception:
                break
    finally:
        dev.set_socketTimeout(restore_timeout)


def drain_all(
    pool: ThreadPoolExecutor,
    devices: list[tinytuya.Device | None],
    restore_timeout: float,
    max_reads: int = 100,
) -> float:
    """Drain all connected bulb sockets in parallel and return elapsed seconds."""
    t0 = time.monotonic()
    futures = [
        pool.submit(drain_socket, dev, restore_timeout, max_reads)
        for dev in devices
        if dev is not None
    ]
    if not futures:
        return 0.0
    try:
        for fut in as_completed(futures):
            fut.result()
    except KeyboardInterrupt:
        wait(futures, timeout=1.0)
        raise
    return time.monotonic() - t0


def build_restore_payload(orig_dps: dict[str, Any], dp_map: dict[str, str]) -> dict[str, Any]:
    """Build a minimal restore payload that avoids white/colour mode conflicts."""
    dp_sw = dp_map["switch"]
    dp_mode = dp_map["mode"]
    dp_bright = dp_map["brightness"]
    dp_temp = dp_map["colour_temp"]
    dp_hsv = dp_map["colour_hsv"]
    dp_scene = dp_map["scene"]

    if orig_dps.get(dp_sw) is False:
        return {dp_sw: False}

    mode = orig_dps.get(dp_mode, "white")
    payload: dict[str, Any] = {dp_sw: True, dp_mode: mode}
    if mode == "white":
        if dp_bright in orig_dps:
            payload[dp_bright] = orig_dps[dp_bright]
        if dp_temp in orig_dps:
            payload[dp_temp] = orig_dps[dp_temp]
    elif mode == "colour":
        if dp_hsv in orig_dps:
            payload[dp_hsv] = orig_dps[dp_hsv]
    elif mode == "scene" and dp_scene in orig_dps:
        payload[dp_scene] = orig_dps[dp_scene]
    return payload


def build_frames(
    count: int,
    online_mask: list[bool],
    bounce: bool,
    reverse: bool,
    palette_hex: list[str],
    bg_hex: str,
) -> list[tuple[list[str], str]]:
    """Precompute each frame's target HSV hex array and a compact terminal map."""
    path = list(range(count))
    if reverse:
        path.reverse()
    if bounce and count > 1:
        path = path + path[-2::-1]

    symbols = ("L", "M", "t")
    tail_len = len(palette_hex)
    frames: list[tuple[list[str], str]] = []

    for step in range(len(path) + tail_len):
        frame = [bg_hex] * count
        marks = ["." if ok else "x" for ok in online_mask]
        # Write tail first so the brighter lead spark stays on top during a bounce.
        for offset in range(tail_len - 1, -1, -1):
            pos = step - offset
            if 0 <= pos < len(path):
                idx = path[pos]
                frame[idx] = palette_hex[offset]
                if online_mask[idx]:
                    marks[idx] = symbols[offset]
        frames.append((frame, " ".join(marks)))

    return frames


def run_dispatch(
    pool: ThreadPoolExecutor,
    devices: list[tinytuya.Device | None],
    names: list[str],
    updates: dict[int, dict[str, Any]],
    nowait: bool,
) -> tuple[float, list[str]]:
    if not updates:
        return 0.0, []
    t0 = time.monotonic()
    future_map = {
        pool.submit(send_dps, devices[idx], payload, nowait): names[idx]
        for idx, payload in updates.items()
        if devices[idx] is not None
    }
    errors: list[str] = []
    try:
        for fut in as_completed(future_map):
            err = fut.result()
            if err:
                errors.append(f"{future_map[fut]} ({err})")
    except KeyboardInterrupt:
        wait(future_map, timeout=2.5)
        raise
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    return elapsed_ms, errors


def run_sweep(
    pool: ThreadPoolExecutor,
    devices: list[tinytuya.Device | None],
    names: list[str],
    last_sent: list[str | None],
    dp_hsv: str,
    profile_name: str,
    step_ms: int,
    bounce: bool,
    reverse: bool,
    bg_hex: str,
    nowait: bool,
) -> None:
    palette_hsv = COMET_PALETTES[profile_name]
    palette_hex = [encode_hsv(h, s, v) for h, s, v in palette_hsv]
    online_mask = [dev is not None for dev in devices]
    frames = build_frames(len(devices), online_mask, bounce, reverse, palette_hex, bg_hex)

    direction = "7 -> 1" if reverse else "1 -> 7"
    if bounce:
        direction += " -> 7" if reverse else " -> 1"
    mode_tag = "nowait" if nowait else "ack"
    print(f"\nSweep: {profile_name} | {direction} | step={step_ms} ms | mode={mode_tag} | frames={len(frames)}")

    step_s = step_ms / 1000.0
    timings: list[float] = []
    overruns = 0
    sweep_start = time.monotonic()
    next_tick = sweep_start

    for frame_num, (frame, visual) in enumerate(frames, start=1):
        updates: dict[int, dict[str, Any]] = {}
        for idx, target_hex in enumerate(frame):
            if devices[idx] is not None and last_sent[idx] != target_hex:
                updates[idx] = {dp_hsv: target_hex}

        elapsed_ms, errors = run_dispatch(pool, devices, names, updates, nowait)
        for idx in updates:
            last_sent[idx] = frame[idx]
        if updates:
            timings.append(elapsed_ms)
            if elapsed_ms > step_ms:
                overruns += 1

        err_note = f"  WARN: {'; '.join(errors)}" if errors else ""
        print(
            f"  [{frame_num:02d}/{len(frames):02d}]  {visual}   "
            f"({len(updates)} sent in {elapsed_ms:5.1f} ms){err_note}"
        )

        if frame_num < len(frames):
            next_tick += step_s
            remaining = next_tick - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            else:
                # Reset cadence anchor instead of bursting frames back-to-back.
                next_tick = time.monotonic()

    total_s = time.monotonic() - sweep_start
    if timings:
        avg_ms = sum(timings) / len(timings)
        max_ms = max(timings)
        print(
            f"Done in {total_s:.2f} s  "
            f"(dispatch avg {avg_ms:.1f} ms, max {max_ms:.1f} ms, overruns: {overruns})"
        )


def main() -> int:
    signal.signal(signal.SIGTERM, _handle_stop_signal)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _handle_stop_signal)

    parser = argparse.ArgumentParser(
        description="Test the Lightning Chaser sweep across mapped bar downlights 1-7."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"Path to HA config.yaml (default: {DEFAULT_CONFIG}).",
    )
    parser.add_argument(
        "--profile",
        choices=("far", "mid", "close", "all"),
        default="mid",
        help="Sweep profile to run (default: mid).",
    )
    parser.add_argument(
        "--step-ms",
        type=int,
        help="Override milliseconds per animation step (e.g. 150 or 250).",
    )
    parser.add_argument(
        "--bg-v",
        type=int,
        default=40,
        help="Dark storm-blue backdrop brightness 10-1000 during sweep (default: 40).",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="Passes to play; use 0 (or --loop) to repeat until Ctrl+C (default: 1).",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Repeat continuously until Ctrl+C, then restore original bulb states.",
    )
    parser.add_argument(
        "--pause",
        type=float,
        default=1.5,
        help="Seconds to pause between sweeps; keep under 30 s so sockets stay awake (default: 1.5).",
    )
    parser.add_argument(
        "--reverse",
        action="store_true",
        help="Start from Bar 7 and sweep toward Bar 1.",
    )
    parser.add_argument(
        "--nowait",
        action="store_true",
        help="Send animation frames without waiting for bulb TCP replies.",
    )
    parser.add_argument(
        "--only-when-on",
        action="store_true",
        help="Exit without sweeping if every reachable bar bulb is currently OFF.",
    )
    args = parser.parse_args()

    if not args.config.exists():
        print(f"ERROR: Config file not found: {args.config}")
        return 1

    cfg = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    bar_cfg = cfg.get("bar_lights", {})
    bulbs_cfg = sorted(bar_cfg.get("bulbs", []), key=lambda b: int(b["slot"]))
    if not bulbs_cfg:
        print("ERROR: No bulbs listed under bar_lights.bulbs in config.yaml.")
        return 1

    devices_rel = cfg.get("app", {}).get("devices_json", "devices.json")
    devices_path = Path(devices_rel)
    if not devices_path.is_absolute():
        devices_path = args.config.parent / devices_path
    if not devices_path.exists():
        print(f"ERROR: TinyTuya key file not found: {devices_path}")
        return 1

    keys = load_local_keys(devices_path)
    dp_map = {k: str(v) for k, v in bar_cfg.get("dps", {}).items()}
    base_timeout = float(bar_cfg.get("socket_timeout_seconds", 5.0))
    frame_timeout = min(2.0, base_timeout)
    cfg_profiles = bar_cfg.get("lightning_chaser", {}).get("profiles", {})

    names = [str(b.get("name") or f"Bar {b['slot']}") for b in bulbs_cfg]
    devices: list[tinytuya.Device | None] = [None] * len(bulbs_cfg)
    snapshots: list[dict[str, Any] | None] = [None] * len(bulbs_cfg)
    last_sent: list[str | None] = [None] * len(bulbs_cfg)
    bg_hex = encode_hsv(BACKDROP_HUE, BACKDROP_SAT, args.bg_v)
    primed = False

    print(f"Connecting to {len(bulbs_cfg)} bar bulbs in parallel (keep Tuya phone app closed)...")
    pool = ThreadPoolExecutor(max_workers=len(bulbs_cfg))
    try:
        t0 = time.monotonic()
        futures = {}
        for idx, b in enumerate(bulbs_cfg):
            key = keys.get(str(b["dev_id"]))
            if not key:
                print(f"  [SKIP] {names[idx]} — missing local_key in {devices_path.name}")
                continue
            futures[pool.submit(connect_and_snapshot, b, key, base_timeout)] = idx

        for fut in as_completed(futures):
            idx = futures[fut]
            dev, snap, err = fut.result()
            if dev is not None and snap is not None:
                devices[idx] = dev
                snapshots[idx] = snap
            else:
                print(f"  [OFFLINE] {names[idx]} ({bulbs_cfg[idx]['ip']}) — {err}")

        online_indices = [i for i, d in enumerate(devices) if d is not None]
        print(
            f"Connected {len(online_indices)}/{len(bulbs_cfg)} bulbs "
            f"in {(time.monotonic() - t0) * 1000.0:.0f} ms."
        )
        if not online_indices:
            print("No reachable bulbs — check wall switch and ensure the Tuya app is closed.")
            return 1

        dp_sw = dp_map["switch"]
        if args.only_when_on and not any(snapshots[i].get(dp_sw) is True for i in online_indices if snapshots[i]):
            print("All reachable bar bulbs are currently OFF (--only-when-on active). Skipping sweep.")
            return 0

        # Prime every connected bulb into dim HSV colour mode once to avoid flicker mid-sweep.
        prime_payload = {
            dp_map["switch"]: True,
            dp_map["mode"]: "colour",
            dp_map["colour_hsv"]: bg_hex,
        }
        prime_ms, prime_errs = run_dispatch(
            pool,
            devices,
            names,
            {i: prime_payload for i in online_indices},
            nowait=False,
        )
        primed = True
        for i in online_indices:
            last_sent[i] = bg_hex
            dev = devices[i]
            if dev is not None:
                dev.set_socketTimeout(frame_timeout)
                if hasattr(dev, "set_sendRetryLimit"):
                    dev.set_sendRetryLimit(0)
        print(f"Primed into dark storm-blue HSV mode (bg_v={args.bg_v}) in {prime_ms:.0f} ms.")
        if prime_errs:
            print(f"  Prime warnings: {'; '.join(prime_errs)}")
        time.sleep(0.25)

        chosen = ["far", "mid", "close"] if args.profile == "all" else [args.profile]
        infinite = args.loop or args.repeat <= 0
        max_passes = None if infinite else args.repeat
        pause_s = max(0.0, args.pause)

        if infinite:
            print("\nLoop mode active — sockets stay open. Press Ctrl+C anytime to stop and restore.")

        pass_num = 0
        while max_passes is None or pass_num < max_passes:
            pass_num += 1
            if infinite or (max_passes is not None and max_passes > 1):
                tag = f"Pass {pass_num}" if infinite else f"Pass {pass_num}/{max_passes}"
                print(f"\n=== {tag} (Ctrl+C to stop & restore) ===")

            for idx_in_pass, prof_name in enumerate(chosen):
                merged = {**DEFAULT_PROFILES[prof_name], **cfg_profiles.get(prof_name, {})}
                step_ms = args.step_ms if args.step_ms is not None else int(merged["step_ms"])
                bounce = bool(merged["bounce"])
                run_sweep(
                    pool=pool,
                    devices=devices,
                    names=names,
                    last_sent=last_sent,
                    dp_hsv=dp_map["colour_hsv"],
                    profile_name=prof_name,
                    step_ms=max(50, step_ms),
                    bounce=bounce,
                    reverse=args.reverse,
                    bg_hex=bg_hex,
                    nowait=args.nowait,
                )

                is_last = (
                    (not infinite)
                    and (pass_num == max_passes)
                    and (idx_in_pass == len(chosen) - 1)
                )
                if not is_last:
                    drained_s = 0.0
                    if args.nowait:
                        # Clear queued ACKs between sweeps so long loops never fill TCP buffers.
                        drained_s = drain_all(pool, devices, restore_timeout=frame_timeout)
                    wait_s = pause_s - drained_s
                    if wait_s > 0:
                        time.sleep(wait_s)

        return 0
    except KeyboardInterrupt:
        print("\nStopped — restoring original bulb states...")
        return 130
    finally:
        try:
            if primed:
                if args.nowait:
                    drain_all(pool, devices, restore_timeout=base_timeout, max_reads=200)
                restore_updates: dict[int, dict[str, Any]] = {}
                for idx, dev in enumerate(devices):
                    snap = snapshots[idx]
                    if dev is None or snap is None:
                        continue
                    dev.set_socketTimeout(base_timeout)
                    dev.set_socketRetryLimit(1)
                    if hasattr(dev, "set_sendRetryLimit"):
                        dev.set_sendRetryLimit(1)
                    restore_updates[idx] = build_restore_payload(snap, dp_map)

                restore_ms, restore_errs = run_dispatch(
                    pool, devices, names, restore_updates, nowait=False
                )
                print(f"Restored {len(restore_updates)} bulb(s) in {restore_ms:.0f} ms.")
                if restore_errs:
                    print(f"  Restore warnings: {'; '.join(restore_errs)}")
        finally:
            for dev in devices:
                if dev is not None and hasattr(dev, "close"):
                    try:
                        dev.close()
                    except Exception:
                        pass
            pool.shutdown(wait=True)


if __name__ == "__main__":
    sys.exit(main())
