#!/usr/bin/env python3
"""Discover and inspect ECHONET Lite devices (such as Mitsubishi Electric A/C).

Read-only script — never sends power, mode, or temperature write commands.
Splits property reads into small UDP batches (default: 8 EPCs per packet) and
falls back to single-EPC reads if a batch fails. Saves output to
~/ha/data/ac_probe.json (git-ignored).

Examples:
  python scripts/probe_ac.py --discover
  python scripts/probe_ac.py --ip 10.1.1.164
  python scripts/probe_ac.py --ip 10.1.1.164 --watch
  python scripts/probe_ac.py --ip 10.1.1.164 --batch-size 4 --all-epcs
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

# Static identity and map EPCs already collected before polling live state.
META_EPCS = {0x82, 0x83, 0x8A, 0x9D, 0x9E, 0x9F}

# Standard Home Air Conditioner (0x01 / 0x30) live EPCs used for --watch or fallback.
WATCH_HVAC_EPCS = [0x80, 0x8F, 0xA0, 0xA1, 0xA3, 0xA4, 0xA5, 0xB0, 0xB3, 0xBB, 0xBE]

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


def parse_epc_ints(values: Any) -> list[int]:
    if not isinstance(values, (list, tuple, set)):
        return []
    ints: list[int] = []
    for val in values:
        try:
            ints.append(int(val))
        except (TypeError, ValueError):
            continue
    return sorted(set(ints))


def format_epcs(values: Any) -> list[str]:
    return [f"0x{code:02X}" for code in parse_epc_ints(values)]


def make_chunks(epcs: list[int], batch_size: int) -> list[list[int]]:
    size = max(1, batch_size)
    chunks = [epcs[i : i + size] for i in range(0, len(epcs), size)]
    # Avoid a 1-item final chunk when possible so pychonet consistently returns dicts.
    if len(chunks) >= 2 and len(chunks[-1]) == 1 and len(chunks[-2]) > 2:
        chunks[-1].insert(0, chunks[-2].pop())
    return chunks


def get_instance_meta(
    server: ECHONETAPIClient, host: str, eojgc: int, eojcc: int, eojci: int
) -> dict[Any, Any]:
    return (
        server._state.get(host, {})
        .get("instances", {})
        .get(eojgc, {})
        .get(eojcc, {})
        .get(eojci, {})
    )


def read_raw_hex(meta: dict[Any, Any], epcs: list[int]) -> dict[str, str]:
    raw: dict[str, str] = {}
    for epc in epcs:
        val = meta.get(epc)
        if isinstance(val, (bytes, bytearray)):
            raw[f"0x{epc:02X}"] = val.hex()
    return raw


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


async def fetch_chunk(device: Any, chunk: list[int]) -> tuple[dict[str, Any], str | None]:
    try:
        res = await device.update(chunk)
    except Exception as exc:
        return {}, f"{type(exc).__name__}: {exc}"

    if isinstance(res, dict):
        return {str(k): v for k, v in res.items()}, None
    if len(chunk) == 1 and res not in (None, False):
        return {f"0x{chunk[0]:02X}": res}, None
    if res is None or res is False:
        return {}, f"empty response ({res!r})"
    label = ",".join(f"0x{code:02X}" for code in chunk)
    return {label: res}, None


async def fetch_epcs_batched(
    device: Any, epcs: list[int], batch_size: int, delay: float = 0.15
) -> tuple[dict[str, Any], list[str]]:
    combined: dict[str, Any] = {}
    errors: list[str] = []
    chunks = make_chunks(epcs, batch_size)

    for idx, chunk in enumerate(chunks):
        data, err = await fetch_chunk(device, chunk)
        if err is None:
            combined.update(data)
        elif len(chunk) > 1:
            codes = ", ".join(f"0x{c:02X}" for c in chunk)
            errors.append(f"batch [{codes}] failed ({err}); retried individually")
            for epc in chunk:
                single_data, single_err = await fetch_chunk(device, [epc])
                if single_err is None:
                    combined.update(single_data)
                else:
                    errors.append(f"EPC 0x{epc:02X}: {single_err}")
                await asyncio.sleep(delay)
        else:
            errors.append(f"EPC 0x{chunk[0]:02X}: {err}")

        if idx < len(chunks) - 1:
            await asyncio.sleep(delay)

    return combined, errors


async def probe_instance(
    server: ECHONETAPIClient,
    host: str,
    eojgc: int,
    eojcc: int,
    eojci: int,
    batch_size: int,
    all_epcs: bool,
) -> tuple[Any, dict[str, Any], list[int]]:
    errors: list[str] = []

    try:
        await server.getAllPropertyMaps(host, eojgc, eojcc, eojci)
    except Exception as exc:
        errors.append(f"getAllPropertyMaps: {type(exc).__name__}: {exc}")

    if hasattr(server, "getIdentificationInformation"):
        try:
            await server.getIdentificationInformation(host, eojgc, eojcc, eojci)
        except Exception as exc:
            errors.append(f"getIdentificationInformation: {type(exc).__name__}: {exc}")

    meta = get_instance_meta(server, host, eojgc, eojcc, eojci)
    readable_epcs = parse_epc_ints(meta.get(ENL_GETMAP) or meta.get("getmap") or [])
    writable_epcs = parse_epc_ints(meta.get(ENL_SETMAP) or meta.get("setmap") or [])
    notify_epcs = parse_epc_ints(meta.get(ENL_STATMAP) or meta.get("ntfmap") or [])

    if readable_epcs:
        poll_epcs = readable_epcs if all_epcs else [c for c in readable_epcs if c not in META_EPCS]
        watch_epcs = [c for c in WATCH_HVAC_EPCS if c in readable_epcs] or poll_epcs
    else:
        poll_epcs = list(WATCH_HVAC_EPCS)
        watch_epcs = list(WATCH_HVAC_EPCS)

    device = Factory(host, server, eojgc, eojcc, eojci)
    state, poll_errors = await fetch_epcs_batched(device, poll_epcs, batch_size)
    errors.extend(poll_errors)

    meta = get_instance_meta(server, host, eojgc, eojcc, eojci)
    raw_hex = read_raw_hex(meta, poll_epcs)

    vendor_epcs = sorted(
        {f"0x{code:02X}" for code in (*readable_epcs, *writable_epcs) if code >= 0xF0}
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
        "batch_size": batch_size,
        "polled_epcs": format_epcs(poll_epcs),
        "getmap": format_epcs(readable_epcs),
        "setmap": format_epcs(writable_epcs),
        "ntfmap": format_epcs(notify_epcs),
        "vendor_epcs_0xF0_plus": vendor_epcs,
        "state": json_safe(state),
        "raw_epc_hex": raw_hex,
        "errors": errors,
    }
    return device, summary, watch_epcs


async def watch_device(
    server: ECHONETAPIClient,
    host: str,
    eojgc: int,
    eojcc: int,
    eojci: int,
    device: Any,
    watch_epcs: list[int],
    batch_size: int,
    interval: float,
    label: str,
) -> None:
    epc_text = ", ".join(f"0x{c:02X}" for c in watch_epcs)
    print(f"\nWatching {label} every {interval:.1f}s (read-only, batch size {batch_size}).")
    print(f"Monitored EPCs: {epc_text}")
    print("Press buttons on the SG17B remote (pause 3-4 s each). Press Ctrl+C to stop.\n")

    previous: dict[str, Any] = {}
    while True:
        current, poll_errors = await fetch_epcs_batched(device, watch_epcs, batch_size)
        now = datetime.now().strftime("%H:%M:%S")
        if poll_errors and not current:
            print(f"[{now}] Poll error: {'; '.join(poll_errors)}")
            await asyncio.sleep(interval)
            continue

        meta = get_instance_meta(server, host, eojgc, eojcc, eojci)
        snapshot: dict[str, Any] = dict(current)
        for epc_hex, byte_hex in read_raw_hex(meta, watch_epcs).items():
            snapshot[f"raw_{epc_hex}"] = byte_hex

        if not previous:
            print(f"[{now}] Baseline captured ({len(current)} decoded fields).")
            previous = snapshot
        else:
            all_keys = sorted(set(previous) | set(snapshot), key=str)
            for key in all_keys:
                old_val = previous.get(key)
                new_val = snapshot.get(key)
                if old_val != new_val:
                    print(f"[{now}] {key}: {old_val!r}  ->  {new_val!r}")
            previous = snapshot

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
            print(f"Probing ECHONET Lite host {args.ip} on UDP port {args.port} (batch size {args.batch_size})...")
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

        summaries: list[dict[str, Any]] = []
        watch_target: tuple[str, int, int, int, Any, list[int], str] | None = None

        for host in hosts:
            instances = server._state[host].get("instances", {})
            for eojgc, classes in instances.items():
                for eojcc, units in classes.items():
                    for eojci in units:
                        gc, cc, ci = int(eojgc), int(eojcc), int(eojci)
                        device, summary, watch_epcs = await probe_instance(
                            server, host, gc, cc, ci, args.batch_size, args.all_epcs
                        )
                        summaries.append(summary)
                        if (gc, cc) == (0x01, 0x30) or watch_target is None:
                            watch_target = (
                                host,
                                gc,
                                cc,
                                ci,
                                device,
                                watch_epcs,
                                f"{summary['label']} @ {host}",
                            )

        args.output.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "probed_at_utc": datetime.now(timezone.utc).isoformat(),
            "mode": mode,
            "udp_port": args.port,
            "batch_size": args.batch_size,
            "count": len(summaries),
            "instances": summaries,
        }
        args.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

        if not summaries:
            print("\nNo ECHONET Lite devices responded.")
            if not args.ip:
                print("Tip: Wi-Fi APs often drop multicast traffic. Retry directly:")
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
            if item["raw_epc_hex"]:
                print("\nRaw EPC bytes (hex):")
                print(json.dumps(item["raw_epc_hex"], indent=2, sort_keys=True))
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
                host, gc, cc, ci, device, watch_epcs, label = watch_target
                await watch_device(
                    server,
                    host,
                    gc,
                    cc,
                    ci,
                    device,
                    watch_epcs,
                    args.batch_size,
                    args.interval,
                    label,
                )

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
        "--batch-size",
        type=int,
        default=8,
        help="Maximum EPCs requested per UDP Get packet (default: 8).",
    )
    parser.add_argument(
        "--all-epcs",
        action="store_true",
        help="Also poll static identity and property-map EPCs (0x82/83/8A/9D/9E/9F).",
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
