#!/usr/bin/env python3
"""Scan the local LAN for broadcasting Tuya-compatible devices.

Safe to run before obtaining local keys (listens on UDP 6666, 6667, and 7000).
Saves sanitized output (never including local_key) to ~/ha/data/tuya_scan.json.
"""

from __future__ import annotations

import argparse
import inspect
import ipaddress
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import tinytuya

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "tuya_scan.json"
REDACTED_KEYS = {"key", "local_key"}


def ip_sort_key(ip_str: str) -> tuple[int, str]:
    try:
        return (0, f"{int(ipaddress.IPv4Address(ip_str)):010d}")
    except ValueError:
        return (1, ip_str)


def sanitize_record(record: dict) -> dict:
    return {k: v for k, v in record.items() if k not in REDACTED_KEYS}


def run_scan(seconds: int, force: bool, poll: bool, verbose: bool) -> dict:
    sig = inspect.signature(tinytuya.deviceScan)
    kwargs = {
        "verbose": verbose,
        "maxretry": seconds,
        "color": False,
        "poll": poll,
        "forcescan": force,
    }
    if "poll_configured" in sig.parameters:
        kwargs["poll_configured"] = poll
    return tinytuya.deviceScan(**kwargs) or {}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Discover Tuya devices broadcasting on the local network."
    )
    parser.add_argument(
        "-t",
        "--seconds",
        type=int,
        default=20,
        help="How many seconds/cycles to listen for broadcasts (default: 20).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Also actively probe IPs on the detected local subnet for quiet devices.",
    )
    parser.add_argument(
        "--poll",
        action="store_true",
        help="Also poll TCP status for devices already listed in devices.json.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show raw TinyTuya scan progress lines.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Output JSON path (default: {DEFAULT_OUTPUT}).",
    )
    args = parser.parse_args()

    mode = "force-scan + broadcast" if args.force else "passive broadcast"
    print(f"Scanning for Tuya devices ({mode}, ~{args.seconds}s)...")
    print("Note: Only powered-on devices already joined to this Wi-Fi subnet will reply.\n")

    try:
        raw_results = run_scan(args.seconds, args.force, args.poll, args.verbose)
    except OSError as exc:
        print(f"ERROR: Could not open UDP discovery ports (6666/6667/7000): {exc}")
        print("Check if another process is using them:")
        print("  ss -ulpn | grep -E '6666|6667|7000'")
        return 1

    cleaned: list[dict] = []
    for key_ip, info in raw_results.items():
        if not isinstance(info, dict):
            continue
        item = sanitize_record(info)
        item.setdefault("ip", key_ip)
        cleaned.append(item)

    cleaned.sort(key=lambda d: ip_sort_key(str(d.get("ip", ""))))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "scanned_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "count": len(cleaned),
        "devices": cleaned,
    }
    args.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    if not cleaned:
        print("No Tuya devices detected.")
        print("\nCommon reasons:")
        print("  1. Devices have not been paired to 2.4 GHz Wi-Fi yet (factory-new).")
        print("  2. Wall switch is turned OFF (turn on once; avoid rapid 3x flicks).")
        print("  3. Devices are on a different subnet/VLAN or AP client isolation is on.")
        print("  4. Newer firmware stays quiet between broadcasts — retry with:")
        print("       python scripts/scan_tuya.py --seconds 40 --force")
        print("     or run TinyTuya's built-in scanner against your subnet directly:")
        print("       python -m tinytuya scan -force 10.1.1.0/24")
        print(f"\nEmpty report saved to {args.output}")
        return 0

    header = f"{'IP':<16} {'VER':<6} {'DEVICE ID':<24} {'PRODUCT ID':<18} {'ORIGIN':<11} NAME"
    print(header)
    print("-" * len(header))
    for dev in cleaned:
        ip = str(dev.get("ip", "?"))
        ver = str(dev.get("version", "?"))
        dev_id = str(dev.get("gwId") or dev.get("id") or "?")
        prod_id = str(dev.get("productKey") or dev.get("product_id") or "-")
        origin = str(dev.get("origin") or "broadcast")
        name = str(dev.get("name") or "-")
        print(f"{ip:<16} {ver:<6} {dev_id:<24} {prod_id:<18} {origin:<11} {name}")

    print(f"\nFound {len(cleaned)} device(s). Sanitized report saved to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
