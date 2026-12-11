#!/usr/bin/env python3
"""Discover and inspect ECHONET Lite devices (such as Mitsubishi Electric A/C).

Read-only script — never sends power, mode, or temperature write commands.
Saves output to ~/ha/data/ac_probe.json (git-ignored).

Examples:
  python scripts/probe_ac.py --discover
  python scripts/probe_ac.py --ip 10.1.1.50
  python scripts/probe_ac.py --ip 10.1.1.50 --watch
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pychonet import ECHONETAPIClient, Factory
from pychonet.lib.udpserver import UDPServer

try:
    from pychonet.lib.const import ENL_GETMAP, ENL_SETMAP, ENL_STATMAP
except ImportError:
    ENL_GETMAP, ENL_SETMAP, ENL_STATMAP = 0x9F, 0x9E, 0x9D

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "ac_probe.json"

# Standard Home Air Conditioner (0x01 / 0x30) read-only EPC codes used if getmap is empty.
FALLBACK_HVAC_EPCS = [0x80, 0xA0, 0xA1, 0xA3, 0xA4, 0xA5, 0xB0, 0xB3, 0xBB, 0xBE]

CLASS_LABELS = {
    (0x01, 0x30): "Home Air Conditioner",
    (0x01, 0x35): "Air Cleaner",
    (0x02, 0x72): "Electric Water Heater",
    (0x02, 0x79): "Solar Power Generation",
    (0x02, 0x7D): "Storage Battery",
    (0x02, 0x87): "Distribution Panel Meter",
    (0x02, 0x88): "Smart Electric Energy Meter",
    (0x02, 0x90): "General Lighting",
}


def check_udp_port_available(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))


def format_epcs(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple, set)):
        return []
    ints: list[int] = []
    for val in values:
        try:
            ints.append(int(val))
        except (TypeError, ValueError):
            continue
    return [f"0x{code:02X}" for code in sorted(set(ints))]


def json_safe(obj: Any) -> Any:
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, (bytes, bytearray)):
        return obj.hex()
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, set):
        return [json_safe(v) for v in sorted(obj, key=str)]
    return repr(obj)


async def start_udp(udp: UDPServer, port: int) -> None:
    loop = asyncio.get_running_loop()
    result = udp.run("0.0.0.0", port, loop=loop)
    if inspect.isawaitable(result):
        await result
    else:
        await asyncio.sleep(0.3)


async def stop_udp(udp: UDPServer) -> None:
    try:
        for attr in ("close", "stop"):
            fn = getattr(udp, attr, None)
            if callable(fn):
                res = fn()
                if inspect.isawaitable(res):
                    await res
                return
        sock = getattr(udp, "_sock", None)
        if sock is not None and hasattr(sock, "close"):
            sock.close()
    except Exception:
        pass


async def probe_instance(
    server: ECHONETAPIClient, host: str, eojgc: int, eojcc: int, eojci: int
) -> tuple[Any, dict, bool]:
    errors: list[str] = []

    try:
        await server.getAllPropertyMaps(host, eojgc, eojcc, eojci)
    except Exception as exc:
        errors.append(f"getAllPropertyMaps: {exc}")

    if hasattr(server, "getIdentificationInformation"):
        try:
            await server.getIdentificationInformation(host, eojgc, eojcc, eojci)
        except Exception as exc:
            errors.append(f"getIdentificationInformation: {exc}")

    instances = server._state.get(host, {}).get("instances", {})
    meta = instances.get(eojgc, {}).get(eojcc, {}).get(eojci, {})

    raw_getmap = meta.get(ENL_GETMAP) or meta.get("getmap") or []
    raw_setmap = meta.get(ENL_SETMAP) or meta.get("setmap") or []
    raw_ntfmap = meta.get(ENL_STATMAP) or meta.get("ntfmap") or []

    has_getmap = bool(raw_getmap)
    device = Factory(host, server, eojgc, eojcc, eojci)

    state: Any = None
    try:
        if has_getmap:
            state = await device.update()
        else:
            state = await device.update(FALLBACK_HVAC_EPCS)
    except Exception as exc:
        errors.append(f"update: {exc}")

    vendor_epcs = sorted(
        {
            f"0x{int(code):02X}"
            for code in (*raw_getmap, *raw_setmap)
            if isinstance(code, int) and code >= 0xF0
        }
    )

    label = CLASS_LABELS.get((eojgc, eojcc), f"ECHONET Class 0x{eojgc:02X}/0x{eojcc:02X}")
    summary = {
        "host": host,
        "eojgc": eojgc,
        "eojcc": eojcc,
        "eojci": eojci,
        "eoj_hex": f"{eojgc:02X}{eojcc:02X}{eojci:02X}",
        "label": label,
        "python_class": type(device).__name__,
        "uid": json_safe(meta.get("uid") or meta.get(0x83)),
        "manufacturer": json_safe(meta.get("manufacturer") or meta.get(0x8A)),
        "getmap": format_epcs(raw_getmap),
        "setmap": format_epcs(raw_setmap),
        "ntfmap": format_epcs(raw_ntfmap),
        "vendor_epcs_0xF0_plus": vendor_epcs,
        "state": json_safe(state),
        "errors": errors,
    }
    return device, summary, has_getmap


async def watch_device(device: Any, has_getmap: bool, interval: float, label: str) -> None:
    print(f"\nWatching {label} every {interval:.1f}s (read-only). Press buttons on the")
    print("SG17B remote to see exact fan speed and vane values. Press Ctrl+C to stop.\n")

    previous: dict[str, Any] = {}
    while True:
        try:
            current = await (device.update() if has_getmap else device.update(FALLBACK_HVAC_EPCS))
        except Exception as exc:
            now = datetime.now().strftime("%H:%M:%S")
            print(f"[{now}] Poll error: {exc}")
            await asyncio.sleep(interval)
            continue

        if isinstance(current, dict):
            now = datetime.now().strftime("%H:%M:%S")
            if not previous:
                print(f"[{now}] Baseline captured ({len(current)} fields).")
                previous = dict(current)
            else:
                all_keys = sorted(set(previous) | set(current), key=str)
                for key in all_keys:
                    old_val = previous.get(key)
                    new_val = current.get(key)
                    if old_val != new_val:
                        print(f"[{now}] {key}: {old_val!r}  ->  {new_val!r}")
                previous = dict(current)

        await asyncio.sleep(interval)


async def async_main(args: argparse.Namespace) -> int:
    try:
        check_udp_port_available(args.port)
    except OSError as exc:
        print(f"ERROR: Cannot bind UDP port {args.port}: {exc}")
        print(f"Check if another service is listening: ss -ulpn | grep {args.port}")
        return 1

    udp = UDPServer()
    await start_udp(udp, args.port)

    try:
        server = ECHONETAPIClient(server=udp)
        if hasattr(server, "configure"):
            server.configure(
                message_timeout=max(10, int(args.timeout * 10)),
                debug=args.debug,
            )

        if args.ip:
            mode = f"unicast ({args.ip})"
            print(f"Probing ECHONET Lite host {args.ip} on UDP port {args.port}...")
            await server.discover(args.ip)
            deadline = asyncio.get_running_loop().time() + args.timeout
            while asyncio.get_running_loop().time() < deadline:
                if server._state.get(args.ip, {}).get("instances"):
                    break
                await asyncio.sleep(0.4)
            hosts = [args.ip] if server._state.get(args.ip, {}).get("instances") else []
        else:
            mode = "multicast (224.0.23.0)"
            print(f"Sending ECHONET Lite multicast discovery on UDP port {args.port} ({args.timeout:.0f}s)...")
            await server.discover()
            await asyncio.sleep(args.timeout)
            hosts = sorted(
                h for h, data in server._state.items() if isinstance(data, dict) and data.get("instances")
            )

        summaries: list[dict] = []
        watch_target: tuple[Any, bool, str] | None = None

        for host in hosts:
            instances = server._state[host].get("instances", {})
            for eojgc, classes in instances.items():
                for eojcc, units in classes.items():
                    for eojci in units:
                        gc, cc, ci = int(eojgc), int(eojcc), int(eojci)
                        device, summary, has_getmap = await probe_instance(server, host, gc, cc, ci)
                        summaries.append(summary)
                        if (gc, cc) == (0x01, 0x30) or watch_target is None:
                            watch_target = (device, has_getmap, f"{summary['label']} @ {host}")

        args.output.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "probed_at_utc": datetime.now(timezone.utc).isoformat(),
            "mode": mode,
            "udp_port": args.port,
            "count": len(summaries),
            "instances": summaries,
        }
        args.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

        if not summaries:
            print("\nNo ECHONET Lite devices responded.")
            if not args.ip:
                print("Tip: Wi-Fi APs often drop multicast traffic. Once the A/C is joined")
                print("to Wi-Fi with 'Edit Unit -> ECHONET Lite' enabled, retry directly:")
                print("  python scripts/probe_ac.py --ip 10.1.1.XX")
            else:
                print(f"Verify {args.ip} is reachable (ping -c 2 {args.ip}), ECHONET Lite is")
                print("enabled in Mitsubishi Wi-Fi Control, and UDP 3610 is allowed on LAN.")
            print(f"\nEmpty report saved to {args.output}")
            return 0

        for item in summaries:
            print("\n" + "=" * 68)
            print(f"{item['label']} ({item['python_class']})  @  {item['host']}  [EOJ {item['eoj_hex']}]")
            if item["manufacturer"]:
                print(f"Manufacturer : {item['manufacturer']}")
            if item["uid"]:
                print(f"UID          : {item['uid']}")
            print(f"Readable EPCs ({len(item['getmap'])}): {', '.join(item['getmap']) or 'none'}")
            print(f"Writable EPCs ({len(item['setmap'])}): {', '.join(item['setmap']) or 'none'}")
            print(f"Notify   EPCs ({len(item['ntfmap'])}): {', '.join(item['ntfmap']) or 'none'}")
            if item["vendor_epcs_0xF0_plus"]:
                print(f"Vendor   EPCs (0xF0+): {', '.join(item['vendor_epcs_0xF0_plus'])}")
            print("\nCurrent state:")
            print(json.dumps(item["state"], indent=2))
            if item["errors"]:
                print("\nNon-fatal probe notes:")
                for err in item["errors"]:
                    print(f"  - {err}")

        print(f"\nFull report saved to {args.output}")

        if args.watch:
            if not args.ip:
                print("\nPass --ip 10.1.1.XX with --watch to target a single unit.")
                return 0
            if watch_target is not None:
                await watch_device(*watch_target, interval=args.interval)

        return 0
    finally:
        await stop_udp(udp)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Discover and inspect ECHONET Lite appliances on UDP port 3610."
    )
    parser.add_argument(
        "--ip",
        help="Target a specific static IP directly (recommended over multicast).",
    )
    parser.add_argument(
        "--discover",
        action="store_true",
        help="Send a LAN multicast discovery request (default when --ip is omitted).",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="Continuously print changed properties while testing the handheld remote.",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="Polling interval in seconds for --watch mode (default: 2.0).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=6.0,
        help="Discovery/request timeout in seconds (default: 6.0).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=3610,
        help="Local UDP port for ECHONET Lite (default: 3610).",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose pychonet protocol logging.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Output JSON path (default: {DEFAULT_OUTPUT}).",
    )
    args = parser.parse_args()

    try:
        return asyncio.run(async_main(args))
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
