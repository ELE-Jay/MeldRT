"""Freeze the workload and its hardware-specific budgets from prior development inputs."""

import argparse
import hashlib
import json
from pathlib import Path
import socket


WORKLOADS = (
    ("interactive", 1, (128, 64), 64, 0, 1, 1),
    ("interactive", 3, (128, 64), 64, 0, 1, 3),
    ("telemetry-burst", 1, (1536, 1152), 96, 1152, 1, 1),
    ("telemetry-burst", 3, (4608, 3456), 96, 3456, 1, 1),
    ("verification-cascade", 1, (896, 640), 128, 0, 1, 1),
    ("verification-cascade", 3, (896, 640), 128, 0, 3, 1),
)

EXPANDED_WORKLOADS = (
    ("stage-telemetry", 2, (3072, 2304), 96, 2304, 1, 1),
    ("stage-telemetry", 5, (7680, 5760), 96, 5760, 1, 1),
    ("dual-inference-batch", 2, (192, 96), 128, 0, 2, 2),
    ("dual-inference-batch", 5, (192, 96), 128, 0, 5, 5),
    ("bulk-peer", 2, (192, 96), 2304, 1152, 1, 1),
    ("bulk-peer", 5, (192, 96), 5760, 2880, 1, 1),
)

TIMED_WORKLOADS = (
    ("timer-telemetry", 2, (3072, 2304), 96, 1536, 1, 1),
    ("timer-telemetry", 6, (9216, 6912), 96, 4608, 1, 1),
    ("asynchronous-alarm", 2, (192, 96), 384, 384, 1, 1),
    ("asynchronous-alarm", 6, (192, 96), 1152, 1152, 1, 1),
    ("paced-inference", 2, (192, 96), 128, 0, 2, 2),
    ("paced-inference", 6, (192, 96), 128, 0, 6, 6),
)

PIPELINED_WORKLOADS = TIMED_WORKLOADS[-2:] + (
    ("sensor-burst", 2, (768, 576), 384, 1152, 1, 1),
    ("sensor-burst", 8, (3072, 2304), 1536, 4608, 1, 1),
    ("mixed-rate-inference", 2, (192, 96), 128, 576, 2, 2),
    ("mixed-rate-inference", 8, (768, 384), 512, 2304, 4, 6),
)

CAPACITY_WORKLOADS = TIMED_WORKLOADS[-2:] + (
    ("urgent-alert", 2, (384, 288), 1024, 384, 1, 2),
    ("urgent-alert", 10, (1920, 1440), 5120, 1920, 1, 4),
    ("urgent-control", 2, (1024, 768), 96, 1280, 2, 1),
    ("urgent-control", 10, (5120, 3840), 480, 6400, 4, 1),
)

RELEASE_WORKLOADS = (
    ("independent-alarm", 2, (384, 288), 96, 0, 1, 1),
    ("independent-alarm", 6, (1152, 864), 288, 0, 2, 3),
    ("alarm-during-telemetry", 2, (384, 288), 96, 768, 1, 1),
    ("alarm-during-telemetry", 6, (1152, 864), 288, 2304, 2, 3),
)

STREAM_WORKLOADS = RELEASE_WORKLOADS + (
    ("bursty-alarm", 8, (1536, 1152), 384, 0, 2, 4),
    ("bursty-report", 8, (1536, 1152), 384, 3072, 2, 4),
)

CHECKPOINT_WORKLOADS = STREAM_WORKLOADS[-2:] + (
    ("clustered-alarm", 4, (768, 576), 192, 0, 2, 2),
    ("clustered-alarm", 10, (1920, 1440), 480, 0, 3, 5),
    ("deferred-telemetry", 4, (768, 576), 192, 1024, 2, 2),
    ("deferred-telemetry", 10, (1920, 1440), 480, 3840, 3, 5),
)

MIXED_ARRIVAL_WORKLOADS = (
    ("alarm-burst-train", 3, (576, 432), 192, 0, 1, 2),
    ("alarm-burst-train", 12, (2304, 1728), 576, 0, 4, 6),
    ("staggered-telemetry", 3, (576, 432), 192, 768, 1, 2),
    ("staggered-telemetry", 12, (2304, 1728), 576, 4608, 4, 6),
)

