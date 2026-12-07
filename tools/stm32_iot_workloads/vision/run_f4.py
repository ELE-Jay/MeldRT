"""Measure and replay the new vision task on the same F407 under both kernels."""

import argparse
from contextlib import ExitStack
from functools import partial
from pathlib import Path
import statistics
import struct
import subprocess

from acquire import run_one, saved, sha
from scheduler_trial import board_session, freeze, read, require

from check import IMAGES, PERIOD_US, REPORTS, check_job, load_gold, target_payload


SYSTEMS = ("freertos", "rtx5")
HEADER = struct.Struct("<14I")
FRAME = struct.Struct("<3I")
EDGE = struct.Struct("<2I")
RELEASE_US = 4_000


def decode(raw, run_id, mode, image, reserved, *, gold):
    require(len(raw) == HEADER.size + REPORTS*FRAME.size + 256*EDGE.size, "Malformed vision mailbox size")
    (magic, ident, task, sample, status, start, done, label, digest,
     allocated, reports, edges, dropped, elapsed) = HEADER.unpack_from(raw)
    require((magic, ident, task, sample, status) == (0x53463431, run_id, mode, image, 1),
            f"Vision request or board completion differs: {status}")
    require(RELEASE_US <= start < done <= elapsed and allocated > 0, "Invalid vision timing")
    check_job(label, digest, image, gold)
    require(reports == mode*REPORTS and 1 <= edges <= 256 and not dropped, "Missing report or switch trace")
    frames = []
    for i in range(reports):
        a, b, payload = FRAME.unpack_from(raw, HEADER.size+i*FRAME.size)
        due = (i+1)*PERIOD_US
        require(due <= a < b <= elapsed and payload == target_payload(mode, i), "Invalid UART completion")
        frames.append((due, a, b))
    offset = HEADER.size+REPORTS*FRAME.size
    switches = [EDGE.unpack_from(raw, offset+i*EDGE.size) for i in range(edges)]
    require(all(a[0] <= b[0] for a,b in zip(switches, switches[1:])) and
            all(t <= elapsed and role in (0,2,4,5) for t,role in switches), "Misordered native schedule")
    require(next((role for t,role in reversed(switches) if t <= start), None) == 0,
            "Vision did not begin on its native worker")
    for due, a, b in frames:
        require(next((role for t,role in reversed(switches) if t <= a), None) == 2,
                "UART did not begin on its native thread")
    return dict(counts={"vision_jobs":1, "board_uart_frames":reports},
                image=image, release_us=RELEASE_US, start_us=start, end_us=done,
                label=label, digest=digest, engine_allocated_bytes=allocated,
                frames=[list(row) for row in frames], edges=[list(row) for row in switches])


def measure(base, root, builds, plan, offline, decoder):
    results = {}
    if not offline:
        for kernel in builds:
            (root/kernel).mkdir(exist_ok=True)
    for reset, mode, image, systems in plan["order"]:
        for kernel in systems:
            build = builds[kernel]
            run = f"{kernel}/r{reset}-m{mode}-i{image}"
            ident = reset*10000+mode*1000+image
            if not offline:
                run_one(build, root, run, ident, mode, image, 0,
                        plan["firmware"][kernel]["workload.elf"], decoder, "image")
            folder = root / run
            receipt = read(folder/"verified.json")
            raw = folder/receipt["capture"]
            require(sha(raw) == receipt["capture_sha256"] and
                    receipt["firmware_sha256"] == plan["firmware"][kernel]["workload.elf"],
                    "The captured image is not bound to the registered run")
            for filename in ("workload.bin", "ccm-init.bin"):
                require(sha(raw.parent/filename) == plan["firmware"][kernel][filename],
                        "Loaded SRAM readback differs from the registered image")
            measured = decoder(raw.read_bytes(), ident, mode, image, 0)
            require(all(receipt[key] == value for key,value in measured.items()), "Replay differs")
            results.setdefault(kernel, {}).setdefault(mode, []).append(measured)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("action", choices=("run","replay"))
    args = parser.parse_args()
    base = args.base.resolve()
    require(Path("/home/leon/esp32-pilot") in base.parents, "Use the persistent leon archive")
    root = base/"runs/f4-vision-v1"
    root.mkdir(exist_ok=True)
    build_root = base/"build/tinyml-platform-expansion-v1"
    builds = {os:build_root/f"f4-{os}-vision" for os in SYSTEMS}
    firmware = {}
    for os, directory in builds.items():
        for manifest in ("SHA256SUMS","source-sha256.txt"):
            subprocess.run(["sha256sum","--status","-c",manifest], cwd=directory, check=True)
        firmware[os] = {name:sha(directory/name) for name in ("workload.elf","workload.bin","ccm-init.bin")}
    gold_file = build_root/"vision-oracle.txt"
    gold = load_gold(gold_file)
    baseline = base/"runs/f4-recorded-v1"
    plan = dict(firmware=firmware, uid=read(baseline/"chip.json"),
                original_flash=sha(baseline/"original-flash.bin"), oracle=sha(gold_file),
                order=[[reset,mode,image,list(SYSTEMS[::(-1 if (reset+mode+image)%2 else 1)])]
                       for reset in (1,2,3) for mode in (0,1) for image in IMAGES])
    freeze(root/"protocol.json", plan)
    offline = args.action == "replay"
    with ExitStack() as stack:
        if not offline:
            stack.enter_context(board_session(root,plan["original_flash"],plan["uid"]))
        values = measure(base,root,builds,plan,offline,partial(decode,gold=gold))
    restored = list(root.glob("connection-*/restored.json"))
    require(restored and all(sha(r.parent/"after.bin") == read(r)["flash_sha256"] == plan["original_flash"]
                             for r in restored), "Original Flash was not verified")
    summary, representative = {}, {}
    for kernel, groups in values.items():
        summary[kernel] = {}
        representative[kernel] = groups[1][0]
        for mode,runs in groups.items():
            response = [j["end_us"]-j["release_us"] for j in runs]
            frames = [b-due for row in runs for due,a,b in row["frames"]]
            summary[kernel][str(mode)] = dict(resets=len(runs),median_us=statistics.median(response),
                                             uart_frames=len(frames),uart_late=sum(t>PERIOD_US for t in frames))
    freeze(root/"summary.json", summary)
    freeze(root/"timeline-input.json", representative)
    print(summary, flush=True)


if __name__ == "__main__":
    main()
