"""Capture one B-L475E-IOT01A SENSING1 CLI run. The transcript identifies
the selected networks; per-window timing needs board-side events.
"""

import argparse
import json
from pathlib import Path
import re
import time

import serial


CASES = {
    "har": ("har start ign", "har stop ign", {"har_ign"}),
    "asc": ("asc start", "asc stop", {"asc"}),
    "dual": ("multi start", "multi stop", {"asc", "har_ign"}),
}
PROMPT = b"\r\n$ "
BOARD = b"STM32L475R-IoT01A1 board"  # Literal returned by the stock info command.


def send(port, cmd):
    for char in (cmd + "\r").encode("ascii"):
        port.write(bytes([char]))
        port.flush()
        time.sleep(0.003)  # The firmware rearms one RX character at a time.


def collect(port, log, seconds, until=None, followed_by=None):
    deadline = time.monotonic() + seconds
    data = bytearray()
    while time.monotonic() < deadline:
        chunk = port.read(max(1, port.in_waiting))
        if chunk:
            log.write(chunk)
            data.extend(chunk)
            if until is not None:
                match = data.find(until)
                if match >= 0 and (followed_by is None or data.find(followed_by, match + len(until)) >= 0):
                    return bytes(data)
    if until is not None:
        raise RuntimeError("Expected serial response timed out: " + repr(until))
    return bytes(data)


def check_board(port, log):
    send(port, "info")
    data = collect(port, log, 6, PROMPT)
    if BOARD not in data or b"Version 4.0.3" not in data:
        raise RuntimeError("The serial port did not identify the L475 SENSING1 4.0.3 application")


def reset_verified_board(port, log):
    collect(port, log, .25)
    send(port, "")
    collect(port, log, 5, PROMPT)
    check_board(port, log)
    send(port, "reset")
    collect(port, log, 15, b"Console command server.")
    send(port, "")
    collect(port, log, 5, PROMPT)
    collect(port, log, .25)
    check_board(port, log)


def check_networks(data, expected):
    names = {n.decode("ascii") for n in re.findall(rb"Model name\s*:\s*([A-Za-z0-9_]+)", data)}
    if names != expected or b"E: AI error" in data:
        raise RuntimeError("Model identification or initialization failed; see the console transcript")
    return sorted(names)


def trace_command(port, log, command, marker, timeout=5):
    send(port, command)
    return collect(port, log, timeout, marker, followed_by=PROMPT)


def dump_model_trace(port, output, expected):
    from model_events import parse_trace
    with (output / "model-trace.bin").open("xb", buffering=0) as log:
        data = trace_command(port, log, "mt dump", b"MT DUMP COMPLETE", 65)
    return parse_trace(data, output, expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port")
    parser.add_argument("case", choices=sorted(CASES))
    parser.add_argument("output", type=Path, help="new directory on the acquisition host")
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--model-trace", action="store_true", help="collect native window and task events")
    args = parser.parse_args()
    if args.seconds is None:
        args.seconds = 6 if args.model_trace else 30
    if not 0 < args.seconds <= 3600:
        parser.error("duration must be in (0, 3600] seconds")
    args.output.mkdir(parents=True, exist_ok=False)
    start, stop, expected = CASES[args.case]
    record = {"case": args.case, "port": args.port, "seconds_requested": args.seconds,
              "baud": 115200, "command": start, "status": "incomplete"}
    try:
        with serial.Serial(args.port, 115200, timeout=0.04, write_timeout=1) as port, \
                (args.output / "console.bin").open("xb", buffering=0) as log:
            reset_verified_board(port, log)
            if args.model_trace:
                trace_command(port, log, "mt arm", b"MT ARMED")
            try:
                record["host_monotonic_start"] = time.monotonic()
                send(port, start)
                data = collect(port, log, args.seconds)
                record["host_monotonic_end"] = time.monotonic()
                record["reported_networks"] = check_networks(data, expected)
            finally:
                if args.model_trace:
                    trace_command(port, log, "mt end", b"MT STOPPED")
                send(port, stop)
                collect(port, log, 8, PROMPT)
            record["status"] = "cli_models_observed"
            if args.model_trace:
                record["trace"] = dump_model_trace(port, args.output, expected)
                record["status"] = record["trace"]["status"]
                if record["status"] != "decoded":
                    raise RuntimeError("Truncated trace; see session.json")
    except Exception as exc:
        record["error"] = str(exc)
        raise
    finally:
        (args.output / "session.json").write_text(json.dumps(record, indent=2) + "\n")
    print(record["status"], ", ".join(record["reported_networks"]))


if __name__ == "__main__":
    main()
