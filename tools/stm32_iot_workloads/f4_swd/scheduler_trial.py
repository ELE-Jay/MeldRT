"""Run or replay the matched FreeRTOS scheduler experiment on leon."""
import argparse
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from functools import partial
from pathlib import Path
import fcntl
import hashlib
import json
import random
from statistics import median
import struct
import subprocess

from acquire import identity, openocd, run_one, saved, sha, symbols, tclpath
from layer_analysis import OP_SEQUENCE, PREFIX, calibrate
from window_analysis import FRAME, HEADER, WINDOW, decode_window, trace_edges

MODES = {19: "native-motion-first", 20: "native-audio-first",
         21: "application-checkpoints", 22: "kernel-checkpoints"}
# The original traces have simultaneous releases or a 16-ms gap. Only HAR's
# clock offset changes for the two additional 8-ms and 24-ms sensitivity cases.
TRACES = ((0, 0), (1, 8000), (1, 16000), (1, 24000))
LIMITS = {"har": 20000, "asc": 32000}
PERIODS = {"har": 912000, "asc": 1024000}
POINT = struct.Struct("<6I")
TRIAL_BYTES = PREFIX + 40 + 35 * POINT.size
INFO_ECHO = struct.Struct("<12I")
INFO_POINT = struct.Struct("<2I")


def audio_residency(edges, start, end):
    """Time assigned to the native audio thread between two board timestamps."""
    require(any(t <= start for t, _ in edges), "Trace does not cover audio-job start")
    total = 0
    for i, (begin, owner) in enumerate(edges):
        stop = edges[i+1][0] if i+1 < len(edges) else end
        if owner == 1:
            total += max(0, min(stop, end) - max(begin, start))
    return total


def read(path):
    return json.loads(path.read_text())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def shifted(inputs, segment, gap):
    manifest = deepcopy(inputs)
    for j in manifest["segments"][segment]["jobs"]:
        if segment == 1 and j["model"] == "har":
            j["due_us"] += gap - 16000
    return manifest


def reference_data(base, inputs):
    build = base / "build/f4-recorded-v1"
    root = base / "runs/f4-recorded-v1"
    solo_hashes, gold = {}, {}
    for reset in range(1, 4):
        for segment in range(2):
            for mode, model in ((10, "har"), (11, "asc")):
                tag = f"r{reset}-{model}-window-{segment}"
                receipt = read(root / tag / "verified.json")
                raw = root / tag / receipt["capture"]
                require(sha(raw) == receipt["capture_sha256"] and
                        receipt["firmware_sha256"] == sha(build / "workload.elf"), "Solo firmware or capture changed")
                observed = decode_window(raw.read_bytes(), receipt["run_id"], mode, segment, 0, inputs)
                require(observed["jobs"] == receipt["jobs"], "Solo replay disagreement")
                solo_hashes[tag] = sha(raw)
                for j in observed["jobs"]:
                    key = (j["model"], j["source_id"])
                    require(gold.setdefault(key, j["outputs"]) == j["outputs"], "Unstable solo output")
    return solo_hashes, gold