MIXED_DEADLINE_WORKLOADS = (
    ("alternating-deadlines", 4, (768, 576), 384, 0, 2, 2),
    ("alternating-deadlines", 14, (2688, 1920), 960, 0, 4, 6),
    ("alternating-deadlines-telemetry", 4, (768, 576), 384, 1024, 2, 2),
    ("alternating-deadlines-telemetry", 14, (2688, 1920), 960, 4608, 4, 6),
)

OVERLAP_WORKLOADS = (
    ("compact-status", 6, (48, 99), 601, 0, 1, 2),
    ("compact-status", 18, (64, 157), 1747, 0, 3, 4),
    ("diagnostic-bursts", 6, (95, 149), 1003, 637, 1, 2),
    ("diagnostic-bursts", 18, (157, 187), 2691, 2961, 3, 4),
)

OVERLAP_STRESS_WORKLOAD = ("diagnostic-bursts", 24, (160, 187), 5149, 4361, 5, 6)

# The long variants emit a whole UART record for each completed model call.
INCREMENTAL_WORKLOADS = (
    ("condition-windows", 3, (192, 1152), 384, 384, 3, 2),
    ("condition-windows", 6, (192, 9216), 1152, 1152, 6, 3),
    ("alarm-evidence", 3, (192, 384), 1152, 576, 2, 3),
    ("alarm-evidence", 6, (192, 1920), 6912, 1152, 5, 6),
)

LATE_PEER_WORKLOADS = (
    ("late-alert", 3, (192, 576), 768, 0, 3, 2),
    ("late-alert", 6, (192, 1152), 1152, 0, 6, 3),
    ("burst-uplink", 3, (192, 2304), 2304, 576, 3, 3),
    ("burst-uplink", 6, (192, 9216), 4608, 1536, 6, 6),
)

