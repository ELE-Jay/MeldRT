"""Run or replay the first MeldRT release on the frozen STM32F407 board."""

import argparse
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from statistics import median
import subprocess

from acquire import run_one, sha
from report_cross import compare_output
from report_windows import replay
from scheduler_trial import board_session, freeze, read, reference_data, require
from window_analysis import decode_window
from check import IMAGES, PERIOD_US, load_gold
from run_f4 import decode as decode_vision


RESETS = (1, 2, 3)


def cases(base, engine):
    if engine == "vision":
        host_reference = base/"build/tinyml-platform-expansion-v1/vision-oracle.txt"
        decoder = partial(decode_vision, gold=load_gold(host_reference))
        return tuple((mode, "uart" if mode else "solo", image) for mode in (0, 1) for image in IMAGES), decoder
    stimuli = base/"build/f4-recorded-v1/recorded-inputs.json"
    inputs = read(stimuli)
    _,gold = reference_data(base,inputs)

    def decode(raw, run, mode, segment, ref):
        decoded = decode_window(raw, run, mode, segment, ref, inputs)
        require(all(compare_output(job["model"], job["outputs"], gold[job["model"],job["source_id"]])[2]
                    for job in decoded["jobs"]), "STM32 model output disagrees with solo reference")
        return decoded

    return tuple((mode, label, segment) for mode,label in ((13,"history"),(15,"tx-history"))
                 for segment in (0, 1)), decode


def measure(build, root, plan, decode, acquire):
    result = []
    for reset, mode, label, sample in plan["order"]:
        key = "r{}-{}-{}".format(reset,label,sample)
        ident = reset*10000+1000*mode+sample
        if acquire:
            run_one(build,root,key,ident,mode,sample,0,plan["image"]["workload.elf"],decode,"sample")
        folder = root/key
        saved = read(folder/"verified.json")
        raw = folder/saved["capture"]
        require(sha(raw) == saved["capture_sha256"] and saved["firmware_sha256"] == plan["image"]["workload.elf"],
                "Saved capture is not associated with the registered image")
        for part in ("workload.bin","ccm-init.bin"):
            require(sha(raw.parent/part) == plan["image"][part], "SRAM readback differs")
        record = decode(raw.read_bytes(),ident,mode,sample,0)
        require(all(saved[name] == value for name,value in record.items()), "Offline decode differs")
        result.append((mode,sample,record))
    return result


def vision_summary(records):
    result = []
    for mode in (0,1):
        runs = [row for candidate,_,row in records if candidate == mode]
        delays = [r["end_us"]-r["release_us"] for r in runs]
        frames = [end-due for r in runs for due,_,end in r["frames"]]
        preempted = sum(any(r["start_us"] < start < r["end_us"] for _,start,_ in r["frames"]) for r in runs)
        if mode:
            require(preempted == len(runs), "No UART preemption of inference in the expected trace")
        result.append(dict(resets=len(runs), scenario="vision-uart" if mode else "vision-solo",
                           median_response_us=median(delays), uart_frames=len(frames),
                           uart_on_time=sum(dt<=PERIOD_US for dt in frames), preempted_runs=preempted))
    return result


def legacy_summary(base, engine, records, plan):
    build = base/f"build/f4-cross-v1/rtthread-{engine}"
    name = f"f4-cross-v1/rtthread-{engine}"
    inputs = read(base/"build/f4-recorded-v1/recorded-inputs.json")
    archived, flash = replay(base,name,"windows",build/"workload.elf",
                             partial(decode_window,manifest=inputs),"segment",36)
    require(flash == plan["original_flash"] and read(base/"runs"/name/"chip.json") == plan["uid"],
            "C reference ran on a different board")
    output = {}
    entries = (
        ("meldrt", records),
        ("rtthread", [(rec["mode"],rec["segment"],rec) for rec,_ in archived
                       if rec["mode"] in (13,15)]),
    )
    for name, rows in entries:
        group = [r for mode,segment,r in rows if (mode,segment)==(15,1)]
        focus = inputs["segments"][1]["focus_us"]
        response = {}
        for model in ("asc","har"):
            focal = [min((j for j in row["jobs"] if j["model"]==model),
                         key=lambda j:abs(j["due"]-focus)) for row in group]
            response[model] = median(j["end"]-j["due"] for j in focal)
        total = sum(r["counts"]["board_uart_frames"] for _,_,r in rows)
        output[name] = dict(resets=len(rows), model_returns=sum(len(r["jobs"]) for _,_,r in rows),
                            uart_frames=total, uart_on_time=total-sum(r["tx_late"] for _,_,r in rows),
                            segment1_dual_uart_response_us=response)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tinyml_archive",type=Path)
    parser.add_argument("release_archive",type=Path)
    parser.add_argument("action",choices=("run","replay"))
    parser.add_argument("engine",choices=("vision","st","tflm"))
    opts = parser.parse_args()
    base,study = opts.tinyml_archive.resolve(),opts.release_archive.resolve()
    require(all(Path("/home/leon/esp32-pilot") in p.parents for p in (base,study)),
            "Use the persistent leon archive")
    engine = opts.engine
    build = study/"build"/engine
    root = study/"runs"/engine
    root.mkdir(parents=True,exist_ok=True)
    for manifest in ("SHA256SUMS","source-sha256.txt"):
        subprocess.run(["sha256sum","--status","-c",manifest],cwd=build,check=True)
    variants,decode = cases(base,engine)
    archived = base/"runs/f4-recorded-v1"
    plan = dict(kernel="MeldRT 0.1.0", clock_hz=168000000, tick_hz=1000, engine=engine,
                decoder_source_sha256=sha(Path(__file__)),
                uid=read(archived/"chip.json"),original_flash=sha(archived/"original-flash.bin"),
                image={name:sha(build/name) for name in ("workload.elf","workload.bin","ccm-init.bin")},
                order=[[reset,*case] for reset in RESETS for case in variants])
    freeze(root/"protocol.json",plan)
    acquire = opts.action == "run"
    with ExitStack() as stack:
        if acquire:
            stack.enter_context(board_session(root,plan["original_flash"],plan["uid"]))
        records = measure(build,root,plan,decode,acquire)
    restored = sorted(root.glob("connection-*/restored.json"))
    require(restored and all(sha(m.parent/"after.bin") == read(m)["flash_sha256"] == plan["original_flash"]
                             for m in restored), "Original flash is not verified")
    result = vision_summary(records) if engine == "vision" else legacy_summary(base,engine,records,plan)
    freeze(root/"summary.json",result)
    print(engine,result,flush=True)


if __name__ == "__main__":
    main()