def decode_trial(raw, run_id, mode, segment, reference, *, manifest, words, gold,
                 tail_cost_by_slot=None, heapless=False):
    information_trial = mode in (23, 24, 25)
    extra = INFO_ECHO.size + 35 * INFO_POINT.size if information_trial else 0
    require(len(raw) == TRIAL_BYTES + extra, "Trial mailbox length")
    if information_trial:
        require(INFO_ECHO.unpack_from(raw, TRIAL_BYTES) == tuple(words), "Board policy input echo differs")
        if mode != 25:
            require(not any(words[4:11]), "Layer costs supplied to a masked policy")
        require((words[3] != 0) == (mode != 23) and (words[11] != 0) == (mode == 24),
                "Whole-model cost visibility differs from the selected arm")
    result = decode_window(raw[:PREFIX], run_id, mode, segment, reference, manifest,
                           allow_checkpoint=True, worker_first="asc" if mode == 20 else "har")
    board_end = HEADER.unpack_from(raw)[19]
    frames_offset = HEADER.size + 5*WINDOW.size
    last_frame_end = 0
    for i in range(100):
        start, end, _ = FRAME.unpack_from(raw, frames_offset+i*FRAME.size)
        require(last_frame_end <= start <= end <= board_end, "UART completion past end of run or out of order")
        last_frame_end = end
    hstack, astack, heap_min, heap_now, deferrals, *counts = struct.unpack_from("<10I", raw, PREFIX)
    heap_ok = heap_min == heap_now == 0 if heapless else 0 < heap_min <= heap_now <= 12288
    require(min(hstack, astack) >= 32 and max(hstack, astack) < 576 and heap_ok,
            "Invalid stack/heap evidence")
    spec = manifest["segments"][segment]
    jobs = result["jobs"]
    edges = [(t, who) for t, tag, who in trace_edges(raw) if tag == 1]
    points, grants = [], set()
    for idx in range(5):
        j = jobs[idx] if idx < len(jobs) else None
        ops = OP_SEQUENCE[j["model"]] if j else []
        require(counts[idx] == len(ops), "Operator count differs from the frozen model")
        if j:
            require(j["outputs"] == gold[j["model"], j["source_id"]], "Output differs from independent solo replay")
            if spec["focus_us"]-3000 <= j["chosen"] < spec["focus_us"]+46000:
                owners = [who for t, who in edges if t <= j["chosen"]]
                require(owners and owners[-1] == (4 if j["model"] == "har" else 1), "Wrong native worker at dispatch")
        last = j["start"] if j else 0
        for layer in range(7):
            data = POINT.unpack_from(raw, PREFIX+40+(7*idx+layer)*POINT.size)
            observer = ()
            if information_trial:
                observer = INFO_POINT.unpack_from(raw, TRIAL_BYTES+INFO_ECHO.size+(7*idx+layer)*INFO_POINT.size)
                if not data[4]:
                    require(not any(observer), "Forecast without a contending job")
            if layer >= len(ops):
                require(not any(data), "Extra operator")
                continue
            op, begin, end, checked, peer, decision = data
            require(op == ops[layer] and last <= begin <= end <= j["end"], "Operator order or time")
            last = end
            eligible_checkpoint = mode >= 21 and j["model"] == "asc" and layer < 6
            if not eligible_checkpoint:
                require((checked, peer, decision) == (0, 0, 0), "Unexpected decision on native or motion path")
                continue
            require(end <= checked <= j["end"], "Checkpoint time outside invocation")
            waiting = [(i+1, m) for i, m in enumerate(jobs)
                       if m["model"] == "har" and m["irq"] <= checked <= m["chosen"]]
            require(peer == (waiting[0][0] if waiting else 0) and len(waiting) <= 1, "Pending motion identity")
            if not waiting:
                require(decision == 0, "Decision without a peer")
                continue
            motion = waiting[0][1]
            md, ad = motion["due"]+words[1], j["due"]+words[2]
            mc, ac = words[3], words[4+layer]
            details = {}
            if information_trial:
                require(spec["focus_us"]-3000 <= j["chosen"] <= checked <= j["end"] < spec["focus_us"]+46000,
                        "Residency comparison not covered by the trace")
                elapsed, supplied = observer
                require(elapsed == audio_residency(edges, j["chosen"], checked),
                        "On-board elapsed audio service differs from switch trace")
                if mode == 24:
                    ac = max(0, words[11] - elapsed)
                if tail_cost_by_slot is not None:
                    ac += tail_cost_by_slot[idx]
                require(ac == supplied, "Supplied remaining cost differs from the selected information")
                details = dict(elapsed_audio_us=elapsed, supplied_remaining_us=supplied,
                               observed_remaining_audio_us=audio_residency(edges, checked, j["end"]))
            # Reconstruct both possible orders independently of the C rule.
            finish_both = checked + mc + ac
            motion_key = (int(checked+mc > md)+int(finish_both > ad), md)
            audio_key = (int(checked+ac > ad)+int(finish_both > md), ad)
            if mode == 23:
                motion_key, audio_key = (checked > md, md), (checked > ad, ad)
            expected = 2 if motion_key < audio_key else 1
            require(decision == expected, "Policy differs from frozen rule")
            if decision == 2:
                next_begin = POINT.unpack_from(raw, PREFIX+40+(7*idx+layer+1)*POINT.size)[1]
                require(checked <= motion["chosen"] < motion["end"] <= next_begin, "Grant has no corresponding switch")
                grants.add((j["source_id"], motion["source_id"]))
            points.append(dict(audio=j["source_id"], motion=motion["source_id"], layer=layer+1,
                               at=checked, decision=decision, **details))
    overlaps = {(a["source_id"], m["source_id"]) for a in jobs for m in jobs
                if a["model"] == "asc" and m["model"] == "har" and a["start"] < m["chosen"] < a["end"]}
    if mode >= 21:
        require(grants == overlaps, "Peer dispatched outside an authorized checkpoint")
    require(mode >= 22 or deferrals == 0, "Stock scheduler reported internal deferrals")
    if mode >= 22 and any(a["start"] < m["irq"] < a["end"] for a in jobs for m in jobs
                          if a["model"] == "asc" and m["model"] == "har"):
        require(deferrals > 0, "Ready-task kernel guard never executed on a contested release")
    result.update(decisions=points, kernel_deferrals=deferrals, stack_free_words=[hstack, astack],
                  heap_min_free=heap_min, heap_free=heap_now, prior_words=list(words))
    return result