PHASE_SWEEP_WORKLOADS = (
    ("alternating-alert", 4, (192, 1536), 1152, 0, 4, 3),
    ("alternating-alert", 8, (192, 4608), 1536, 0, 8, 4),
    ("bursty-gateway", 4, (192, 3840), 3072, 1536, 4, 4),
    ("bursty-gateway", 8, (192, 9216), 6144, 3072, 8, 8),
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wire_time(bytes_):
    return (bytes_ * 10_000_000 + 115_199) // 115_200


def write_profiles(output, binding, config, unit, expanded=False, timed=False, pipelined=False,
                   prefetch_at_release=False, families=None, capacity=False, early_release=False,
                   streaming=False, checkpoint=False, mixed_arrivals=False, mixed_deadlines=False,
                   overlap=False, overlap_stress=False, incremental=False, late_peer=False, phase_sweep=False):
    profiles = []
    overlap = overlap or overlap_stress
    mixed_deadlines = mixed_deadlines or overlap
    mixed_arrivals = mixed_arrivals or mixed_deadlines
    checkpoint = checkpoint or mixed_arrivals
    late_peer = late_peer or phase_sweep
    incremental = incremental or late_peer
    if incremental and (checkpoint or expanded):
        raise ValueError("Incremental records use the paced, independent inference workload")
    streaming = streaming or checkpoint or incremental
    early_release = early_release or streaming
    if early_release and (pipelined or prefetch_at_release or capacity):
        raise ValueError("Early-release workloads start with an unexecuted report prefix")
    prefetch_at_release = prefetch_at_release or capacity
    pipelined = pipelined or prefetch_at_release
    timed = timed or pipelined or early_release
    if phase_sweep:
        workloads = PHASE_SWEEP_WORKLOADS
    elif late_peer:
        workloads = LATE_PEER_WORKLOADS
    elif incremental:
        workloads = INCREMENTAL_WORKLOADS
    elif overlap:
        workloads = (OVERLAP_STRESS_WORKLOAD,) if overlap_stress else OVERLAP_WORKLOADS
    elif mixed_deadlines:
        workloads = MIXED_DEADLINE_WORKLOADS
    else:
        workloads = MIXED_ARRIVAL_WORKLOADS if mixed_arrivals else (
            CHECKPOINT_WORKLOADS if checkpoint else STREAM_WORKLOADS if streaming else RELEASE_WORKLOADS if early_release else (
                CAPACITY_WORKLOADS if capacity else PIPELINED_WORKLOADS if pipelined else TIMED_WORKLOADS if timed else (
                    EXPANDED_WORKLOADS if expanded else WORKLOADS)))
    if families is not None:
        workloads = tuple(item for item in workloads if item[0] in families)
        if set(item[0] for item in workloads) != set(families) or not workloads:
            raise ValueError("Unknown or empty workload set")
    for family, scale, reports, peer, telemetry, tail_count, peer_count in workloads:
        frame = wire_time(192)
        cpu = (1 + tail_count + peer_count) * unit
        report_due = (2 + tail_count) * unit + wire_time(max(reports)) + frame
        peer_due = (1 + max(tail_count, peer_count)) * unit + wire_time(peer) + frame
        if family in ("dual-inference-batch", "paced-inference", "mixed-rate-inference"):
            # The report budget allows both inference batches to finish.
            report_due += peer_count * unit
        elif family in ("bulk-peer", "asynchronous-alarm", "sensor-burst"):
            # The status report carries the tight deadline in this workload.
            report_due = 2 * unit + wire_time(max(reports)) + frame
            peer_due += 2 * unit
        elif family in ("urgent-alert", "urgent-control"):
            # Leave enough time for one feasible ordering using the frozen model
            # and wire budgets. The urgent job gets the earlier deadline.
            total = cpu + wire_time(max(reports) + peer) + 2 * frame
            if family == "urgent-alert":
                report_due = (1 + tail_count) * unit + wire_time(max(reports)) + 2 * frame
                peer_due = total
            else:
                peer_due = (1 + peer_count) * unit + wire_time(peer) + 2 * frame
                report_due = total
        elif early_release:
            # A timed release can wake the alarm during the report's first
            # inference. Allow one frame of blocking
            # on the telemetry workload and keep its wire demand explicit.
            peer_release_ms = max(1, unit // 4000)
            peer_due = peer_release_ms * 1000 + peer_count * unit + wire_time(peer)
            peer_due += max(3000, unit // 6) + (frame if telemetry else 0)
            report_due = cpu + wire_time(max(reports) + peer) + 2 * frame
            if family == "compact-status":
                # The status and alarm both allow a full initial report invocation.
                peer_due = (1 + peer_count) * unit + wire_time(peer) + frame
            if family == "bursty-report":
                peer_due = report_due
                report_due = (1 + tail_count) * unit + wire_time(max(reports)) + 2 * frame
        if incremental:
            # Derive deadlines from the pipelined compute/wire budget and leave
            # one non-interruptible frame and one frame of dispatch margin.
            if late_peer:
                # The alarm arrives during a long report continuation, with a
                # budget for pipelined computation and a non-preemptible frame.
                peer_release_ms = unit // 4000 if phase_sweep else unit * 5 // 2000
                peer_due = (peer_release_ms * 1000 + max(peer_count * unit, wire_time(peer))
                            + min(unit, wire_time(peer // peer_count)) + 2 * frame)
                report_due = max(cpu, wire_time(max(reports) + peer)) + 2 * unit + 3 * frame
                frame_count = sum((n + 191) // 192 for n in (max(reports), peer, telemetry))
                frame_limit = 768 if phase_sweep else 512
                if frame_count * len(config["training"] + config["evaluation"]) > frame_limit:
                    raise ValueError("Late-peer phase exceeds the UART frame witness")
            elif family == "condition-windows":
                report_due = (unit + max(tail_count * unit + wire_time(reports[1] // tail_count),
                                         unit + wire_time(reports[1])) + 2 * frame)
                peer_due = cpu + wire_time(max(reports) + peer + telemetry) + 2 * frame
            else:
                peer_due = (peer_release_ms * 1000 + max(peer_count * unit + wire_time(peer // peer_count),
                                                         unit + wire_time(peer)) + 2 * frame)
            if max(report_due, peer_due) >= 2_000_000:
                raise ValueError("Incremental phase exceeds the admitted two-second window")
        profiles.append(dict(family=family, scale=scale, report_bytes=reports, peer_bytes=peer,
                             telemetry_bytes=telemetry, tail_invocations=tail_count, peer_invocations=peer_count,
                             report_due=report_due, peer_due=peer_due))
        if expanded:
            profiles[-1]["telemetry_at_stage"] = int(family == "stage-telemetry")
        if timed:
            # Release targets come from the pinned calibration and wire budget.
            wire = wire_time(max(reports) + peer + telemetry)
            period = cpu * 9 // 10 if family == "paced-inference" else max(cpu, wire) + 2 * frame
            profiles[-1].update(
                telemetry_at_stage=0,
                telemetry_delay_ms=max(1, unit // 4000) if telemetry else 0,
                peer_delay_ms=max(1, unit // 4000) if family != "timer-telemetry" else 0,
                period_ms=(period + 999) // 1000,
            )
            if early_release:
                profiles[-1].update(
                    peer_delay_ms=peer_release_ms,
                    telemetry_delay_ms=max(1, unit // 8000) if telemetry else 0,
                    early_peer_release=True,
                )
        if pipelined:
            # Preserve the mean arrival interval while releasing every other
            # batch earlier. The old paced workload keeps its exact schedule.
            if family == "paced-inference":
                profiles[-1]["burst_interval_ms"] = 0
            else:
                epoch = profiles[-1]["period_ms"]
                profiles[-1]["burst_interval_ms"] = epoch * 4 // 5 if capacity else epoch // 2
        if streaming:
            period_ms = profiles[-1]["period_ms"]
            profiles[-1]["short_interval_ms"] = period_ms * 3 // 5 if family.startswith("bursty-") else 0
        if incremental:
            profiles[-1]["incremental_results"] = True
        if late_peer:
            profiles[-1]["runtime_progress"] = True
        if phase_sweep:
            p = profiles[-1]
            # Every other window gives the report the earlier deadline. Its
            # peer arrives during the continuation and telemetry is delayed.
            alternate_report = max((1 + tail_count) * unit + wire_time(reports[1] // tail_count),
                                   unit + wire_time(reports[1])) + 2 * frame
            alternate_peer = report_due + frame
            if max(alternate_report, alternate_peer) >= 2_000_000:
                raise ValueError("Alternate phase exceeds the admitted two-second window")
            p.update(phase_sweep=True, alternate_report_due=alternate_report, alternate_peer_due=alternate_peer,
                     alternate_peer_delay_ms=unit * 5 // 2000,
                     alternate_telemetry_delay_ms=unit // 1000 if telemetry else 0)
            if telemetry:
                p["short_interval_ms"] = p["period_ms"] * 4 // 5
        if checkpoint:
            profiles[-1]["checkpoint_boundary"] = True
            if family in ("clustered-alarm", "deferred-telemetry"):
                profiles[-1]["short_interval_ms"] = period_ms * 2 // 3
            if family == "deferred-telemetry":
                profiles[-1]["telemetry_delay_ms"] = max(peer_release_ms + 1, unit // 2000)
        if mixed_arrivals:
            p = profiles[-1]
            period_ms = p["period_ms"]
            gaps = [period_ms * n // 100 for n in (76, 86, 112)]
            gaps.append(4 * period_ms - sum(gaps))
            p.update(interval_pattern_ms=gaps, reserve_checkpoint=True,
                     telemetry_pattern_ms=([max(1, peer_release_ms // 2), peer_release_ms + 1,
                                            2 * peer_release_ms, 3 * peer_release_ms]
                                           if telemetry else [0] * 4))
        if mixed_deadlines:
            p = profiles[-1]
            # The same payload and compute demand see a different tight deadline
            # on alternating positions. Nominal compute and one frame of blocking
            # determine the short report budget before any evaluation run.
            p.update(tight_report_due=(1 + tail_count) * unit + wire_time(max(reports)) + frame,
                     relaxed_peer_due=report_due)
            if family == "compact-status":
                p.update(tight_report_due=report_due, relaxed_peer_due=peer_due)
            if overlap:
                p["adaptive_frames"] = True

    manifest = dict(binding, unit_us=unit, profiles=profiles,
                    training=config["training"], evaluation=config["evaluation"])
    if timed:
        manifest["arrival_clock"] = "absolute-ms"
    if pipelined:
        manifest["successor_prefix"] = True
    if prefetch_at_release:
        manifest["prefetch_at_release"] = True
    if early_release:
        manifest["early_peer_release"] = True
    if streaming:
        manifest["tx_streaming"] = True
    if checkpoint:
        manifest["checkpoint_boundary"] = True
    images = config["training"] + config["evaluation"]
    if mixed_arrivals:
        dev, test = config["training"], config["evaluation"]
        if len(dev) != 2 or len(test) not in (2, 4) or set(dev) & set(test):
            raise ValueError("Mixed-arrival traces expect two development and two or four evaluation inputs")
        # Each evaluation input appears at multiple arrival and telemetry phases.
        # The reset, not each repeated input within the stream, is the acquisition unit.
        varied = test + test[1:] + test[:1]
        manifest.update(sequence=dev + varied * (4 // len(test)), reserve_checkpoint=True, mixed_arrivals=True)
        images = manifest["sequence"]
    if mixed_deadlines:
        manifest.update(mixed_deadlines=True, cross_batch_uart=True)
        for p in profiles:
            p["cross_batch_uart"] = True
    if overlap:
        manifest["adaptive_frames"] = True
    if incremental:
        if not config["training"] or not config["evaluation"] or len(set(images)) != len(images) or len(images) > 6:
            raise ValueError("Incremental matrix expects nonempty disjoint splits and at most six unique inputs")
        manifest["incremental_results"] = True
    if late_peer:
        manifest["runtime_progress"] = True
    if phase_sweep:
        manifest["phase_sweep"] = True
    with (output / "matrix.json").open("x") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")

    profile_fields = ("peer_bytes", "telemetry_bytes", "report_due", "peer_due", "tail_invocations", "peer_invocations")
    if expanded or timed:
        profile_fields += ("telemetry_at_stage",)
    if timed:
        profile_fields += ("telemetry_delay_ms", "peer_delay_ms", "period_ms")
    if pipelined:
        profile_fields += ("burst_interval_ms",)
    if streaming:
        profile_fields += ("short_interval_ms",)
    if phase_sweep:
        profile_fields += ("alternate_report_due", "alternate_peer_due",
                           "alternate_peer_delay_ms", "alternate_telemetry_delay_ms")
    entries = []
    for p in profiles:
        reports = "{" + ", ".join(map(str, p["report_bytes"])) + "}"
        numbers = ", ".join(str(p[field]) for field in profile_fields)
        patterns = ""
        if mixed_arrivals:
            for field in ("interval_pattern_ms", "telemetry_pattern_ms"):
                patterns += ", {" + ", ".join(map(str, p[field])) + "}"
        if mixed_deadlines:
            patterns += f", {p['tight_report_due']}, {p['relaxed_peer_due']}"
        entries.append(f"{{{reports}, {numbers}{patterns}}}")
    images = ", ".join(map(str, images))
    (output / "mixed_inputs.h").write_text(
        f"#define MIXED_IMAGES {{{images}}}\n#define MIXED_MARGIN {config['margin']}\n"
        f"#define MIXED_PEER_IMAGE {config['peer']}\n#define MIXED_TAIL_IMAGE {config['tail']}\n"
        f"#define MIXED_UNIT {unit}\n#define MELDRT_WORKLOAD_MATRIX {{{', '.join(entries)}}}\n"
        + ("#define MELDRT_TIMED_MATRIX 1\n" if timed else "")
        + ("#define MELDRT_PIPELINED_MATRIX 1\n" if pipelined else "")
        + ("#define MELDRT_PREFETCH_AT_RELEASE 1\n" if prefetch_at_release else "")
        + ("#define MELDRT_RELEASE_MATRIX 1\n" if early_release else "")
        + ("#define MELDRT_STREAM_MATRIX 1\n" if streaming else "")
        + ("#define MELDRT_CHECKPOINT_MATRIX 1\n" if checkpoint else "")
        + ("#define MELDRT_RESERVE_CHECKPOINT_MATRIX 1\n#define MELDRT_MIXED_ARRIVAL_MATRIX 1\n"
           if mixed_arrivals else "")
        + ("#define MELDRT_CROSS_BATCH_UART 1\n#define MELDRT_MIXED_DEADLINE_MATRIX 1\n"
           if mixed_deadlines else "")
        + ("#define MELDRT_ADAPTIVE_FRAMES 1\n" if overlap else "")
        + ("#define MELDRT_INCREMENTAL_RESULTS 1\n" if incremental else "")
        + ("#define MELDRT_RUNTIME_PROGRESS 1\n" if late_peer else "")
        + ("#define MELDRT_PHASE_SWEEP 1\n" if phase_sweep else "")
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("prior", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("board", choices=("stm32", "esp32"))
    parser.add_argument("--expanded", action="store_true", help="Freeze the stage, batch, and bulk workloads.")
    parser.add_argument("--timed", action="store_true", help="Freeze independent releases and paced workloads.")
    parser.add_argument("--pipelined", action="store_true", help="Include paired paced tasks and burst arrivals.")
    parser.add_argument("--early-release", action="store_true",
                        help="Measure an independently released alarm during the report's first inference.")
    parser.add_argument("--streaming", action="store_true",
                        help="Queue complete reports while the next batch begins computing.")
    parser.add_argument("--checkpoint", action="store_true",
                        help="Evaluate cross-batch dispatch at complete inference invocations.")
    parser.add_argument("--incremental", action="store_true",
                        help="Measure independently published result records with a buffered control.")
    parser.add_argument("--late-peer", action="store_true", help="Freeze late alerts and concurrent uplinks.")
    parser.add_argument("--phase-sweep", action="store_true", help="Freeze alternating urgency and burst arrivals.")
    args = parser.parse_args()
    root, prior, reference = [p.resolve() for p in (args.root, args.prior, args.reference)]
    if (socket.gethostname().split(".")[0] != "leon" or
            not all(Path("/home/leon/esp32-pilot") in path.parents for path in (root, prior, reference))):
        raise ValueError("Use leon for real workload inputs")

    config_path = prior / "build/mixed/inputs.json"
    oracle_path = prior / "build/mixed/oracle.txt"
    config = json.loads(config_path.read_text())
    run = reference / f"runs/{args.board}-v1"
    protocol = json.loads((run / "protocol.json").read_text())
    if protocol["inputs"] != sha(config_path) or protocol["oracle"] != sha(oracle_path):
        raise ValueError("Calibration input or oracle differs")
    records = run / "records.json"
    development = set(config["training"])
    samples = [r["stage"] - r["release_report"] for r in json.loads(records.read_text())
               if r["image"] in development and r["mode"] == 5 and not r["busy"] and r["profile"] == 0]
    if len(samples) != len(development) * len(protocol["resets"]):
        raise ValueError("Missing prior development inference timing")
    unit = (max(samples) + 999) // 1000 * 1000
    output = root / "build/matrix" / args.board
    output.mkdir(parents=True)
    binding = dict(board=args.board, engine="NNoM v0.4.1", observations=len(samples),
                   calibration_protocol=sha(run / "protocol.json"), calibration_records=sha(records),
                   input_sha256=sha(config_path), oracle_sha256=sha(oracle_path), resets=protocol["resets"])
    write_profiles(output, binding, config, unit, args.expanded, args.timed, args.pipelined,
                   early_release=args.early_release, streaming=args.streaming, checkpoint=args.checkpoint,
                   incremental=args.incremental, late_peer=args.late_peer, phase_sweep=args.phase_sweep)


if __name__ == "__main__":
    main()
