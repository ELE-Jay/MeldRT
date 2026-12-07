"""Collect and replay two inference jobs with a shared UART on leon."""

import argparse
import fcntl
import os
from pathlib import Path
import socket
from statistics import median
import struct
import subprocess
import sys
import tarfile


MODES = ("fixed-report", "fixed-peer", "native-cpu", "native-uart", "native-cpu-uart", "meldrt")
AFTER_BRANCH = len(MODES)
DRAIN = AFTER_BRANCH + 1
NO_CHECKPOINT = DRAIN + 1
RESERVED_CHECKPOINT = NO_CHECKPOINT + 1
BRANCH_CHECKPOINT = RESERVED_CHECKPOINT + 1
PREVIOUS_FRAME_GUARD = BRANCH_CHECKPOINT + 1
DEADLINE_LOOKAHEAD = PREVIOUS_FRAME_GUARD + 1
FIT_FRAME = DEADLINE_LOOKAHEAD + 1
INCREMENTAL = FIT_FRAME + 1
RECORDS_ONLY = INCREMENTAL + 1
RELEASE_HANDOFF = RECORDS_ONLY + 1
MODE_LABELS = MODES + ("meldrt-after-branch", "meldrt-drain", "meldrt-no-checkpoint",
                       "meldrt-reserved-checkpoint", "meldrt-branch-checkpoint", "meldrt-previous-frame-guard",
                       "meldrt-deadline-lookahead", "meldrt-fit-frame", "meldrt-incremental",
                       "meldrt-records-only", "meldrt-release-handoff")
FIELDS = ("magic job mode image busy profile unit margin branch release_report release_peer "
          "start_report start_peer stage cpu_report cpu_peer due_report due_peer "
          "queue_report queue_peer queue_background tx_report tx_peer tx_background "
          "end_report end_peer end_background bytes_report bytes_peer bytes_background "
          "frames_report frames_peer frames_background "
          "initial_digest tail_digest peer_digest wire_at_stage irq_count errors").split()
RECORD = struct.Struct("<" + "I" * len(FIELDS))
TIMED_FIELDS = FIELDS + ["arrival_ms", "dispatch_ms"]
TIMED_RECORD = struct.Struct("<" + "I" * len(TIMED_FIELDS))
CHECKPOINT_FIELDS = TIMED_FIELDS + ["carried_from"]
CHECKPOINT_RECORD = struct.Struct("<" + "I" * len(CHECKPOINT_FIELDS))
RESERVED_CHECKPOINT_FIELDS = CHECKPOINT_FIELDS + ["reserve_wait_us"]
RESERVED_CHECKPOINT_RECORD = struct.Struct("<" + "I" * len(RESERVED_CHECKPOINT_FIELDS))
RELEASE_HANDOFF_FIELDS = RESERVED_CHECKPOINT_FIELDS + ["loan_at_release"]
RELEASE_HANDOFF_RECORD = struct.Struct("<" + "I" * len(RELEASE_HANDOFF_FIELDS))
PREVIOUS_FRAME_FIELDS = RESERVED_CHECKPOINT_FIELDS + ["wire_reservations"]
PREVIOUS_FRAME_RECORD = struct.Struct("<" + "I" * len(PREVIOUS_FRAME_FIELDS))
FITTED_FRAME_FIELDS = PREVIOUS_FRAME_FIELDS + ["fitted_frames"]
FITTED_FRAME_RECORD = struct.Struct("<" + "I" * len(FITTED_FRAME_FIELDS))
PIPELINED_FIELDS = TIMED_FIELDS + ["prefix_start_ms", "prefix_us"]
PIPELINED_RECORD = struct.Struct("<" + "I" * len(PIPELINED_FIELDS))
ROLES = ("report", "peer", "background")
RESULT_WINDOWS = 6
INCREMENTAL_FIELDS = TIMED_FIELDS + [f"result_{role}_{i}" for role in ROLES[:2] for i in range(RESULT_WINDOWS)]
INCREMENTAL_RECORD = struct.Struct("<" + "I" * len(INCREMENTAL_FIELDS))
PROGRESS_FIELDS = INCREMENTAL_FIELDS + ["report_handoffs"]
PROGRESS_RECORD = struct.Struct("<" + "I" * len(PROGRESS_FIELDS))
PHASE_WINDOWS = 8
PHASE_FIELDS = TIMED_FIELDS + [f"result_{role}_{i}" for role in ROLES[:2] for i in range(PHASE_WINDOWS)] + ["report_handoffs"]
PHASE_RECORD = struct.Struct("<" + "I" * len(PHASE_FIELDS))
MAGIC = 0x4A4F4932
FRAME_BYTES = 192
STM32_DMA_OPTIONS = {
    "CONFIG_DMA": "y",
    "CONFIG_DMA_INIT_PRIORITY": "40",
    "CONFIG_DMA_STM32": "y",
    "CONFIG_DMA_STM32_V1": "y",
    "CONFIG_DT_HAS_ST_STM32_DMA_V1_ENABLED": "y",
    "CONFIG_SERIAL_SUPPORT_ASYNC": "y",
    "CONFIG_UART_ASYNC_API": "y",
    "CONFIG_UART_EXCLUSIVE_API_CALLBACKS": "y",
    "CONFIG_USE_STM32_LL_DMA": "y",
}


def read_uart_cases(raw, require, *, streaming=False, boot_prefix=False):
    words, packets, pending = [], [], []
    phase_rows, order = [], []
    complete = False
    for index, part in enumerate(raw.read_bytes().splitlines()):
        if boot_prefix and index == 0 and len(part) > FRAME_BYTES - 1:
            # The bootloader speaks at its original rate. Its final line can
            # precede an intact fixed-length frame without a newline after
            # the application switches rates. Keep only that complete suffix.
            noise, frame = part[:1 - FRAME_BYTES], part[1 - FRAME_BYTES:]
            if frame[:1] in (b"R", b"P", b"B") and any(b > 127 for b in noise) and all(
                    b in b"0123456789abcdef" for b in frame[1:]):
                part = frame
        line = part.decode("ascii", errors="replace").strip()
        if line.startswith("JT RESULT "):
            event = list(map(int, line.split()[2:]))
            require(len(event) in (len(FIELDS), len(TIMED_FIELDS), len(CHECKPOINT_FIELDS),
                                  len(PIPELINED_FIELDS), len(PREVIOUS_FRAME_FIELDS), len(FITTED_FRAME_FIELDS),
                                  len(INCREMENTAL_FIELDS), len(PROGRESS_FIELDS), len(PHASE_FIELDS)),
                    "Wrong UART record size")
            if streaming:
                phase_rows.append(event)
                continue
            count = sum(event[FIELDS.index(f"frames_{r}")] for r in ROLES)
            require(0 <= count <= len(pending), "UART result precedes its complete frames")
            words.append(event)
            packets.append(pending[:count])
            pending = pending[count:]
        elif streaming and line.startswith("JT ORDER "):
            order.extend(map(int, line.split()[2:]))
        elif streaming and line == "JT FLUSH":
            require(phase_rows and len(order) == len(pending), "Cross-batch frame log is incomplete")
            received = [[] for _ in phase_rows]
            for owner, payload in zip(order, pending):
                batch, role = divmod(owner, len(ROLES))
                require(0 <= batch < len(phase_rows) and payload[0] == ROLES[role][0].upper(),
                        "Frame does not belong to the recorded batch and role")
                received[batch].append(payload)
            require(all(sum(event[FIELDS.index(f"frames_{r}")] for r in ROLES) == len(part)
                        for event, part in zip(phase_rows, received)), "Cross-batch frame count differs")
            words.extend(phase_rows)
            packets.extend(received)
            phase_rows, order, pending = [], [], []
        elif line == "JT DONE":
            complete = True
        elif len(line) >= 15 and line[0] in "RPB" and all(c in "0123456789abcdef" for c in line[1:]):
            pending.append(line)
    require(complete and not pending and not phase_rows and not order, "Incomplete ESP32 byte capture")
    return words, packets


def frames(length):
    offset = 0
    while offset < length:
        left = length - offset
        size = left if left <= FRAME_BYTES else left - 16 if left < FRAME_BYTES + 16 else FRAME_BYTES
        yield offset, size
        offset += size


