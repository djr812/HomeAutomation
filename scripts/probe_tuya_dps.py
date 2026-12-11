#!/usr/bin/env python3
"""Query live Data Points (DPs) for every online device in ~/ha/devices.json.

Close Smart Life / Freshin / Kogan phone apps before running (Tuya devices allow
only one active local TCP socket at a time). Secret local_key values are NEVER
printed or written to ~/ha/data/tuya_dps.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import tinytuya

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEVICES = PROJECT_ROOT / "devices.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "tuya_dps.json"

ERROR_HINTS = {
    "901": "Network unreachable or timeout — check wall power, static IP, and close phone apps.",
    "902": "Socket reset or unexpected reply — retry once; ensure no phone app holds the socket.",
    "904": "Unexpected payload — double-check protocol version (e.g. 3.3 vs 3.4 vs 3.5).",
    "905": "Device unreachable — likely powered off, boxed spare, or wrong IP.",
    "914": "Key or protocol version check failed — verify local_key wasn't rotated by a reset.",
}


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


def summarize_hints(dps: dict) -> list[str]:
    keys = {str(k) for k in dps.keys()}
    hints: list[str] = []
    if "20" in keys and ("21" in keys or "24" in keys):
        hints.append("Looks like a Type B Tuya bulb (DP 20=switch, 21=mode, 22=bright, 23=temp, 24=HSV).")
        if "25" in keys:
            hints.append("DP 25 present (onboard scene data slot).")
        if "27" in keys:
            hints.append("DP 27 present (music-mode stream slot).")
    elif "1" in keys:
        hints.append("Looks like a smart plug / switch (or Type A bulb) with primary relay on DP 1.")
        if {"18", "19"} & keys:
            hints.append("Energy monitoring DPs detected (typically 18=current, 19=power, 20=voltage).")
    if "38" in keys:
        hints.append(f"DP 38 (common power-on recovery) = {dps.get('38')!r}.")
    return hints


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Dump live DP status for devices listed in devices.json."
    )
    parser.add_argument(
        "--devices",
        type=Path,
        default=DEFAULT_DEVICES,
        help=f"Path to TinyTuya devices.json (default: {DEFAULT_DEVICES}).",
    )
    parser.add_argument("--id", dest="dev_id", help="Probe only this exact device ID.")
    parser.add_argument("--name", help="Probe only devices whose name contains this text.")
    parser.add_argument(
        "--deep",
        action="store_true",
        help="Also run detect_available_dps() to test unadvertised DP slots (slower).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="Per-device TCP timeout in seconds (default: 5.0).",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Output JSON path (default: {DEFAULT_OUTPUT}).",
    )
    args = parser.parse_args()

    if not args.devices.exists():
        print(f"No file found at {args.devices}.")
        print("Pair your devices and export local keys first with:")
        print("  python -m tinytuya wizard")
        return 1

    devices = load_devices(args.devices)
    if args.dev_id:
        devices = [d for d in devices if d.get("id") == args.dev_id]
    if args.name:
        needle = args.name.lower()
        devices = [d for d in devices if needle in str(d.get("name", "")).lower()]

    if not devices:
        print("No matching devices found in devices.json.")
        return 1

    print(f"Probing {len(devices)} device(s) (close vendor phone apps if a device times out)...\n")
    report: list[dict] = []

    for entry in devices:
        name = str(entry.get("name") or "Unnamed")
        dev_id = str(entry.get("id") or "")
        ip = str(entry.get("ip") or "")
        key = str(entry.get("key") or "")
        category = str(entry.get("category") or "-")
        raw_ver = entry.get("version") or "3.3"

        record = {
            "name": name,
            "id": dev_id,
            "ip": ip,
            "category": category,
            "version": raw_ver,
            "has_key": bool(key),
            "status": None,
            "detected_dps": None,
            "hints": [],
        }

        if not dev_id or not ip or not key:
            missing = [f for f, v in (("id", dev_id), ("ip", ip), ("key", key)) if not v]
            print(f"[SKIP] {name} ({dev_id or 'no-id'}) — missing: {', '.join(missing)}")
            record["status"] = {"skipped": f"missing {', '.join(missing)}"}
            report.append(record)
            continue

        try:
            version = float(raw_ver)
        except (TypeError, ValueError):
            version = 3.3

        print(f"--- {name} | ip={ip} | ver={version} | cat={category} | id={dev_id} ---")
        dev = tinytuya.Device(dev_id, address=ip, local_key=key, version=version)
        dev.set_socketTimeout(args.timeout)
        dev.set_socketRetryLimit(2)

        status = dev.status()
        record["status"] = status

        if isinstance(status, dict) and "dps" in status:
            dps = status["dps"]
            print("  DPS:", json.dumps(dps, sort_keys=True))
            hints = summarize_hints(dps)
            record["hints"] = hints
            for hint in hints:
                print(f"  * {hint}")

            if args.deep:
                detected = dev.detect_available_dps()
                detected_keys = sorted(detected.keys(), key=lambda x: int(x) if str(x).isdigit() else 999)
                record["detected_dps"] = detected_keys
                print(f"  Detected DP indices: {detected_keys}")
        else:
            err_code = str(status.get("Err", "")) if isinstance(status, dict) else ""
            print(f"  ERROR: {status}")
            if err_code in ERROR_HINTS:
                print(f"  Hint: {ERROR_HINTS[err_code]}")

        print()
        report.append(record)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "probed_at_utc": datetime.now(timezone.utc).isoformat(),
        "deep_scan": args.deep,
        "count": len(report),
        "devices": report,
    }
    args.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"Sanitized DP report saved to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
