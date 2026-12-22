#!/usr/bin/env python3
"""Learn and test IR/RF commands with a local Broadlink RM4 Pro."""

import argparse
import base64
import json
import sys
import time
from pathlib import Path

import broadlink

DEFAULT_IP = "10.1.1.199"
CODES_FILE = Path(__file__).resolve().parent.parent / "data" / "broadlink_codes.json"


def load_codes() -> dict:
    if CODES_FILE.exists():
        return json.loads(CODES_FILE.read_text(encoding="utf-8"))
    return {}


def save_codes(data: dict) -> None:
    CODES_FILE.parent.mkdir(parents=True, exist_ok=True)
    CODES_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def connect(ip: str):
    dev = broadlink.hello(ip, timeout=5)
    dev.auth()
    return dev


def learn_ir(dev, timeout: int = 15) -> bytes:
    dev.enter_learning()
    print(">>> RM4 Pro orange LED should be ON. Point remote at RM4 Pro and press the button once...")
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.5)
        try:
            packet = dev.check_data()
            if packet:
                return packet
        except Exception:
            pass
    raise TimeoutError("No IR signal received within timeout.")


def learn_rf(dev, timeout: int = 20, freq: float | None = None) -> bytes:
    if freq is None:
        print(">>> Sweeping RF frequency. Hold down the button on the RF remote...")
        dev.sweep_frequency()
        deadline = time.time() + timeout
        found = False
        while time.time() < deadline:
            time.sleep(0.5)
            res = dev.check_frequency()
            if isinstance(res, tuple):
                is_found, locked_freq = bool(res[0]), res[1]
            else:
                is_found, locked_freq = bool(res), None
            if is_found:
                found = True
                freq = locked_freq
                break
        if not found:
            dev.cancel_sweep_frequency()
            raise TimeoutError("Could not detect RF frequency.")
        print(f">>> Frequency locked ({freq} MHz)! Release the button, then press it briefly once...")
        time.sleep(1.5)
    else:
        print(f">>> Using fixed frequency {freq} MHz. Press the button briefly once...")

    dev.find_rf_packet(freq) if freq else dev.find_rf_packet()
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.5)
        try:
            packet = dev.check_data()
            if packet:
                return packet
        except Exception:
            pass
    dev.cancel_sweep_frequency()
    raise TimeoutError("No RF packet captured within timeout.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Broadlink RM4 Pro IR/RF learner")
    parser.add_argument("--ip", default=DEFAULT_IP, help=f"RM4 Pro IP (default: {DEFAULT_IP})")
    parser.add_argument("--list", action="store_true", help="List all saved devices and commands")
    parser.add_argument("--learn", nargs=2, metavar=("DEVICE", "COMMAND"), help="Learn a command (e.g. fosi_amp power)")
    parser.add_argument("--rf", action="store_true", help="Use RF learning mode instead of IR")
    parser.add_argument("--freq", type=float, default=None, help="Optional fixed RF frequency in MHz (e.g. 433.92)")
    parser.add_argument("--test", nargs=2, metavar=("DEVICE", "COMMAND"), help="Send a saved command to test it")
    args = parser.parse_args()

    codes = load_codes()

    if args.list:
        if not codes:
            print("No commands saved yet.")
            return
        for dev_key, info in codes.items():
            cmds = ", ".join(info.get("commands", {}).keys())
            print(f"{dev_key} ({info.get('protocol', 'ir').upper()}): {cmds}")
        return

    if args.learn:
        device_key, cmd_key = args.learn
        protocol = "rf" if args.rf else "ir"
        dev = connect(args.ip)
        packet = learn_rf(dev, freq=args.freq) if args.rf else learn_ir(dev)
        b64 = base64.b64encode(packet).decode("ascii")

        codes.setdefault(device_key, {"protocol": protocol, "commands": {}})
        codes[device_key]["protocol"] = protocol
        codes[device_key]["commands"][cmd_key] = b64
        save_codes(codes)
        print(f"Saved {device_key}.{cmd_key} ({len(packet)} bytes) -> {CODES_FILE}")
        return

    if args.test:
        device_key, cmd_key = args.test
        b64 = codes.get(device_key, {}).get("commands", {}).get(cmd_key)
        if not b64:
            sys.exit(f"Command '{device_key}.{cmd_key}' not found in {CODES_FILE}")
        dev = connect(args.ip)
        dev.send_data(base64.b64decode(b64))
        print(f"Sent {device_key}.{cmd_key} OK!")
        return

    parser.print_help()


if __name__ == "__main__":
    main()