def validate(words, expected, cfg, gold, unit, packets, require, *, fit_background=False, workload=None,
             wire_baud=115200, prefix_gap=False):
    timed = workload and "period_ms" in workload
    pipelined = timed and "burst_interval_ms" in workload
    checkpoint = timed and workload.get("checkpoint_boundary")
    reserved = checkpoint and workload.get("reserve_checkpoint")
    release_handoff = reserved and workload.get("release_handoff")
    guarded = reserved and workload.get("cross_batch_uart")
    adaptive = guarded and workload.get("adaptive_frames")
    incremental = timed and workload.get("incremental_results")
    progress = incremental and workload.get("runtime_progress")
    phases = progress and workload.get("phase_sweep")
    result_windows = PHASE_WINDOWS if phases else RESULT_WINDOWS
    fields = (PHASE_FIELDS if phases else PROGRESS_FIELDS if progress else INCREMENTAL_FIELDS if incremental
              else FITTED_FRAME_FIELDS if adaptive else PREVIOUS_FRAME_FIELDS if guarded
              else RELEASE_HANDOFF_FIELDS if release_handoff
              else RESERVED_CHECKPOINT_FIELDS if reserved else CHECKPOINT_FIELDS if checkpoint
              else PIPELINED_FIELDS if pipelined else TIMED_FIELDS if timed else FIELDS)
    row = dict(zip(fields, words))
    require(len(words) == len(fields)
            and tuple(row[k] for k in ("job", "mode", "image", "busy", "profile")) == expected
            and row["magic"] == MAGIC and row["unit"] == unit and not row["errors"],
            "Wrong, incomplete, or failed workload record")
    digest, margin = gold[row["image"]]
    long = margin < cfg["margin"]
    def continuation(first, count):
        if count == 1:
            return gold[first][0]
        combined = 2166136261
        for i in range(count):
            result = gold[row["image"] if i % 2 else first][0]
            combined = ((combined ^ result) * 16777619) & 0xffffffff
        return combined

    tail_count, peer_count = (workload["tail_invocations"], workload["peer_invocations"]) if workload else (1, 1)
    require((row["initial_digest"], row["margin"], row["branch"]) == (digest, margin, long)
            and row["tail_digest"] == (continuation(cfg["tail"], tail_count) if long else 0)
            and row["peer_digest"] == continuation(cfg["peer"], peer_count), "Inference oracle mismatch")
    deadlines = (unit * 4, unit * 210 // 100 + 2 * (FRAME_BYTES * 10_000_000 // wire_baud)) if row["profile"] else (
        unit * 366 // 100, unit * 335 // 100)
    if workload:
        deadlines = (workload["report_due"], workload["peer_due"])
    def at_release(field, delay_ms):
        target_us = max(row["arrival_lag_us"], delay_ms * 1000)
        return -2000 <= row[field] - target_us <= 5000

    if timed:
        row["arrival_lag_us"] = ((row["dispatch_ms"] - row["arrival_ms"]) & 0xffffffff) * 1000
        require(row["arrival_lag_us"] < 2_000_000 and at_release("release_report", 0),
                "Report released outside its paced service window")
    peer_delay = workload.get("peer_delay_ms", 0) if timed else 0
    peer_released = (at_release("release_peer", peer_delay) if peer_delay else
                     row["release_peer"] == row["stage"])
    if row.get("carried_from"):
        peer_released = (row["mode"] in (1, 4, 5, RESERVED_CHECKPOINT, BRANCH_CHECKPOINT,
                                       PREVIOUS_FRAME_GUARD, DEADLINE_LOOKAHEAD, FIT_FRAME, RELEASE_HANDOFF)
                         and peer_delay > 0
                         and row["release_peer"] == peer_delay * 1000
                         and row["queue_peer"] <= row["release_report"])
    if row.get("loan_at_release"):
        require(row["loan_at_release"] == 1 and row["mode"] == RELEASE_HANDOFF and row["carried_from"] != 0
                and 0 <= row["start_peer"] - row["release_peer"] <= 3000,
                "Successor did not begin within the release window")
    require(row["release_report"] < row["stage"] and peer_released
            and row["release_peer"] <= row["start_peer"]
            and row["irq_count"] > 0 and
            (row["due_report"], row["due_peer"]) == deadlines,
            "Release or deadline mismatch")
    nested = row["start_report"] < row["start_peer"] < row["cpu_peer"] < row["cpu_report"]
    prefix_resumed = progress and row["report_handoffs"] == 4
    if prefix_resumed:
        require(prefix_gap and row["mode"] == INCREMENTAL
                and row["start_peer"] < row["result_peer_0"] < row["stage"] < row["cpu_peer"]
                and (row["cpu_peer"] <= row["start_report"] if long
                     else row["stage"] <= row["cpu_report"] < row["cpu_peer"]),
                "Report prefix was not bounded by the peer's incremental output")
    elif progress and nested:
        require(all(not (row["start_peer"] < row[f"result_report_{j}"] < row["cpu_peer"])
                    for j in range(result_windows)), "Report published while the peer held the CPU")
    else:
        require(row["cpu_report"] <= row["start_peer"] or row["cpu_peer"] <= row["start_report"],
                "Continuation boundaries overlap on one CPU")
    if progress and row["report_handoffs"] and not prefix_resumed:
        handoff = row["report_handoffs"]
        require(row["mode"] == INCREMENTAL and handoff in (1, 2, 3), "Unexpected runtime handoff")
        if handoff == 3:
            require(row["start_report"] < row["release_peer"] < row["cpu_report"] <= row["start_peer"],
                    "Report completion must precede the peer continuation")
        elif handoff == 1:
            require(nested, "Peer did not finish before the report resumed")
            require(any(row["release_peer"] <= row[f"result_report_{j}"] <= row["start_peer"]
                        for j in range(result_windows)), "Runtime handoff lacks a completed record boundary")
        else:
            require(nested and row["start_report"] < row["release_peer"] <= row["start_peer"]
                    and row["start_peer"] - row["release_peer"] <= 2000,
                    "Peer did not start at its release")
    lengths = [(unit * (85 if long else 115) // 100), unit * 9 // 100, unit * 225 // 100]
    payload_sizes = ([workload["report_bytes"][long], workload["peer_bytes"], workload["telemetry_bytes"]]
                     if workload else [max(16, us * wire_baud // 10_000_000) if i < 2 or row["busy"] else 0
                                       for i, us in enumerate(lengths)])
    require([row[f"bytes_{r}"] for r in ROLES] == payload_sizes, "Wire payload sizes changed")
    roles = sorted(ROLES[:2 + row["busy"]], key=lambda r: row[f"tx_{r}"])
    early_peer = workload and workload.get("early_peer_release") and row["start_peer"] < row["stage"]
    if early_peer:
        require(row["mode"] in (1, 4, 5, DRAIN, NO_CHECKPOINT, RESERVED_CHECKPOINT,
                                BRANCH_CHECKPOINT, PREVIOUS_FRAME_GUARD, DEADLINE_LOOKAHEAD, FIT_FRAME,
                                RECORDS_ONLY, INCREMENTAL, RELEASE_HANDOFF)
                and row["queue_peer"] <= row["stage"],
                "Early peer computation or enqueue did not finish before the report prefix resumed")
    if row.get("reserve_wait_us"):
        require(row["mode"] in (RESERVED_CHECKPOINT, BRANCH_CHECKPOINT, PREVIOUS_FRAME_GUARD, DEADLINE_LOOKAHEAD, FIT_FRAME)
                and row["branch"]
                and row["reserve_wait_us"] < row["cpu_report"] - row["start_report"],
                "Pre-release reservation is outside the reporting continuation")
    if row.get("wire_reservations"):
        require(row["mode"] in (PREVIOUS_FRAME_GUARD, DEADLINE_LOOKAHEAD, FIT_FRAME),
                "Cross-batch UART reservation in the control mode")
    if row.get("fitted_frames"):
        require(row["mode"] == FIT_FRAME and row["fitted_frames"] <= sum(row[f"frames_{r}"] for r in ROLES),
                "Fitted frame witness exceeds the transmitted frame budget")
    first = (row["stage"], row["release_peer"] if early_peer else row["stage"])
    record_digests = {}
    if incremental:
        for i, (role, count) in enumerate(zip(ROLES[:2], (tail_count if long else 1, peer_count))):
            marks = [row[f"result_{role}_{j}"] for j in range(result_windows)]
            ready = marks[:count]
            ran_continuation = role == "peer" or long
            require(1 <= count <= result_windows and row[f"bytes_{role}"] % (count * FRAME_BYTES) == 0,
                    "Each inference result needs complete UART frames")
            require(first[i] <= row[f"start_{role}"]
                    and row[f"start_{role}"] + int(ran_continuation) <= ready[0] and ready == sorted(set(ready))
                    and not any(marks[count:]) and ready[-1] == row[f"cpu_{role}"]
                    and row[f"queue_{role}"] == ready[-1 if row["mode"] == 5 else 0],
                    "Result records do not match the inference completion and publication order")
            chunk_bytes = row[f"bytes_{role}"] // count
            require(row[f"end_{role}"] - ready[-1] + 2 >= chunk_bytes * 9_950_000 // wire_baud,
                    "A result completed transmission before its final record was available")
            model_input = (cfg["tail"] if long else row["image"]) if role == "report" else cfg["peer"]
            record_digests[role] = [gold[row["image"] if j % 2 else model_input][0] for j in range(count)]
    else:
        require(all(first[i] <= row[f"start_{r}"] <= row[f"cpu_{r}"] <= row[f"queue_{r}"]
                    for i, r in enumerate(ROLES[:2])),
                "Packet committed before inference finished")
    require(all(row[f"frames_{r}"] == len(list(frames(row[f"bytes_{r}"]))) for r in ROLES),
            "Wrong number of completed UART frames")
    require(all(row[f"queue_{r}"] <= row[f"tx_{r}"] < row[f"end_{r}"] and
                row[f"end_{r}"] - row[f"tx_{r}"] + 2 >= row[f"bytes_{r}"] * 9_950_000 // wire_baud
                for r in roles), "UART completion timing mismatch")
    if row["mode"] <= 2 and not workload:
        require(all(row[f"queue_{a}"] <= row[f"queue_{b}"] and row[f"end_{a}"] <= row[f"tx_{b}"]
                    for a,b in zip(roles, roles[1:])), "FIFO did not preserve order")
    if workload:
        if timed and workload["telemetry_delay_ms"]:
            released = at_release("queue_background", workload["telemetry_delay_ms"])
        elif workload.get("telemetry_at_stage"):
            released = row["stage"] <= row["queue_background"] <= min(row["start_report"], row["start_peer"])
        else:
            released = not row["busy"] or row["queue_background"] <= row["release_report"]
        require(bool(row["busy"]) == bool(workload["telemetry_bytes"]) and released,
                "Telemetry was not released at the designated phase")
    else:
        require((row["busy"] or not row["wire_at_stage"])
                and (not row["busy"] or row["tx_background"] < row["stage"] < row["end_background"])
                and (row["mode"] > 2 or not row["busy"] or row["wire_at_stage"] > 0),
                "The intended live UART backlog was not witnessed")
    if packets is not None:
        digests = {"report": row["tail_digest"] if long else row["initial_digest"],
                   "peer": row["peer_digest"], "background": row["job"]}
        seen = [frame[0] for frame in packets]
        for role in roles:
            tag = role[0].upper()
            encoded = []
            records = record_digests.get(role)
            chunk_bytes = row[f"bytes_{role}"] // len(records) if records else None
            for offset, size in frames(row[f"bytes_{role}"]):
                digest = records[offset // chunk_bytes] if records else digests[role]
                digits = f'{digest ^ offset:08x}'[::-1]
                encoded.append(tag + (digits * ((size + 5) // 8))[:size - 2])
            received = [frame for frame in packets if frame[0] == tag]
            if (adaptive and row["mode"] == FIT_FRAME) or (fit_background and role == "background"):
                sizes = [len(frame) + 1 for frame in received]
                require(len(sizes) == len(encoded) and sum(sizes) == row[f"bytes_{role}"]
                        and all(16 <= size <= FRAME_BYTES for size in sizes)
                        and "".join(frame[1:] for frame in received) ==
                        "".join(frame[1:] for frame in encoded),
                        "UART data, wire length, or frame budget changed")
                if received != encoded or (fit_background and role == "background"):
                    row[f"{role}_frame_sizes"] = sizes
            else:
                require(received == encoded, "External UART receiver saw different bytes or frame order")
        require(list(dict.fromkeys(seen)) == [r[0].upper() for r in roles]
                and len(seen) == sum(row[f"frames_{r}"] for r in roles),
                "External UART frame order does not match the firmware")
        if row["mode"] <= 2 and not workload:
            require(seen == [r[0].upper() for r in roles for _ in range(row[f"frames_{r}"])],
                    "External UART FIFO interleaved streams")
    row["joint"] = all(row[f"end_{r}"] <= row[f"due_{r}"] for r in ROLES[:2])
    row["peer_first"] = row["queue_peer"] < row["queue_report"]
    row["bypassed_background"] = bool(row["busy"]) and min(row["tx_report"], row["tx_peer"]) < row["end_background"]
    return row


def summarize_profile(rows, cfg, resets, require):
    tuning = set(cfg["training"])
    held_out = set(cfg["evaluation"])
    def tuning_score(mode):
        train = [row for row in rows if row["mode"] == mode and row["image"] in tuning]
        return (sum(r["joint"] for r in train),
                -median(max(r["end_report"], r["end_peer"]) for r in train))

    fixed = max(range(2), key=tuning_score)
    groups = {MODES[i]:{(r["reset"], r["image"], r["busy"]):r for r in rows
                         if r["mode"] == i and r["image"] in held_out}
              for i in range(len(MODES))}
    candidate = groups["meldrt"]
    require(len(candidate) == 2 * len(resets) * len(cfg["evaluation"])
            and all(values.keys() == candidate.keys() for values in groups.values()),
            "Baseline and candidate held-out cases differ")
    scores = {}
    for mode, values in groups.items():
        ordered = list(values.values())
        short_report = [r["end_report"] - r["release_report"] for r in ordered if not r["branch"]]
        scores[mode] = dict(
            joint=sum(row["joint"] for row in ordered), windows=len(ordered),
            joint_by_reset=[sum(r["joint"] for r in ordered if r["reset"] == reset) for reset in resets],
            report_median_us=median(r["end_report"] - r["release_report"] for r in ordered),
            peer_median_us=median(r["end_peer"] - r["release_peer"] for r in ordered),
            both_median_us=median(max(r["end_report"], r["end_peer"]) for r in ordered),
            short_report_median_us=median(short_report) if short_report else None,
            peer_first=sum(r["peer_first"] for r in ordered),
            bypassed_background=sum(r["bypassed_background"] for r in ordered),
            background_median_us=median([r["end_background"] for r in ordered if r["busy"]]),
            busy_joint=sum(r["joint"] for r in ordered if r["busy"]),
            improved=sum(candidate[key]["joint"] and not row["joint"] for key,row in values.items()),
            regressed=sum(not candidate[key]["joint"] and row["joint"] for key,row in values.items()),
        )
    return {"selected_fixed_priority": MODES[fixed], "held_out": scores}


def summarize_matrix(rows, matrix, require):
    matched = []
    mixed = matrix.get("mixed_arrivals")
    train = set(matrix["training"])
    tests = set(matrix["evaluation"])
    windows = range(len(train), len(matrix["sequence"])) if mixed else tests
    expected = {(reset, window) for reset in matrix["resets"] for window in windows}

    def evaluation_rows(cases):
        return {(r["reset"], r["position"] if mixed else r["image"]): r
                for r in cases if r["image"] in tests}

    for profile, work in enumerate(matrix["profiles"]):
        groups = {}
        for row in rows:
            if row["profile"] == profile:
                groups.setdefault((row["deployment"], row["mode"]), []).append(row)

        def selection_score(cases):
            choices = [r for r in cases if r["image"] in train]
            return (sum(r["joint"] for r in choices),
                    -median(max(r["end_report"], r["end_peer"]) for r in choices))

        selected, evaluation = {}, {}
        for deployment in sorted({name for name, _ in groups}):
            if deployment == "joint" and work.get("early_peer_release"):
                mode = 5
                if matrix.get("incremental_results"):
                    mode = INCREMENTAL
                    control_label = "no-runtime-handoff" if work.get("runtime_progress") else "records-only"
                    controls = {"buffered": 5, control_label: RECORDS_ONLY}
                elif matrix.get("adaptive_frames"):
                    mode = FIT_FRAME
                    controls = {"guarded": PREVIOUS_FRAME_GUARD, "lookahead": DEADLINE_LOOKAHEAD}
                    available = {name: control for name, control in controls.items()
                                 if (deployment, control) in groups}
                    require(len(available) in (0, len(controls)), "Incomplete fitted-frame controls")
                    controls = available
                elif matrix.get("mixed_deadlines"):
                    mode, controls = DEADLINE_LOOKAHEAD, {"guarded": PREVIOUS_FRAME_GUARD}
                elif work.get("cross_batch_uart"):
                    mode = PREVIOUS_FRAME_GUARD
                    controls = {} if matrix.get("guard_only") else {"branch-checkpoint": BRANCH_CHECKPOINT}
                elif mixed:
                    mode = BRANCH_CHECKPOINT
                    controls = {"checkpoint": 5, "reserved-checkpoint": RESERVED_CHECKPOINT}
                elif work.get("release_handoff"):
                    mode, controls = RELEASE_HANDOFF, {"checkpoint": 5, "reserved-checkpoint": RESERVED_CHECKPOINT}
                    if matrix.get("release_handoff_only"):
                        controls = {}
                elif work.get("reserve_checkpoint"):
                    mode, controls = RESERVED_CHECKPOINT, {"checkpoint": 5}
                elif matrix.get("checkpoint_boundary"):
                    controls = {"no-checkpoint": NO_CHECKPOINT}
                elif matrix.get("tx_streaming"):
                    controls = {"drain": DRAIN}
                else:
                    controls = {"after-branch": AFTER_BRANCH}
                for suffix, control in controls.items():
                    selected[f"joint-{suffix}"] = suffix if suffix == "no-runtime-handoff" else MODE_LABELS[control]
                    evaluation[f"joint-{suffix}"] = evaluation_rows(groups[deployment, control])
            else:
                mode = max((m for name, m in groups if name == deployment),
                           key=lambda m: selection_score(groups[deployment, m]))
            selected[deployment] = MODE_LABELS[mode]
            evaluation[deployment] = evaluation_rows(groups[deployment, mode])
        require(all(cases.keys() == expected for cases in evaluation.values()), "Missing matrix evaluation window")
        candidate = evaluation["joint"]
        summaries = {}
        for name, records in evaluation.items():
            summaries[name] = dict(
                joint=sum(r["joint"] for r in records.values()), windows=len(records),
                report_on_time=sum(r["end_report"] <= r["due_report"] for r in records.values()),
                peer_on_time=sum(r["end_peer"] <= r["due_peer"] for r in records.values()),
                both_median_us=median(max(r["end_report"], r["end_peer"]) for r in records.values()),
                peer_first=sum(r["peer_first"] for r in records.values()),
                meldrt_gains=sum(candidate[k]["joint"] and not r["joint"] for k, r in records.items()),
                meldrt_losses=sum(r["joint"] and not candidate[k]["joint"] for k, r in records.items()),
            )
            if work["telemetry_bytes"]:
                summaries[name]["telemetry_median_us"] = median(r["end_background"] for r in records.values())
            if "period_ms" in work:
                summaries[name]["max_arrival_lag_us"] = max(r["arrival_lag_us"] for r in records.values())
            if work.get("early_peer_release"):
                summaries[name]["peer_before_report_stage"] = sum(
                    r["start_peer"] < r["stage"] for r in records.values())
                summaries[name]["peer_completion_median_us"] = median(
                    r["end_peer"] for r in records.values())
            if matrix.get("tx_streaming"):
                summaries[name]["overlapped_previous_uart"] = sum(
                    r["previous_wire_overlap_us"] > 0 for r in records.values())
            if work.get("checkpoint_boundary"):
                summaries[name]["carried_peers"] = sum(r["carried_from"] != 0 for r in records.values())
            if work.get("reserve_checkpoint"):
                summaries[name]["reserved_waits"] = sum(r["reserve_wait_us"] != 0 for r in records.values())
            if work.get("release_handoff"):
                summaries[name]["loans_at_release"] = sum(r["loan_at_release"] for r in records.values())
            if work.get("cross_batch_uart"):
                summaries[name]["wire_reservations"] = sum(r["wire_reservations"] for r in records.values())
            if work.get("adaptive_frames"):
                summaries[name]["fitted_frames"] = sum(r["fitted_frames"] for r in records.values())
            if work.get("incremental_results"):
                summaries[name]["started_wire_before_final_result"] = sum(
                    r[f"tx_{role}"] < r[f"cpu_{role}"] for r in records.values() for role in ROLES[:2])
            if "burst_interval_ms" in work:
                overlaps = [r["prefix_overlap_us"] for r in records.values() if r["prefix_overlap_us"] > 0]
                summaries[name]["prefetched"] = sum(r["prefix_us"] != 0 for r in records.values())
                summaries[name]["overlapped"] = len(overlaps)
                summaries[name]["overlap_median_us"] = median(overlaps) if overlaps else None
        entry = dict(family=work["family"], scale=work["scale"], selected=selected, results=summaries)
        if work.get("incremental_results"):
            entry["native_policy_results"] = {}
            for (name, mode), cases in groups.items():
                if name == "joint":
                    continue
                samples = evaluation_rows(cases)
                require(samples.keys() == expected, "Native policy evaluation windows differ")
                entry["native_policy_results"].setdefault(name, {})[MODE_LABELS[mode]] = dict(
                    on_time=sum(r["joint"] for r in samples.values()), windows=len(samples),
                    both_median_us=median(max(r["end_report"], r["end_peer"]) for r in samples.values()))
        matched.append(entry)
    return matched


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("prior", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("board", choices=("stm32", "esp32"))
    parser.add_argument("action", choices=("run", "replay"))
    parser.add_argument("--tag", default="v1")
    parser.add_argument("--reuse-tag", help="Reuse intact resets from a prior restored acquisition.")
    parser.add_argument("--reuse-stock-tag", help="Reuse the verified Zephyr arm of an interrupted matrix.")
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--driver-reference", type=Path, help="Existing ESP32 archive for a serial-driver comparison.")
    comparison.add_argument("--live-reference", type=Path, help="Same-board archive with the nominal CPU estimates.")
    comparison.add_argument("--workload-matrix", action="store_true", help="Run the frozen multi-workload comparison.")
    parser.add_argument("--matrix-reference", type=Path, help="Reuse the native arms of a verified matrix acquisition.")
    parser.add_argument("--matrix-reference-tag", default="v1", help="Tag of the verified reference acquisition.")
    parser.add_argument("--fit-background", action="store_true", help="Check background content across frame boundaries.")
    parser.add_argument("--stm32-dma", action="store_true", help="Verify DMA and UART completion for each frame.")
    parser.add_argument("--uart-bursts", action="store_true", help="Verify up to four logical frames per MeldRT transfer.")
    parser.add_argument("--record-wire", action="store_true", help="Bind slack-aware arbitration of published results.")
    parser.add_argument("--uart-start-guard", action="store_true", help="Bind the foreground start reservation intervention.")
    parser.add_argument("--uart-first-ready", action="store_true", help="Bind the bounded first-record reservation.")
    parser.add_argument("--uart-observed-ready", action="store_true", help="Bind the measured first-record forecast.")
    parser.add_argument("--phase-admission", action="store_true", help="Bind deadline-aware overload admission.")
    parser.add_argument("--prefix-gap", action="store_true", help="Bind peer-to-report prefix resumption.")
    parser.add_argument("--paired-q7", action="store_true", help="Bind the same paired Q7 convolution in all ESP32 builds.")
    parser.add_argument("--threadx", action="store_true", help="Include the native STM32 ThreadX arm.")
    parser.add_argument("--stm32-freertos", action="store_true", help="Include the native STM32 FreeRTOS arm.")
    parser.add_argument("--candidate-only", action="store_true", help="Run a two-mode scheduler intervention.")
    parser.add_argument("--fit-only", action="store_true", help="Measure only the fitted-frame MeldRT policy.")
    parser.add_argument("--incremental-only", action="store_true", help="Remeasure only incremental MeldRT with matched controls.")
    opts = parser.parse_args()
    pilot = Path("/home/leon/esp32-pilot")
    base, prior, root = (p.resolve() for p in (opts.base, opts.prior, opts.root))
    if (socket.gethostname().split(".")[0] != "leon" or not opts.tag.isalnum() or not opts.matrix_reference_tag.isalnum()
            or not all(pilot in path.parents for path in (base, prior, root))):
        raise ValueError("Use the persistent leon experiment directory")
    if opts.reuse_tag and (opts.action != "run" or (opts.board == "stm32" and not opts.workload_matrix)
                           or not opts.reuse_tag.isalnum() or opts.reuse_tag == opts.tag):
        parser.error("--reuse-tag requires a new same-board acquisition")
    if opts.reuse_stock_tag and (
            opts.action != "run" or not opts.workload_matrix or opts.matrix_reference or opts.reuse_tag
            or not opts.reuse_stock_tag.isalnum() or opts.reuse_stock_tag == opts.tag):
        parser.error("--reuse-stock-tag requires a new, matched board matrix acquisition")
    reference_path = opts.driver_reference or opts.live_reference
    reference = reference_path.resolve() if reference_path else None
    if reference and (pilot not in reference.parents or reference == root):
        parser.error("The comparison requires a separate archive on leon")
    if opts.driver_reference and opts.board != "esp32":
        parser.error("--driver-reference requires ESP32")
    if opts.fit_background and not opts.live_reference:
        parser.error("--fit-background requires the matched live-task comparison")
    if opts.stm32_dma and (opts.board != "stm32" or not (opts.live_reference or opts.workload_matrix)):
        parser.error("--stm32-dma requires a matched STM32 acquisition")
    matrix_reference = opts.matrix_reference.resolve() if opts.matrix_reference else None
    if matrix_reference and (not opts.workload_matrix or matrix_reference == root or pilot not in matrix_reference.parents):
        parser.error("--matrix-reference requires a separate matched matrix archive on leon")
    if opts.fit_only and (not opts.workload_matrix or opts.candidate_only):
        parser.error("--fit-only requires the adaptive-frame matrix")
    if opts.incremental_only and (not matrix_reference or opts.fit_only or opts.candidate_only):
        parser.error("--incremental-only requires the matched incremental matrix archive")
    subset_mode = FIT_FRAME if opts.fit_only else INCREMENTAL if opts.incremental_only else None
    if opts.threadx and (opts.board != "stm32" or not opts.workload_matrix
                         or (matrix_reference and subset_mode is None)):
        parser.error("--threadx requires a fresh same-board STM32 matrix")
    if opts.stm32_freertos and (opts.board != "stm32" or not opts.workload_matrix
                              or (matrix_reference and subset_mode is None)
                              or opts.candidate_only):
        parser.error("--stm32-freertos requires a full same-board STM32 matrix")
    src = prior / "source/tools"
    sys.path[:0] = list(map(str, (src, src/"stm32_iot_workloads/f4_swd", src/"stm32_iot_workloads/esp32_mixed")))
    from acquire import openocd, tclpath
    from run_mixed_on_leon import FLASH, stm32_program, stm32_uid_guard
    from scheduler_trial import board_session, freeze, read, require, sha
    from zephyr.run_trial import symbols

    offline = opts.action == "replay"
    run = root / f"runs/{opts.board}-{opts.tag}"
    if not offline:
        run.mkdir(parents=True)
    matrix_path = root/f"build/matrix/{opts.board}/matrix.json"
    matrix = read(matrix_path) if opts.workload_matrix else None
    wire_baud = matrix.get("wire_baud", 115200) if matrix else 115200
    if wire_baud != 115200:
        require(wire_baud == 230400 and (matrix.get("phase_sweep") is True
                                        or matrix.get("release_handoff") is True),
                "Unsupported UART rate for this workload")
        require(f"#define MELDRT_WIRE_BAUD {wire_baud}" in (matrix_path.parent/"mixed_inputs.h").read_text().splitlines(),
                "The firmware input header does not match the requested UART rate")
    timed = matrix and matrix.get("arrival_clock") == "absolute-ms"
    pipelined = timed and matrix.get("successor_prefix") is True
    early_release = timed and matrix.get("early_peer_release") is True
    streaming = early_release and matrix.get("tx_streaming") is True
    checkpoint = streaming and matrix.get("checkpoint_boundary") is True
    reserved = checkpoint and matrix.get("reserve_checkpoint") is True
    release_handoff = reserved and matrix.get("release_handoff") is True
    guarded = reserved and matrix.get("cross_batch_uart") is True
    if opts.candidate_only and (not reserved or opts.threadx or matrix_reference or opts.reuse_stock_tag):
        parser.error("--candidate-only requires the prerelease intervention matrix")
    adaptive = guarded and matrix.get("adaptive_frames") is True
    incremental = streaming and matrix.get("incremental_results") is True
    progress = incremental and matrix.get("runtime_progress") is True
    phases = progress and matrix.get("phase_sweep") is True
    if opts.fit_only and not adaptive:
        parser.error("--fit-only requires a frozen adaptive-frame workload")
    if opts.incremental_only and not incremental:
        parser.error("--incremental-only requires a frozen incremental workload")
    if opts.uart_bursts and not incremental:
        parser.error("--uart-bursts requires a frozen incremental workload")
    if opts.uart_start_guard and not (opts.uart_bursts and phases and opts.incremental_only):
        parser.error("--uart-start-guard requires the phased candidate-only comparison")
    if opts.uart_first_ready and not (opts.uart_bursts and phases and not opts.uart_start_guard):
        parser.error("--uart-first-ready requires a phased candidate with burst framing and its own reservation")
    if opts.uart_observed_ready and not opts.uart_first_ready:
        parser.error("--uart-observed-ready requires --uart-first-ready")
    if release_handoff:
        require(not (guarded or incremental or pipelined) and all(p.get("release_handoff") for p in matrix["profiles"]),
                "Release handoff requires a complete buffered checkpoint matrix")
    if matrix and matrix.get("release_handoff_only"):
        require(release_handoff and opts.candidate_only, "Release-only mode requires the matched checkpoint intervention")
    feasible_wire = matrix and matrix.get("feasible_wire") is True
    if feasible_wire:
        require(release_handoff or progress, "Feasible-frame ordering requires a supported runtime matrix")
    slack_wire = matrix and matrix.get("slack_wire") is True
    if opts.record_wire:
        require(incremental and opts.incremental_only and feasible_wire and opts.uart_bursts and not slack_wire,
                "Record wire arbitration requires the matched incremental intervention")
    if slack_wire:
        require(release_handoff and feasible_wire and opts.candidate_only,
                "Slack-aware ordering requires the buffered release intervention")
    if opts.paired_q7 and not ((phases or release_handoff) and opts.board == "esp32" and matrix["engine"] == "NNoM v0.4.1"):
        parser.error("--paired-q7 requires an ESP32 NNoM comparison")
    if opts.phase_admission and not (phases and (opts.incremental_only or opts.paired_q7 or wire_baud != 115200)):
        parser.error("--phase-admission requires a phased intervention or the matched paired-Q7 comparison")
    if opts.prefix_gap and not (phases and opts.phase_admission and opts.incremental_only):
        parser.error("--prefix-gap requires the matched incremental intervention")
    record = (PHASE_RECORD if phases else PROGRESS_RECORD if progress else INCREMENTAL_RECORD if incremental
              else FITTED_FRAME_RECORD if adaptive else PREVIOUS_FRAME_RECORD if guarded
              else RELEASE_HANDOFF_RECORD if release_handoff
              else RESERVED_CHECKPOINT_RECORD if reserved else CHECKPOINT_RECORD if checkpoint
              else PIPELINED_RECORD if pipelined else TIMED_RECORD if timed else RECORD)
    acoustic = matrix and matrix["engine"] in ("TFLM + CMSIS-NN", "TFLM + ESP-NN")
    inputs = matrix_path.parent if acoustic else prior/"build/mixed"
    cfg = read(inputs/"inputs.json")
    gold = {image:(digest, margin) for image, _, _, digest, margin in
            (map(int, line.split()) for line in (inputs/"oracle.txt").read_text().splitlines())}
    unit = read(prior/f"{opts.board}-calibration.json")["unit_us"]
    resets = (1, 2, 3)
    if matrix:
        require(matrix["board"] == opts.board
                and matrix["input_sha256"] == sha(inputs/"inputs.json")
                and matrix["oracle_sha256"] == sha(inputs/"oracle.txt")
                and matrix["training"] == cfg["training"] and matrix["evaluation"] == cfg["evaluation"]
                and tuple(matrix["resets"]) == resets, "Frozen matrix inputs or resets differ")
        unit = matrix["unit_us"]
        require(not incremental or (not checkpoint and all(p.get("incremental_results") for p in matrix["profiles"])),
                "Incremental workload manifest mixes record formats")
    mixed = matrix and matrix.get("mixed_arrivals") is True
    mixed_deadlines = mixed and matrix.get("mixed_deadlines") is True
    default_sequence = cfg["training"] + cfg["evaluation"]
    sequence = matrix["sequence"] if mixed else default_sequence
    if mixed:
        require(reserved and len(sequence) == 10 and sequence[:len(cfg["training"])] == cfg["training"]
                and set(sequence[len(cfg["training"]):]) == set(cfg["evaluation"]),
                "Mixed-arrival sequence differs from the frozen input split or record format")
    variants = ("joint",) if opts.driver_reference else ("joint-stock", "joint")
    native = "rtthread" if opts.board == "stm32" else "freertos"
    native_variants = (native, "threadx") if opts.threadx else (native,)
    if opts.stm32_freertos:
        native_variants += ("freertos-f4",)
    if matrix:
        variants += native_variants
    if matrix_reference or opts.candidate_only:
        variants = ("joint",)
    builds = {name:root/f"build/{opts.board}-{name}" for name in variants}
    images, configs = {}, {}
    def configured_options(path):
        return dict(line.split("=", 1) for line in path.read_text().splitlines()
                    if line.startswith("CONFIG_"))

    for variant, build in builds.items():
        subprocess.run(["sha256sum", "--status", "-c", build/"SHA256SUMS"], check=True)
        if opts.paired_q7:
            require(" T __wrap_local_convolve_HWC_q7_nonsquare\n" in (build/"symbols.txt").read_text(),
                    f"{variant} does not contain the matched Q7 path")
        if variant in native_variants:
            images[variant] = (sha(build/"workload.bin") if opts.board == "stm32" else
                               {p.name:sha(p) for p in sorted((build/"images").glob("*.bin"))})
            continue
        images[variant] = sha(build/"zephyr/zephyr.bin")
        configs[variant] = configured_options(build/"zephyr/.config")
    expected = {"CONFIG_MELDRT_RUST_SCHEDULER", "CONFIG_MELDRT_RUNTIME_STAGE", "CONFIG_MELDRT_JOINT_SCHED"}
    joint = configs["joint"]
    require(all(joint.get(key) == "y" for key in expected)
            and joint.get("CONFIG_SMP") != "y" and joint.get("CONFIG_TIMESLICING") != "y"
            and joint.get("CONFIG_UART_INTERRUPT_DRIVEN") == "y", "Kernel or acquisition settings differ")
    if opts.driver_reference:
        build_before = reference/"build/esp32-joint"
        config_after = builds["joint"]/"zephyr/.config"
        require((build_before/"zephyr/.config").read_bytes() == config_after.read_bytes(),
                "The driver comparison needs identical Kconfig")
        require(" T meldrt_uart_tx_wait_irq\n" in (builds["joint"]/"symbols.txt").read_text(),
                "The IRQ completion path is absent")
    elif matrix_reference:
        previous = matrix_reference/f"build/{opts.board}-joint/zephyr/.config"
        require(configured_options(previous) == joint, "Matrix candidate settings differ from the reference")
    elif not opts.candidate_only:
        normal = configs["joint-stock"]
        require({key for key in normal.keys() | joint.keys() if normal.get(key) != joint.get(key)} == expected,
                "Baseline and candidate Kconfig differ outside the scheduler")
    if opts.live_reference:
        for variant in builds:
            previous = configured_options(reference/f"build/{opts.board}-{variant}/zephyr/.config")
            additions = STM32_DMA_OPTIONS if opts.stm32_dma else {}
            require(not previous.keys() & additions.keys() and {**previous, **additions} == configs[variant],
                    "Effective Kconfig differs outside the declared transport changes")
    if matrix and opts.stm32_dma:
        require(all(joint.get(name) == value for name, value in STM32_DMA_OPTIONS.items()),
                "Matrix DMA build has different effective transport settings")

    def cases(variant):
        if matrix:
            profiles = matrix["profiles"]
            if variant == "joint":
                if incremental:
                    policies = (INCREMENTAL,) if opts.incremental_only else (5, RECORDS_ONLY, INCREMENTAL)
                elif adaptive:
                    policies = (FIT_FRAME,) if opts.fit_only else (PREVIOUS_FRAME_GUARD, DEADLINE_LOOKAHEAD, FIT_FRAME)
                elif mixed_deadlines:
                    policies = (PREVIOUS_FRAME_GUARD, DEADLINE_LOOKAHEAD)
                elif guarded and matrix.get("guard_only"):
                    policies = (PREVIOUS_FRAME_GUARD,)
                elif guarded:
                    policies = (BRANCH_CHECKPOINT, PREVIOUS_FRAME_GUARD)
                elif mixed:
                    policies = (5, RESERVED_CHECKPOINT, BRANCH_CHECKPOINT)
                elif release_handoff:
                    policies = (RELEASE_HANDOFF,) if matrix.get("release_handoff_only") else (5, RESERVED_CHECKPOINT, RELEASE_HANDOFF)
                elif reserved:
                    policies = (5, RESERVED_CHECKPOINT)
                elif checkpoint:
                    policies = (5, NO_CHECKPOINT)
                else:
                    policies = (5, DRAIN) if streaming else (5, AFTER_BRANCH) if early_release else (5,)
            else:
                policies = (0, 1, 4)
            if timed:
                for mode in policies:
                    for profile, work in enumerate(profiles):
                        for image in sequence:
                            yield mode, image, int(bool(work["telemetry_bytes"])), profile
                return
            count = len(profiles) * len(policies)
            for i, image in enumerate(cfg["training"] + cfg["evaluation"]):
                for step in range(count):
                    mix = (i + step) % count
                    profile = mix % len(profiles)
                    yield policies[mix // len(profiles)], image, int(bool(profiles[profile]["telemetry_bytes"])), profile
            return
        if variant == "joint":
            initial, count = 5, 1
        elif opts.live_reference:
            initial, count = 4, 1
        else:
            initial, count = 0, 5
        for i, image in enumerate(cfg["training"] + cfg["evaluation"]):
            for step in range(4 * count):
                mix = (i + step) % (4 * count)
                yield initial + mix // 4, image, mix % 2, mix // 2 % 2

    protocol = dict(images=images, oracle=sha(inputs/"oracle.txt"), inputs=sha(inputs/"inputs.json"),
                    budget_unit_us=unit, resets=list(resets),
                    plan={key:[list(case) for case in cases(key)] for key in builds})
    if wire_baud != 115200:
        protocol["wire_baud"] = wire_baud
    if opts.fit_background:
        protocol["fit_background"] = True
    if opts.stm32_dma:
        protocol["uart_transport"] = "stm32-usart2-dma-tc"
        protocol["transport_kconfig_additions"] = STM32_DMA_OPTIONS
    if opts.uart_bursts:
        protocol["uart_burst_frames"] = 4
    if opts.uart_start_guard:
        require(" T meldrt_joint_first_result_delay\n" in (builds["joint"]/"symbols.txt").read_text(),
                "The foreground start reservation is absent from the candidate")
        protocol["uart_start_guard"] = True
    if opts.uart_first_ready:
        require(" T meldrt_joint_first_ready_delay\n" in (builds["joint"]/"symbols.txt").read_text(),
                "The first-record reservation is absent from the candidate")
        protocol["uart_first_ready"] = True
    if opts.uart_observed_ready:
        protocol["uart_observed_ready"] = True
    if opts.phase_admission:
        protocol["phase_admission"] = True
    if opts.prefix_gap:
        require(" T meldrt_joint_resume_report_prefix\n" in (builds["joint"]/"symbols.txt").read_text(),
                "Peer-to-report prefix resumption is absent from the candidate")
        protocol["prefix_gap"] = True
    if release_handoff:
        require(" T meldrt_joint_grant_released_successor\n" in (builds["joint"]/"symbols.txt").read_text(),
                "Release-time handoff is absent from the candidate")
        protocol["release_handoff"] = True
    if feasible_wire:
        if opts.record_wire:
            frame_picker = "meldrt_joint_pick_record_stream_frame"
        elif slack_wire:
            frame_picker = "meldrt_joint_pick_slack_stream_frame"
        else:
            frame_picker = "meldrt_joint_pick_feasible_stream_frame"
        require(f" T {frame_picker}\n" in (builds["joint"]/"symbols.txt").read_text(),
                "Feasible-frame ordering is absent from the candidate")
        protocol["feasible_wire"] = True
    if opts.record_wire:
        protocol["record_wire"] = True
    if slack_wire:
        protocol["slack_wire"] = True
    if opts.paired_q7:
        protocol["paired_q7"] = True
    if matrix:
        protocol["workload_matrix"] = sha(matrix_path)
    reused = []
    if matrix_reference:
        label = f"{opts.board}-{opts.matrix_reference_tag}"
        previous_run = matrix_reference/f"runs/{label}"
        previous_protocol = read(previous_run/"protocol.json")
        previous_records = previous_run/"records.json"
        archive_names = (f"{opts.board}-runs.tar.gz", f"{label}-runs.tar.gz")
        previous_plan = previous_protocol["plan"]["joint"]
        if subset_mode is not None:
            previous_plan = [case for case in previous_plan if case[0] == subset_mode]
            build = matrix_reference / "build"
            require((build/f"{label}-verified").is_file()
                    and sha(build/f"matrix/{opts.board}/mixed_inputs.h") == sha(matrix_path.parent/"mixed_inputs.h"),
                    "The intervention requires identical workload setup and completed original replay")
            with tarfile.open(build/f"{label}-runs.tar.gz") as archive:
                for path in (previous_run/"protocol.json", previous_records):
                    member = f"runs/{label}/{path.name}"
                    require(archive.extractfile(member).read() == path.read_bytes(),
                            "Expanded baseline records differ from the persistent archive")
        require(any((matrix_reference/"build"/name).is_file() for name in archive_names)
                and protocol.get("paired_q7") == previous_protocol.get("paired_q7")
                and protocol.get("wire_baud") == previous_protocol.get("wire_baud")
                and all(protocol[key] == previous_protocol[key] for key in
                        ("oracle", "inputs", "budget_unit_us", "resets", "workload_matrix"))
                and protocol["plan"]["joint"] == previous_plan
                and (not opts.stm32_dma or previous_protocol.get("uart_transport") == protocol.get("uart_transport")),
                "Only same-matrix native records can be reused")
        reused = [row for row in read(previous_records) if row["deployment"] != "joint"
                  or (subset_mode is not None and row["mode"] != subset_mode)]
        expected_reuse = {"joint-stock", *native_variants, "joint"} if subset_mode is not None else {"joint-stock", native}
        require({row["deployment"] for row in reused} == expected_reuse, "Missing existing baseline arms")
        protocol["reused_matrix"] = dict(protocol=sha(previous_run/"protocol.json"), records=sha(previous_records))
    reference_run = reference/f"runs/{opts.board}-v1" if reference else None
    if opts.live_reference:
        before = read(reference_run/"protocol.json")
        require(all(protocol[k] == before[k] for k in ("oracle", "inputs", "budget_unit_us", "resets"))
                and protocol["plan"]["joint"] == before["plan"]["joint"]
                and sorted(protocol["plan"]["joint-stock"]) ==
                sorted(case for case in before["plan"]["joint-stock"] if case[0] == 4),
                "The live-cost tasks or limits differ from the nominal-cost run")
        protocol["nominal_cost_protocol"] = sha(reference_run/"protocol.json")
    samples = []

    def prior_stock(expected):
        if not opts.reuse_stock_tag:
            return None
        stem = f"{opts.board}-{opts.reuse_stock_tag}"
        source = root / "runs" / stem
        archive = root / "build" / f"{stem}-runs.tar.gz"
        saved = read(source / "protocol.json")
        require(archive.is_file()
                and all(value == saved.get(key) for key, value in expected.items()
                        if key not in ("images", "plan"))
                and saved["images"]["joint-stock"] == images["joint-stock"]
                and saved["plan"]["joint-stock"] == expected["plan"]["joint-stock"],
                "The previous Zephyr arm used a different board, firmware, or workload")
        freeze(run / "stock-reuse.json", dict(from_run=stem, archive_sha256=sha(archive),
               protocol_sha256=sha(source / "protocol.json"), firmware=images["joint-stock"]))
        return source

    def collect(words, packets, variant, reset, first_job):
        scenarios = list(cases(variant))
        require(len(words) == len(scenarios) and len(packets) == len(scenarios),
                "Acquisition did not return every frozen case")
        previous = None
        for offset, (scenario, witness, received) in enumerate(zip(scenarios, words, packets)):
            position = offset % len(sequence)
            work = matrix["profiles"][scenario[-1]] if matrix else None
            if mixed:
                work = dict(work, telemetry_delay_ms=work["telemetry_pattern_ms"][position % 4])
            if mixed_deadlines and position % 2:
                work = dict(work, report_due=work["tight_report_due"], peer_due=work["relaxed_peer_due"])
            if phases and position % 2:
                work = dict(work, report_due=work["alternate_report_due"], peer_due=work["alternate_peer_due"],
                            peer_delay_ms=work["alternate_peer_delay_ms"], telemetry_delay_ms=work["alternate_telemetry_delay_ms"])
            row = validate(witness, (first_job + offset, *scenario), cfg, gold, unit, received, require,
                           fit_background=opts.fit_background, workload=work, wire_baud=wire_baud,
                           prefix_gap=opts.prefix_gap)
            if mixed:
                row["position"] = position
            if opts.stm32_dma and variant not in native_variants:
                frames_per_transfer = 4 if opts.uart_bursts and variant == "joint" else 1
                frames_sent = [row[f"frames_{role}"] for role in ROLES]
                minimum = sum((n + frames_per_transfer - 1) // frames_per_transfer for n in frames_sent)
                require(row["irq_count"] % 2 == 0 and minimum <= row["irq_count"] // 2 <= sum(frames_sent),
                        "DMA and transmission completions do not account for the logical frames")
            if matrix:
                row["deployment"] = variant
            if streaming:
                row["previous_wire_overlap_us"] = 0
            if row.get("carried_from"):
                require(previous is not None and previous["job"] == row["carried_from"]
                        and (row["profile"], row["mode"]) == (previous["profile"], previous["mode"])
                        and previous["branch"] == 1,
                        "Peer work crossed a phase or lacks its report checkpoint")
            if timed and previous and (row["profile"], row["mode"]) == (previous["profile"], previous["mode"]):
                interval = (row["arrival_ms"] - previous["arrival_ms"]) & 0xffffffff
                profile = work
                period = profile["period_ms"]
                burst = profile.get("short_interval_ms", profile.get("burst_interval_ms", 0))
                if mixed:
                    period = profile["interval_pattern_ms"][(position - 1) % 4]
                elif burst:
                    period = burst if position % 2 else 2 * period - burst
                require(interval == period, "Arrival schedule changed within the stream")
                if streaming:
                    start = interval * 1000 + row["release_report"]
                    require(start + 2000 >= max(previous["cpu_report"], previous["cpu_peer"]),
                            "A batch reused an inference worker before its preceding job ended")
                    lag = max(previous["end_" + role] for role in ROLES) - start
                    row["previous_wire_overlap_us"] = max(0, lag - 2000)
                    if row["mode"] == DRAIN:
                        require(row["previous_wire_overlap_us"] == 0,
                                "Drain control started before previous transmissions ended")
                if row.get("carried_from"):
                    begin = interval * 1000 + row["start_peer"]
                    finish = interval * 1000 + row["cpu_peer"]
                    require(max(previous["start_report"], previous["queue_peer"]) <= begin + 2000
                            and finish <= previous["cpu_report"] + 2000,
                            "Carried peer did not run at a safe checkpoint within the preceding report")
            if pipelined:
                row["prefix_overlap_us"] = 0
                if row["prefix_us"]:
                    require(previous is not None
                            and (row["mode"], row["profile"]) == (previous["mode"], previous["profile"]),
                            "Prefetch crossed between independent streams")
                    start = ((row["prefix_start_ms"] - previous["arrival_ms"]) & 0xffffffff) * 1000
                    release = ((row["arrival_ms"] - previous["arrival_ms"]) & 0xffffffff) * 1000
                    end = start + row["prefix_us"]
                    prev_cpu_end = max(previous["cpu_report"], previous["cpu_peer"])
                    prev_wire_end = max(previous["end_" + role] for role in ROLES)
                    latest_start = max(prev_wire_end, release) if matrix.get("prefetch_at_release") else prev_wire_end
                    require(max(release, prev_cpu_end - 2000) <= start < 2_000_000
                            and start <= latest_start + 2000 and end <= release + row["stage"] + 2000,
                            "Prefix timing disagrees with the scheduled arrival and preceding jobs")
                    # Both the arrival clock and absolute prefix start are in whole milliseconds.
                    row["prefix_overlap_us"] = max(0, min(end, prev_wire_end) - start - 2000)
                else:
                    require(row["prefix_start_ms"] == 0, "Prefix start lacks an inference observation")
            previous = row
            samples.append(dict(row, reset=reset))
        print(f"{opts.board} {variant} reset {reset} verified", flush=True)

    if opts.board == "stm32":
        binding = read(base/"runs/f4-zephyr-tflm-v1/protocol.json")
        original, uid = binding["original_flash"], binding["uid"]
        if matrix_reference:
            receipt = next(previous_run.glob("connection-*/restored.json"))
            require((previous_protocol["board_uid"], previous_protocol["original_flash"]) == (uid, original)
                    and read(receipt)["flash_sha256"] == sha(receipt.parent/"after.bin") == original,
                    "Existing STM32 native arms use a different board or restoration")
        if opts.live_reference:
            receipt = next(reference_run.glob("connection-*/restored.json"))
            require(before["board_uid"] == uid and before["original_flash"] == original
                    and read(receipt)["flash_sha256"] == sha(receipt.parent/"after.bin") == original,
                    "The nominal-cost STM32 board or restoration differs")
        guard = stm32_uid_guard(uid)
        protocol.update(board_uid=uid, original_flash=original)
        freeze(run/"protocol.json", protocol)
        stock = prior_stock(protocol)
        if stock:
            receipt = next(stock.glob("connection-*/restored.json"))
            require(read(receipt)["flash_sha256"] == sha(receipt.parent / "after.bin") == original,
                    "Previous STM32 original Flash was not read back after restoration")

        resume = {}
        if opts.reuse_tag:
            label = f"stm32-{opts.reuse_tag}"
            prior_run = root / "runs" / label
            archive_path = root / "build" / f"{label}-runs.tar.gz"
            receipt = next(prior_run.glob("connection-*/restored.json"))
            require(read(prior_run/"protocol.json") == protocol
                    and read(receipt)["flash_sha256"] == sha(receipt.parent/"after.bin") == original,
                    "The previous STM32 protocol or restoration differs")
            with tarfile.open(archive_path) as archive:
                def require_archived(path):
                    member = f"runs/{label}/{path.relative_to(prior_run)}"
                    with archive.extractfile(member) as saved:
                        require(saved.read() == path.read_bytes(), f"Previous evidence differs: {path.name}")

                for path in (prior_run/"protocol.json", receipt, receipt.parent/"after.bin"):
                    require_archived(path)
                for variant in builds:
                    for reset in resets:
                        stem = prior_run/f"{variant}-{reset}"
                        binary = stem.with_suffix(".bin")
                        signature = stem.with_suffix(".json")
                        if not signature.is_file():
                            continue
                        require(read(signature) == dict(raw=sha(binary), firmware=images[variant]),
                                "The previous STM32 reset used a different firmware or digest")
                        for path in (binary, signature, stem.with_suffix(".log")):
                            require_archived(path)
                        resume[variant, reset] = stem
            freeze(run/"resume.json", dict(archive_sha256=sha(archive_path), from_run=label,
                                          reused=[list(key) for key in sorted(resume)]))

        def stm32():
            for variant, build in builds.items():
                origin = stock if variant == "joint-stock" else None
                image = build/("workload.bin" if variant in native_variants else "zephyr/zephyr.bin")
                layout = symbols(build/"symbols.txt")
                req, width = layout["request"]
                addr, size = layout["joint_rows"]
                stack, pc = struct.unpack_from("<II", image.read_bytes())
                require(width == 20 and size == (72 if incremental else 120) * record.size and pc & 1
                        and FLASH <= (pc & ~1) < FLASH + image.stat().st_size and
                        0x20000000 < stack <= 0x20020000 and
                        0x20000000 <= req <= 0x20020000 - width and
                        0x20000000 <= addr <= 0x20020000 - size, "STM32 workload layout differs")
                if acoustic:
                    model = root/"build/acoustic-runtime/asc.tflite"
                    offset = layout["f4_asc_model"][0] - FLASH
                    require(sha(model) == matrix["model_sha256"] and offset >= 0
                            and image.read_bytes()[offset:offset + model.stat().st_size] == model.read_bytes(),
                            "The linked acoustic model differs from the frozen input")
                if opts.stm32_dma and variant not in native_variants:
                    buffer, capacity = layout["tx_dma_frame"]
                    frames_per_transfer = 4 if opts.uart_bursts and variant == "joint" else 1
                    require(capacity == frames_per_transfer * FRAME_BYTES and buffer % 4 == 0
                            and 0x20000000 <= buffer <= 0x20020000 - capacity,
                            "DMA transmit buffer must be aligned and accessible to DMA1")
                if not offline and not origin and any((variant, r) not in resume for r in resets):
                    stm32_program(image, run/f"{variant}-program.log", uid)
                for reset in resets:
                    boot = 6124200 + (1000 if matrix else 100) * reset
                    stem = run/f"{variant}-{reset}"
                    raw = stem.with_suffix(".bin")
                    previous = origin / stem.name if origin else resume.get((variant, reset))
                    if previous:
                        binary = previous.with_suffix(".bin")
                        require(read(previous.with_suffix(".json")) ==
                                dict(raw=sha(binary), firmware=images[variant]),
                                "The previous STM32 capture has a different firmware or digest")
                        for suffix in (".bin", ".log"):
                            os.link(previous.with_suffix(suffix), stem.with_suffix(suffix))
                    elif not offline:
                        read_uart_rate = "mdw 0x40004408 1; " if wire_baud != 115200 else ""
                        openocd(stem.with_suffix(".log"),
                                f"reset halt; {guard}verify_image {tclpath(image)} {hex(FLASH)} bin; "
                                f"mww {hex(req+4)} {boot}; mww {hex(req+16)} {unit}; "
                                f"resume; wait_halt 200000; {read_uart_rate}dump_image {tclpath(raw)} {hex(addr)} {size}",
                                timeout=220, work_size=0)
                    freeze(stem.with_suffix(".json"), dict(raw=sha(raw), firmware=images[variant]))
                    rows = [words for words in record.iter_unpack(raw.read_bytes()) if words[0]]
                    collect(rows, [None] * len(rows), variant, reset, boot)

        if offline:
            stm32()
        else:
            with board_session(run, original, uid):
                backup = next(run.glob("connection-*/before.bin"))
                try:
                    stm32()
                finally:
                    stm32_program(backup, run/"restore.log", uid)
        receipt = next(run.glob("connection-*/restored.json"))
        require(read(receipt)["flash_sha256"] == sha(receipt.parent/"after.bin") == original,
                "STM32 full Flash restoration differs")
    else:
        from run_esp32_followup import Board, read_raw_capture, verified
        from run_serial_peer import restore_binding

        parent = base/"runs/esp32-mixed-tinyml-espnn-v1"
        mac = read(parent/"registration.json")["board_mac"]
        original = read(parent/"restoration.json")["original_flash_sha256"]
        protocol.update(board_mac=mac, original_flash=original)
        restoration = dict(original_flash_sha256=original, verified=True)
        if matrix_reference:
            require((previous_protocol["board_mac"], previous_protocol["original_flash"]) == (mac, original)
                    and read(previous_run/"restoration.json") == restoration,
                    "Existing ESP32 native arms use a different board or restoration")
        if reference:
            before = read(reference_run/"protocol.json")
            require(all(protocol[k] == before[k] for k in ("board_mac", "original_flash", "oracle", "inputs",
                                                            "budget_unit_us", "resets"))
                    and protocol["plan"]["joint"] == before["plan"]["joint"]
                    and read(reference_run/"restoration.json") == restoration, "Prior driver run is incompatible")
            if opts.driver_reference:
                protocol["previous_driver_protocol"] = sha(reference_run/"protocol.json")
        freeze(run/"protocol.json", protocol)
        stock = prior_stock(protocol)
        if stock:
            require(read(stock / "restoration.json") == restoration,
                    "Previous ESP32 original Flash was not read back after restoration")
        reuse = root/f"runs/esp32-{opts.reuse_tag}" if opts.reuse_tag else None
        if reuse:
            require(read(reuse/"protocol.json") == protocol and read(reuse/"restoration.json") == restoration,
                    "The previous acquisition has a different protocol or unverified restoration")

        def esp32(board=None):
            for variant, build in builds.items():
                target = run/variant
                firmware = target/"images"
                stock_origin = stock / variant if stock and variant == "joint-stock" else None
                if board is not None:
                    firmware.mkdir(parents=True)
                    if variant == native:
                        for name in images[variant]:
                            (firmware/name).symlink_to(build/"images"/name)
                    else:
                        (firmware/"application.bin").symlink_to(build/"zephyr/zephyr.bin")
                    if stock_origin:
                        previous = stock_origin / "images"
                        require(sha(previous / "application.bin") == images[variant],
                                "The previous verified ESP32 Zephyr image differs")
                        verified(stock_origin, previous, mac)
                        for name in ("identity", "flash", "verify-before", "verify-after"):
                            os.link(stock_origin / f"{name}.log", target / f"{name}.log")
                    else:
                        parts = board.flash(target, firmware)
                identity = ({p.name:sha(p) for p in sorted(firmware.glob("*.bin"))} if variant == native
                            else sha(firmware/"application.bin"))
                require(identity == images[variant], "ESP32 application differs")
                if acoustic:
                    model = root/"build/acoustic-runtime/asc.tflite"
                    require(sha(model) == matrix["model_sha256"]
                            and (firmware/"application.bin").read_bytes().count(model.read_bytes()) == 1,
                            "The linked ESP32 acoustic model differs from the frozen input")
                for reset in resets:
                    origin = stock_origin or (reuse/variant if reuse else None)
                    if stock_origin:
                        require((stock_origin / f"reset{reset}.raw").is_file(),
                                "The previous ESP32 Zephyr arm did not finish every reset")
                    if origin and (origin/f"reset{reset}.raw").is_file():
                        previous_firmware = origin/"images"
                        previous_identity = ({p.name: sha(p) for p in sorted(previous_firmware.glob("*.bin"))}
                                             if variant == native else sha(previous_firmware/"application.bin"))
                        require(previous_identity == images[variant],
                                "The recorded reset used a different firmware")
                        verified(origin, previous_firmware, mac,
                                 logs=("identity.log", "flash.log", "verify-before.log"))
                        for suffix in ("raw", "jsonl"):
                            record = f"reset{reset}.{suffix}"
                            os.link(origin/record, target/record)
                        freeze(target/f"reuse{reset}.json", dict(from_run=origin.parent.name,
                               firmware=images[variant], raw=sha(target/f"reset{reset}.raw")))
                    elif board is not None:
                        capture = root/"source/tools/capture_esp32_uart.py" if wire_baud != 115200 else None
                        board.capture(target, reset, 205, stop="JT DONE", monotonic_clock=True, capture_script=capture)
                    read_raw_capture(target, reset)
                    words, packets = read_uart_cases(target/f"reset{reset}.raw", require, streaming=streaming,
                                                     boot_prefix=wire_baud != 115200)
                    collect(words, packets, variant, reset, 1)
                if board is not None and not stock_origin:
                    board.verify(parts, target/"verify-after.log")
                verified(target, firmware, mac)

        if offline:
            esp32()
        else:
            device = Board(pilot, run, mac, "/dev/ttyUSB0")
            if wire_baud != 115200:
                device.env["IOTOSBENCH_CAPTURE_BAUD"] = str(wire_baud)
            with (pilot/"tm-sync-power.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                restore_binding(device, parent)
                try:
                    esp32(device)
                finally:
                    device.restore()
                    freeze(run/"restoration.json", dict(original_flash_sha256=device.backup_sha, verified=True))
        require(read(run/"restoration.json") == restoration,
                "ESP32 full Flash restoration differs")

    if matrix:
        result = summarize_matrix(samples + reused, matrix, require)
    elif opts.driver_reference:
        preceding = read(reference_run/"records.json")
        other_modes = [r for r in preceding if r["mode"] != 5]
        old = read(reference_run/"summary.json")
        result = {}
        for profile, label in enumerate(("original_deadlines", "short_reply_deadline")):
            matched = [r for r in samples + other_modes if r["profile"] == profile]
            result[label] = dict(timer=old[label]["held_out"]["meldrt"],
                                 tx_done_irq=summarize_profile(matched, cfg, resets, require)["held_out"]["meldrt"])
    else:
        comparison_rows = samples
        if opts.live_reference:
            comparison_rows = samples + [r for r in read(reference_run/"records.json") if r["mode"] < 4]
        result = {label: summarize_profile([r for r in comparison_rows if r["profile"] == profile], cfg, resets, require)
                  for profile, label in enumerate(("original_deadlines", "short_reply_deadline"))}
    freeze(run/"records.json", samples)
    freeze(run/"summary.json", result)
    print(result, flush=True)


if __name__ == "__main__":
    main()