@contextmanager
def board_session(root, original, chip):
    session = root / ("connection-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    session.mkdir()
    with Path("/home/leon/esp32-pilot/f407-board.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(identity(session/"identify.log") == chip, "F4 differs from the reference board")
        saved(root/"chip.json", chip)
        def check_flash(stage):
            dest = session / (stage + ".bin")
            openocd(session/(stage+".log"), f"reset halt; dump_image {tclpath(dest)} 0x08000000 0x100000; reset run")
            require(dest.stat().st_size == 1048576 and sha(dest) == original, "Original flash mismatch")
        check_flash("before")
        try:
            yield
        finally:
            check_flash("after")
            saved(session/"restored.json", {"flash_sha256": original, "original_reset_run": True})


def freeze(path, content):
    if path.exists():
        require(read(path) == content, f"Frozen inputs differ at {path}")
    else:
        saved(path, content)


def inputs_and_plan(base, root):
    training = base/"runs/f4-layer-protocol-v1/frozen-priors.json"
    calibrate(base, training)
    priors = read(training)["words"]
    ref = base/"build/f4-recorded-v1"
    inputs = read(ref/"recorded-inputs.json")
    tensor = (ref/"recorded-inputs.bin").read_bytes()
    require(hashlib.sha256(tensor).hexdigest() == inputs["input_sha256"], "Tensor bundle hash")
    for interval in inputs["segments"]:
        for j in interval["jobs"]:
            n = 288 if j["model"] == "har" else 960
            require(hashlib.sha256(tensor[j["offset"]:j["offset"]+n]).hexdigest() == j["sha256"], "Tensor slice hash")
    solo_hashes, gold = reference_data(base, inputs)
    images = {}
    for variant in ("stock", "kernel"):
        folder = base/"build/f4-scheduler-v1"/variant
        subprocess.run(["sha256sum", "--status", "-c", "SHA256SUMS"], cwd=folder, check=True)
        subprocess.run(["sha256sum", "--status", "-c", "source-sha256.txt"], cwd=folder, check=True)
        require(all(sha(folder/f) == sha(ref/f) for f in ("recorded-inputs.bin","recorded-inputs.json","window_inputs.h")),
                "Mismatched tensor build inputs")
        require(("ulWindowCheckpoint" in symbols(folder)) == (variant == "kernel"), "Kernel identity")
        images[variant] = sha(folder/"workload.elf")
    expected = []
    for reset in range(1, 4):
        cells = [(mode, segment, gap) for mode in MODES for segment, gap in TRACES]
        random.Random(407+reset).shuffle(cells)
        for mode, segment, gap in cells:
            expected.append(dict(reset=reset, mode=mode, segment=segment, gap=gap,
                                 name=f"r{reset}-{MODES[mode]}-s{segment}-gap{gap}"))
    ref_runs = base/"runs/f4-recorded-v1"
    plan = dict(images=images, inputs_sha256=sha(ref/"recorded-inputs.json"), solo_capture_hashes=solo_hashes,
                frozen_training_sha256=sha(training), priors_us=priors, uid=read(ref_runs/"chip.json"),
                original_flash=sha(ref_runs/"original-flash.bin"), modes={str(k):v for k,v in MODES.items()},
                stress_limits_us=LIMITS, period_limits_us=PERIODS, uart_deadline_us=20000,
                units="Model release to network return; UART release to board transmit complete",
                deadline_source="One report period for HAR; one feature hop for ASC. These are stress targets. Natural window periods are assessed separately.",
                priority="UART 4; motion/audio 3/2 (reversed for audio-first); controller 1; idle 0",
                policy="At each nonfinal ASC operator return with motion waiting, minimize predicted missed deadlines, then earliest absolute deadline, retain ASC on tie. New UART interference is not predicted.",
                traces="s0 simultaneous and s1 16ms are the archived natural phases. s1 8ms and 24ms shift both motion releases without changing tensors or motion period.",
                independent_unit="One hardware reset; four schedules on identical tensors; no independently sampled people or recordings", order=expected)
    freeze(root/"protocol.json", plan)
    return plan, inputs, gold


def measure(base, root, plan, inputs, gold, replay=False):
    results = []
    for cell in plan["order"]:
        mode, segment, gap = cell["mode"], cell["segment"], cell["gap"]
        variant = "kernel" if mode == 22 else "stock"
        image = plan["images"][variant]
        prior = plan["priors_us"]
        words = (gap, LIMITS["har"], LIMITS["asc"], prior[0], *prior[2:])
        decoder = partial(decode_trial, manifest=shifted(inputs,segment,gap), words=words, gold=gold)
        run_id = cell["reset"]*100000 + mode*1000 + gap//1000
        folder = root/cell["name"]
        receipt = folder/"verified.json"
        if not replay and not receipt.exists():
            build = base/"build/f4-scheduler-v1"/variant
            run_one(build, root, cell["name"], run_id, mode, segment, 0, image, decoder, "segment", words)
        rec = read(receipt)
        capture = folder/rec["capture"]
        require(rec["firmware_sha256"] == image and rec["run_id"] == run_id and rec["mode"] == mode
                and rec["segment"] == segment and sha(capture) == rec["capture_sha256"], "Trial binding differs")
        for name in ("workload.bin","ccm-init.bin"):
            require(sha(capture.parent/name) == sha(base/"build/f4-scheduler-v1"/variant/name), "SRAM readback differs")
        checked = decoder(capture.read_bytes(), run_id, mode, segment, 0)
        require(all(checked[k] == rec[k] for k in checked), "Decoded record differs from capture")
        results.append((cell, checked))
    return results


def report(base, root, plan, results):
    sessions = sorted(root.glob("connection-*/restored.json"))
    require(sessions and all(read(p)["flash_sha256"] == plan["original_flash"] and
                             sha(p.parent/"after.bin") == plan["original_flash"] for p in sessions), "Flash recovery")
    rows, focal = [], []
    for mode, name in MODES.items():
        cells = [(c,r) for c,r in results if c["mode"] == mode]
        row = {"mode":name, "resets":len(cells)}
        for model in ("har","asc"):
            times = [j["end"]-j["due"] for c,r in cells for j in r["jobs"] if j["model"] == model]
            row[model] = {"n":len(times), "stress_misses":sum(t>LIMITS[model] for t in times),
                          "period_misses":sum(t>PERIODS[model] for t in times), "max_us":max(times)}
        row.update(uart_frames=sum(r["counts"]["board_uart_frames"] for c,r in cells),
                   uart_misses=sum(r["tx_late"] for c,r in cells), uart_max_us=max(r["tx_latency"]["max"] for c,r in cells),
                   heap_min_free=min(r["heap_min_free"] for c,r in cells),
                   stack_min_free_words=[min(r["stack_free_words"][i] for c,r in cells) for i in (0,1)],
                   decisions=sum(len(r["decisions"]) for c,r in cells),
                   grant=sum(p["decision"]==2 for c,r in cells for p in r["decisions"]),
                   kernel_deferrals=sum(r["kernel_deferrals"] for c,r in cells))
        rows.append(row)
        for seg, gap in TRACES:
            ids = {"har":18,"asc":16} if seg==0 else {"har":27,"asc":24}
            group=[r for c,r in cells if c["segment"]==seg and c["gap"]==gap]
            times={m:[j["end"]-j["due"] for r in group for j in r["jobs"]
                      if j["model"]==m and j["source_id"]==i] for m,i in ids.items()}
            require(all(len(x)==3 for x in times.values()), "Incomplete focal group")
            both_on_time=sum(h<=LIMITS["har"] and a<=LIMITS["asc"] for h,a in zip(times["har"],times["asc"]))
            focal.append(dict(mode=name, gap_us=gap, median_us={m:median(x) for m,x in times.items()},
                              both_stress_targets_met=both_on_time, by_reset_us=times))
    def decisions(mode):
        return {(c["reset"],c["segment"],c["gap"]):[(p["layer"],p["decision"]) for p in r["decisions"]]
                for c,r in results if c["mode"]==mode}
    app, kernel = decisions(21), decisions(22)
    require(app.keys()==kernel.keys(), "Unpaired implementations")
    # Post hoc diagnostic on observed decision points, without estimating new
    # response times for a policy that was never deployed.
    deadline_only = []
    for cell, r in results:
        if cell["mode"] != 21:
            continue
        due = {(j["model"],j["source_id"]): j["due"] for j in r["jobs"]}
        for point in r["decisions"]:
            motion_deadline = due["har", point["motion"]] + LIMITS["har"]
            audio_deadline = due["asc", point["audio"]] + LIMITS["asc"]
            deadline_only.append((point["decision"] == 2) == (motion_deadline < audio_deadline))
    layout = {}
    for variant in ("stock","kernel"):
        entries = [line.split() for line in (base/"build/f4-scheduler-v1"/variant/"sections.txt").read_text().splitlines()]
        layout[variant] = {e[1]:int(e[2],16) for e in entries
                           if len(e)>3 and e[1] in (".text",".rodata",".data",".bss",".model_workspace")}
    summary=dict(protocol_sha256=sha(root/"protocol.json"), resets=len(results), rows=rows, focal=focal,
                 differing_decision_traces=sum(app[k]!=kernel[k] for k in app), paired=len(app),
                 same_as_earliest_deadline=sum(deadline_only), observed_application_choices=len(deadline_only),
                 linked_section_bytes=layout,
                 original_flash_sha256=plan["original_flash"])
    saved(root/"summary.json", summary)
    write_report(root, summary)
    return summary


def write_report(root, summary):
    lines=[
        "# STM32F4 inference scheduling with FreeRTOS and X-CUBE-AI", "",
        "The board replayed recorded motion and audio tensors with a 50 Hz UART task. "
        "The table counts release-to-network-return times above each limit. UART completion is the final transmit-complete flag. "
        "The 20 ms motion and 32 ms audio limits are experimental targets equal to one report interval and one acoustic feature hop. "
        "The replayed model windows recur every 912 ms and 1024 ms respectively.", "",
        "| Policy | Resets | Motion late / windows (20 ms) | Audio late / windows (32 ms) | "
        "Late at natural periods (motion, audio) | UART late / frames (20 ms) | Longest UART response (ms) |",
        "|---|---:|---:|---:|---:|---:|---:|"]
    for r in summary["rows"]:
        h, a = r["har"], r["asc"]
        lines.append(f'| {r["mode"]} | {r["resets"]} | {h["stress_misses"]}/{h["n"]} | '
                     f'{a["stress_misses"]}/{a["n"]} | {h["period_misses"]}, {a["period_misses"]} | '
                     f'{r["uart_misses"]}/{r["uart_frames"]} | {r["uart_max_us"]/1000:.3f} |')
    lines.extend(["", "Each column below gives the focal motion and audio response in milliseconds "
                  "(median of three independent board resets) and the number of resets meeting both stress targets.", "",
                  "| Policy | Simultaneous | 8 ms | 16 ms | 24 ms |",
                  "|---|---:|---:|---:|---:|"])
    for r in summary["rows"]:
        cells=[f for f in summary["focal"] if f["mode"]==r["mode"]]
        times=[f'{f["median_us"]["har"]/1000:.3f}, {f["median_us"]["asc"]/1000:.3f} '
               f'({f["both_stress_targets_met"]}/3)' for f in cells]
        lines.append("| " + " | ".join([r["mode"]]+times) + " |")
    lines.extend(["", "The simultaneous and 16 ms conditions reuse existing release schedules. "
                  "The 8 ms and 24 ms conditions shift the motion release phase on the same recorded inputs. "
                  "Three resets per cell characterize repeatability on one board.", "",
                  f'The application and kernel checkpoint decision sequences differed in '
                  f'{summary["differing_decision_traces"]}/{summary["paired"]} matched runs. '
                  "Both use the same isolated cost estimates, deadlines, and candidate boundaries. "
                  "The stock kernel executes the two fixed orders and the application policy. "
                  "The modified kernel keeps the waiting motion thread on its native ready list and gates its selection.",
                  "", "| Policy | Kernel selections deferred | Grants / pending checkpoints | "
                  "Minimum unused RTOS heap (B) | Least unused stack (motion, audio; words) |",
                  "|---|---:|---:|---:|---:|"])
    for r in summary["rows"]:
        stack=", ".join(map(str,r["stack_min_free_words"]))
        choices=f'{r["grant"]}/{r["decisions"]}' if r["mode"] in (MODES[21], MODES[22]) else "n/a"
        lines.append(f'| {r["mode"]} | {r["kernel_deferrals"]} | {choices} | {r["heap_min_free"]} | {stack} |')
    lines.extend(["", "Each model has a separate 576-word stack and activation area; all policies reserve "
                  "the same 12,288-byte FreeRTOS heap. The high-water marks cover these two stacks. "
                  "The experiment times prerecorded tensor inference and board UART transmission.", "",
                  f'In a post hoc replay of {summary["observed_application_choices"]} observed application decisions, '
                  f'choosing the earlier absolute deadline agreed with {summary["same_as_earliest_deadline"]}. '
                  "These observations do not measure the response time of that alternative policy.",
                  "", "The frozen order, deadlines, input and binary identities are in `protocol.json`. "
                  "Per-reset SRAM readbacks and observer records are in the corresponding run directories. "
                  "All output vectors were compared byte-for-byte to the archived isolated executions. "
                  "Each completed board session returned to the original flash reset vector and checked the full 1 MiB flash.",
                  "", f'Protocol SHA-256 `{summary["protocol_sha256"]}`.'])
    (root/"RESULTS.md").write_text("\n".join(lines)+"\n")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    parser.add_argument("--replay",action="store_true")
    args=parser.parse_args()
    base=args.base.resolve()
    root=base/"runs/f4-scheduler-v1"
    root.mkdir(exist_ok=True)
    plan, inputs, gold=inputs_and_plan(base,root)
    if args.replay:
        results=measure(base,root,plan,inputs,gold,True)
    else:
        with board_session(root,plan["original_flash"],plan["uid"]):
            results=measure(base,root,plan,inputs,gold)
    result=report(base,root,plan,results)
    print("Validated",result["resets"],"resets; summary:",root/"summary.json")


if __name__=="__main__":
    main()
