"""Collect one L475 sampling or reporting run and check the wire frames against the board log."""

import argparse
import bisect
import csv
import json
import math
from pathlib import Path
import re
import struct
import time

import serial

from capture_uart import (CASES, PROMPT, check_networks, collect, dump_model_trace,
                          reset_verified_board, send, trace_command)


FRAME = struct.Struct("<4I")
MAGIC = b"SPF1"
SECONDS = 5


def csv_rows(path, fields, rows):
    with path.open("x", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        writer.writerows(rows)


def spread(values):
    values = sorted(values)
    if not values:
        return {"n": 0}
    return {"n": len(values), "p50": values[math.ceil(0.50 * len(values)) - 1],
            "p95": values[math.ceil(0.95 * len(values)) - 1], "max": values[-1]}


def board_rows(raw, tag, fields, count):
    rows = re.findall(rb"(?m)^" + tag + (rb" (-?\d+)" * fields) + rb"\r?$", raw)
    rows = [tuple(int(value) for value in row) for row in rows]
    if [row[0] for row in rows] != list(range(count)):
        raise ValueError("Incomplete board dump for " + tag.decode())
    return rows


def analyze(raw, arrivals, case, ms, output):
    start = re.search(rb"IO BEGIN (\w+) (\d+) (\d+) (\d+) (\d+)\r\n", raw)
    end = re.search(rb"IO END (\d+) (\d+) (\d+)\r\n", raw)
    if not start or not end or b"IO DUMP COMPLETE" not in raw[end.end():]:
        raise ValueError("Incomplete acquisition")
    if start[1].decode() != case or int(start[2]) != ms:
        raise ValueError("The board reported a different workload")
    sent, computed, sampled = map(int, end.groups())
    stats = {"duration_s": SECONDS, "iterations_per_long_job": int(start[3]),
             "calibration_2048_iterations_us": int(start[4]), "local_2048_iterations_us": int(start[5]),
             "completed_reports": sent, "completed_computations": computed, "completed_sensor_reads": sampled}
    if case == "sense":
        rows = board_rows(raw[end.end():], b"S", 8, 100)
        csv_rows(output / "sample-events.csv",
                 ["seq", "release_us", "irq_entry_us", "pre_isr_yield_us", "task_ready_us",
                  "first_dispatch_us", "read_done_us", "mean_x_raw", "sensor_status"],
                 ((row[0], (row[0] + 1) * 50000) + row[1:] for row in rows))
        if sum(bool(row[5]) for row in rows) != sampled or sent or computed:
            raise ValueError("Sample returns do not reconcile with the board counters")
        if any((irq and irq < (seq + 1) * 50000) or (exit_ and exit_ < irq)
               or (dispatch and (not ready or dispatch < ready)) or (done and done < irq)
               for seq, irq, exit_, ready, dispatch, done, _, _ in rows):
            raise ValueError("Invalid board event order")
        stats["samples_expected"] = len(rows)
        stats["valid_reads"] = sum(bool(row[5]) and row[7] == 0 for row in rows)
        stats["release_to_irq_us"] = spread([r[1] - (r[0] + 1) * 50000 for r in rows if r[1]])
        stats["instrumented_irq_body_us"] = spread([r[2] - r[1] for r in rows if r[1] and r[2]])
        stats["ready_to_first_dispatch_us"] = spread([r[4] - r[3] for r in rows if r[3] and r[4]])
        stats["release_to_valid_read_us"] = spread([r[5] - (r[0] + 1) * 50000 for r in rows if r[5] and r[7] == 0])
        return stats

    board = board_rows(raw[end.end():], b"F", 2, 250)
    if sum(bool(done) for _, done in board) != sent or sampled:
        raise ValueError("Send returns do not reconcile with the board counters")
    if case in ("fifo", "preempt"):
        computations = board_rows(raw[end.end():], b"C", 3, 20)
        if sum(done for _, done, _ in computations) != computed:
            raise ValueError("Computation records do not reconcile with the board counter")
        csv_rows(output / "computation.csv", ["seq", "completed", "wall_time_us"], computations)
        stats["computations_expected"] = len(computations)
    elif computed:
        raise ValueError("Unexpected synthetic computation")
    offsets = [offset for offset, _ in arrivals]

    def host_time(end_offset):
        return arrivals[bisect.bisect_left(offsets, end_offset)][1]

    begin = host_time(start.end())
    seen = {}
    frames = []
    corrupt = 0
    position = start.end()
    while True:
        position = raw.find(MAGIC, position, end.start())
        if position < 0:
            break
        if position + FRAME.size > end.start():
            corrupt += 1
            break
        _, seq, release, fnv = FRAME.unpack_from(raw, position)
        digest = 2166136261
        for byte in raw[position:position + 12]:
            digest = ((digest ^ byte) * 16777619) & 0xffffffff
        if digest != fnv or seq >= len(board) or release != (seq + 1) * 20000:
            corrupt += 1
            position += 1
            continue
        when = host_time(position + FRAME.size) - begin
        frames.append((seq, release, board[seq][1], when, int(seq in seen)))
        seen.setdefault(seq, when)
        position += FRAME.size
    csv_rows(output / "frames.csv", ["seq", "release_us", "board_uart_return_us",
                                    "host_seconds_after_begin_marker", "duplicate"], frames)
    csv_rows(output / "report-events.csv", ["seq", "board_uart_return_us"], board)
    if any(board[seq][1] < (seq + 1) * 20000 for seq in seen):
        raise ValueError("Received valid frame without a corresponding board send return")
    latencies = [done - (seq + 1) * 20000 for seq, done in board if done]
    stats.update({"frames_expected": len(board), "valid_unique_including_drain": len(seen),
                  "valid_unique_in_host_window": sum(t < SECONDS for t in seen.values()),
                  "host_window_frames_per_s": sum(t < SECONDS for t in seen.values()) / SECONDS,
                  "duplicates": len(frames) - len(seen), "bad_frame_candidates": corrupt,
                  "missed_20ms_deadlines_including_unsent": len(board) - sum(t <= 20000 for t in latencies),
                  "release_to_uart_return_us": spread(latencies)})
    return stats


def main():
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("port")
    arg.add_argument("case", choices=("sense", "report", "fifo", "preempt"))
    arg.add_argument("output", type=Path)
    arg.add_argument("--ms", type=int, choices=(0, 50, 100, 150, 200), default=0)
    arg.add_argument("--calibration", type=Path, help="session.json of the same-board 0 ms control")
    arg.add_argument("--model", choices=("idle", "har", "asc", "dual"), default="idle")
    arg.add_argument("--model-trace", action="store_true", help="associate real model completions with the IO interval")
    args = arg.parse_args()
    if args.case in ("sense", "report") and args.ms:
        arg.error("--ms applies to synthetic compute only")
    if args.ms and not args.calibration:
        arg.error("--ms above zero requires the same calibration for both schedules")
    calibration = None
    if args.calibration:
        control = json.loads(args.calibration.read_text())
        if (args.case not in ("fifo", "preempt") or control.get("case") not in ("fifo", "preempt")
                or control.get("status") != "complete" or control.get("nominal_ms") != 0):
            arg.error("invalid 0 ms calibration control")
        calibration = int(control["calibration_2048_iterations_us"])
        if not 1 <= calibration <= 10000:
            arg.error("invalid calibration duration")
    if args.case in ("fifo", "preempt") and args.model != "idle":
        arg.error("synthetic sweep requires an idle model background")
    if args.model_trace and args.model == "idle":
        arg.error("model trace requires a model background")
    args.output.mkdir(parents=True, exist_ok=False)
    result = {"case": args.case, "nominal_ms": args.ms, "model": args.model, "status": "incomplete"}
    try:
        with serial.Serial(args.port, 115200, timeout=.04, write_timeout=1) as port, \
                (args.output / "setup.bin").open("xb", buffering=0) as log:
            reset_verified_board(port, log)
            stop = None
            if args.model_trace:
                trace_command(port, log, "mt arm", b"MT ARMED")
            try:
                if args.model != "idle":
                    start, stop, expected = CASES[args.model]
                    send(port, start)
                    result["reported_networks"] = check_networks(collect(port, log, 3), expected)
                command = "io " + args.case
                if args.case in ("fifo", "preempt"):
                    command += " " + str(args.ms)
                if calibration is not None:
                    command += " " + str(calibration)
                    result["calibration_source"] = str(args.calibration.resolve())
                arrivals = []
                raw = bytearray()
                with (args.output / "console.bin").open("xb", buffering=0) as raw_log:
                    send(port, command)
                    deadline = time.monotonic() + 20
                    while time.monotonic() < deadline:
                        data = port.read(max(1, port.in_waiting))
                        now = time.monotonic()
                        if data:
                            raw.extend(data)
                            arrivals.append((len(raw), now))
                            raw_log.write(data)
                            if b"IO DUMP COMPLETE" in raw[-128:] or b"IO INVALID" in raw[-128:]:
                                break
                csv_rows(args.output / "host-arrivals.csv", ["exclusive_byte_offset", "host_monotonic_s"], arrivals)
                result.update(analyze(raw, arrivals, args.case, args.ms, args.output))
                if calibration is not None and calibration != result["calibration_2048_iterations_us"]:
                    raise ValueError("Firmware did not use the frozen calibration")
                result["status"] = "complete"
            finally:
                if args.model_trace:
                    collect(port, log, .25)
                    trace_command(port, log, "mt end", b"MT STOPPED")
                if stop:
                    send(port, stop)
                    collect(port, log, 8, PROMPT)
            if args.model_trace:
                result["trace"] = dump_model_trace(port, args.output, expected)
                if result["trace"]["status"] != "decoded":
                    result["status"] = "trace_overflow"
                    raise RuntimeError("Truncated trace; see session.json")
    except Exception as exc:
        result["error"] = str(exc)
        raise
    finally:
        (args.output / "session.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
