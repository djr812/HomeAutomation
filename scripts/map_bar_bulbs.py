#!/usr/bin/env python3
"""Interactively blink-map the 7 Freshin bar downlights to slots 1-7.

Layout convention:
  1-4 : longer main leg of the L-shaped bar
  5-7 : shorter return leg

Writes a key-free YAML snippet to ~/ha/data/bar_bulbs_snippet.yaml (git-ignored).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import tinytuya

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEVICES = PROJECT_ROOT / "devices.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "bar_bulbs_snippet.yaml"
RESTORE_DPS = {"1", "2", "3", "4", "5", "20", "21", "22", "23", "24"}


def load_devices(path: Path) -> list[dict]:
    if hasattr(tinytuya, "load_devicefile"):
        loaded = tinytuya.load_devicefile(str(path))
        if loaded:
            return loaded
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        return raw.get("devices", [])
    return []


def flash_cyan(bulb: tinytuya.BulbDevice) -> None:
    bulb.turn_on()
    for r, g, b in ((0, 220, 255), (0, 30, 90), (0, 220, 255)):
        bulb.set_colour(r, g, b)
        time.sleep(0.5)


def restore_bulb(bulb: tinytuya.BulbDevice, orig_dps: dict) -> None:
    if not orig_dps:
        return
    if orig_dps.get("20") is False:
        bulb.set_value("20", False)
        return
    if "20" not in orig_dps and orig_dps.get("1") is False:
        bulb.set_value("1", False)
        return
    subset = {k: v for k, v in orig_dps.items() if str(k) in RESTORE_DPS}
    if subset:
        bulb.set_multiple_values(subset)


def choose_candidates(devices: list[dict]) -> list[dict]:
    print("Available online-configured devices:\n")
    for idx, dev in enumerate(devices, start=1):
        print(
            f"  {idx:>2}. {dev.get('name', 'Unnamed'):<24} "
            f"ip={dev.get('ip', '?'):<15} cat={dev.get('category', '-'):<6} id={dev.get('id', '?')}"
        )
    print("\nEnter comma-separated numbers to test (e.g. 1,2,3,4,5,6,7), or 'all':")
    choice = input("> ").strip().lower()
    if choice in ("", "all"):
        return devices

    selected: list[dict] = []
    for part in choice.split(","):
        part = part.strip()
        if part.isdigit():
            pos = int(part)
            if 1 <= pos <= len(devices):
                selected.append(devices[pos - 1])
    return selected


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Flash each Tuya bulb cyan to map physical bar slots 1-7."
    )
    parser.add_argument(
        "--devices",
        type=Path,
        default=DEFAULT_DEVICES,
        help=f"Path to TinyTuya devices.json (default: {DEFAULT_DEVICES}).",
    )
    parser.add_argument(
        "--filter",
        help="Only include devices whose name or category matches this text (e.g. 'bar' or 'dj').",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Output YAML snippet path (default: {DEFAULT_OUTPUT}).",
    )
    args = parser.parse_args()

    if not args.devices.exists():
        print(f"No file found at {args.devices}. Run 'python -m tinytuya wizard' first.")
        return 1

    ready = [
        d for d in load_devices(args.devices) if d.get("id") and d.get("ip") and d.get("key")
    ]
    if args.filter:
        needle = args.filter.lower()
        ready = [
            d
            for d in ready
            if needle in str(d.get("name", "")).lower()
            or needle in str(d.get("category", "")).lower()
        ]
    if not ready:
        print("No usable devices (with id, ip, and key) matched.")
        return 1

    candidates = ready if args.filter else choose_candidates(ready)
    if not candidates:
        print("No devices selected.")
        return 0

    print("\nMapping slots: 1-4 = longer main leg, 5-7 = shorter return leg.")
    print("Keep vendor phone apps closed so sockets stay free.\n")

    mapped: dict[int, dict] = {}
    stop_early = False

    for dev in candidates:
        if stop_early:
            break
        name = str(dev.get("name") or "Unnamed")
        dev_id = str(dev["id"])
        ip = str(dev["ip"])
        key = str(dev["key"])
        try:
            version = float(dev.get("version") or 3.3)
        except (TypeError, ValueError):
            version = 3.3

        print(f"Connecting to {name} ({ip}, v{version})...")
        bulb = tinytuya.BulbDevice(dev_id, address=ip, local_key=key, version=version, persist=False)
        bulb.set_socketTimeout(5.0)
        bulb.set_socketRetryLimit(2)

        status = bulb.status()
        if not isinstance(status, dict) or "dps" not in status:
            print(f"  Skipping — could not read bulb status: {status}\n")
            continue

        orig_dps = dict(status["dps"])
        try:
            print("  Flashing bright CYAN...")
            flash_cyan(bulb)

            while True:
                ans = input("  Slot [1-7], 'r' repeat flash, 's' skip, 'q' quit: ").strip().lower()
                if ans == "r":
                    flash_cyan(bulb)
                elif ans == "s":
                    print("  Skipped.\n")
                    break
                elif ans == "q":
                    stop_early = True
                    break
                elif ans in {"1", "2", "3", "4", "5", "6", "7"}:
                    slot = int(ans)
                    if slot in mapped:
                        confirm = input(
                            f"  Slot {slot} is already assigned to {mapped[slot]['ip']}. Overwrite? [y/N]: "
                        ).strip().lower()
                        if confirm != "y":
                            continue
                    mapped[slot] = {"slot": slot, "dev_id": dev_id, "ip": ip, "version": version}
                    print(f"  Saved as Bar {slot}.\n")
                    break
                else:
                    print("  Enter a number 1 to 7, or r / s / q.")
        finally:
            restore_bulb(bulb, orig_dps)

    if not mapped:
        print("No bulbs were mapped.")
        return 0

    lines = ["  bulbs:"]
    for slot in sorted(mapped):
        entry = mapped[slot]
        lines.append(
            f'    - {{ slot: {slot}, name: "Bar {slot}", '
            f'dev_id: "{entry["dev_id"]}", ip: "{entry["ip"]}", version: {entry["version"]} }}'
        )
    snippet = "\n".join(lines) + "\n"

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(snippet, encoding="utf-8")

    print("\nMapped YAML snippet (paste under bar_lights: in config.yaml):\n")
    print(snippet)
    print(f"Also saved to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
