"""Replay F407 captures on leon and render manual schedules with board time in microseconds."""
import argparse
from collections import Counter
from functools import partial
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.lines import Line2D
from matplotlib.backends.backend_pdf import PdfPages

from information_trial import collect
from layer_analysis import decode_layers
from report_windows import read, replay, sha, write_csv
from scheduler_trial import reference_data
from window_analysis import FRAME, HEADER, WINDOW, trace_edges

COLORS = {"asc": "#376d9b", "har": "#bd662e", "tx": "#198074", "irq": "#382746",
          "worker": "#637b8a", "other": "#d0d6d9", "unknown": "#f1f2f2",
          "pending": "#efe2a7", "paused": "#dce3e7"}
MODES = {15: "Finish audio before taking motion", 18: "Take motion at the first eligible operator boundary",
         19: "Motion thread has higher priority", 20: "Audio thread has higher priority"}
PAIR = {15: ("shared", "tx-history-1"), 18: ("shared", "first-boundary-1"),
        19: ("native", "gap12000-arm19"), 20: ("native", "gap12000-arm20")}


def load_runs(base):
    runs = base / "runs"
    inputs = read(base / "build/f4-recorded-v1/recorded-inputs.json")
    _, gold = reference_data(base, inputs)
    priors = read(runs / "f4-layer-protocol-v1/frozen-priors.json")["words"]
    shared, _ = replay(base, "f4-layer-test-v1", "layer-test", base / "build/f4-layer-v1/workload.elf",
                       partial(decode_layers, manifest=inputs, priors=priors), "segment", 12)
    by_id = {}
    for rec, raw in shared:
        if any(j["outputs"] != gold[j["model"], j["source_id"]] for j in rec["jobs"]):
            raise ValueError("Model output differs from isolated control")
        by_id[rec["run_id"]] = (rec, raw)
    native = runs / "f4-information-v1/native-reference"
    plan = read(native / "protocol.json")
    build = base / "build/f4-scheduler-v1/stock"
    if sha(build / "workload.elf") != plan["image_sha256"]:
        raise ValueError("Native reference image identity differs")
    for cell, _ in collect(base, native, build, plan, inputs, gold, replay=True):
        folder = native / cell["name"]
        rec = read(folder / "verified.json")
        by_id[rec["run_id"]] = rec, (folder / rec["capture"]).read_bytes()
    groups = {}
    for mode, (kind, tag) in PAIR.items():
        folder = runs / "f4-layer-test-v1" if kind == "shared" else native
        groups[mode] = [by_id[read(folder / f"r{i}-{tag}/verified.json")["run_id"]] for i in (1, 2, 3)]
    return groups


def focal(rec):
    return {j["model"]: j for j in rec["jobs"]
            if (j["model"], j["source_id"]) in (("asc", 24), ("har", 27))}


def frame_times(raw):
    offset = HEADER.size + 5 * WINDOW.size
    for i in range(100):
        start, end, _ = FRAME.unpack_from(raw, offset + i * FRAME.size)
        yield (i + 1) * 20000, start, end


def cpu_spans(raw, left, right):
    owner, stack = None, []
    previous = left
    for t, tag, who in trace_edges(raw):
        if t >= right:
            break
        if t > previous:
            yield previous, t, "irq" if stack else owner
        if tag == 1:
            owner = who
        elif tag in (2, 4):
            stack.append(tag)
        elif not stack or stack.pop() != tag - 1:
            raise ValueError("Unpaired IRQ edge in focal trace")
        previous = max(left, t)
    if previous < right:
        yield previous, right, "irq" if stack else owner


def draw_run(ax, rec, raw, *, right_ms=38, title=None, show_tx=True, threadx_idle_marker=False):
    jobs = focal(rec)
    audio, motion = jobs["asc"], jobs["har"]
    origin = audio["due"]
    right = origin + right_ms*1000
    shared = rec["mode"] <= 18
    owners = {None: "unknown", 0: "other", 3: "other", 1: "worker" if shared else "asc",
              2: "tx", 4: "har", "irq": "irq"}
    height = .54

    def bar(start, end, lane, color):
        start, end = max(start, origin), min(end, right)
        if start < end:
            ax.broken_barh([((start-origin)/1000, (end-start)/1000)], (lane-height/2, height),
                           facecolors=COLORS[color], linewidth=0)

    def mark(t, lane, marker, color="#18232b"):
        ax.plot((t-origin)/1000, lane, marker=marker, markersize=4.5, color=color,
                markeredgewidth=.9, clip_on=False, linestyle="none")

    for name, row in jobs.items():
        lane = 2 if name == "asc" else 1
        bar(row["irq"], row["chosen"], lane, "pending")
        bar(row["chosen"], row["end"], lane, "paused")
    frames = [f for f in frame_times(raw) if f[0] < right and origin < f[2]]
    for due, start, end in frames:
        bar(due, start, 0, "pending")
        bar(start, end, 0, "paused")
    for a, b, owner in cpu_spans(raw, origin, right):
        if threadx_idle_marker and owner == 2:
            owner = 0
        bar(a, b, 3, owners[owner])
        if owner == 2:
            for _, start, end in frames:
                bar(max(a, start), min(b, end), 0, "tx")
        for name, row in jobs.items():
            wanted = 1 if name == "asc" or shared else 4
            if owner != wanted:
                continue
            lo, hi = max(a, row["chosen"]), min(b, row["end"])
            if shared and name == "asc":
                bar(lo, min(hi, motion["chosen"]), 2, "asc")
                bar(max(lo, motion["end"]), hi, 2, "asc")
            else:
                bar(lo, hi, 2 if name == "asc" else 1, name)
    for name, row in jobs.items():
        lane = 2 if name == "asc" else 1
        mark(row["irq"], lane + .34, "v")
        mark(row["end"], lane, "|")
    for due, _, end in frames:
        mark(due, .34, "v")
        mark(end, 0, "|")
    if shared:
        for n in rec.get("nodes", ()):
            if n["model"] == "asc" and n["source_id"] == 24:
                mark(n["end"], 2 - .34, "|", COLORS["asc"])
    ax.set_yticks([3, 2, 1, 0] if show_tx else [3, 2, 1])
    labels=["Core 0", "Audio (ASC)", "Motion (HAR)", "UART TX"]
    ax.set_yticklabels(labels if show_tx else labels[:3])
    ax.set_xlim(-.25, right_ms)
    ax.set_ylim(-.59 if show_tx else .4, 3.58)
    ax.set_title(title or MODES[rec["mode"]], loc="left", fontsize=11, weight="bold")
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="#e1e6e8", linewidth=.7)
    for side in ("left", "top", "right"):
        ax.spines[side].set_visible(False)
    ax.tick_params(axis="y", length=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    groups = load_runs(args.base)
    rows = []
    attribution = []
    for mode, records in groups.items():
        for reset, (rec, raw) in enumerate(records, 1):
            job = focal(rec)["har"]
            wait = Counter()
            for start, end, owner in cpu_spans(raw, job["irq"], job["chosen"]):
                label = {0: "other", 1: "model_worker", 2: "uart", 3: "other", 4: "motion_thread",
                         None: "unknown", "irq": "irq"}[owner]
                wait[label] += end - start
            if sum(wait.values()) != job["chosen"] - job["irq"]:
                raise ValueError("Incomplete CPU attribution during pending motion")
            attribution.append(dict(mode=mode, reset=reset, **{k: wait[k] for k in
                                    ("model_worker", "uart", "motion_thread", "irq", "other", "unknown")}))
            for name, j in focal(rec).items():
                rows.append(dict(mode=mode, reset=reset, model=name, capture_sha256=rec["capture_sha256"],
                                 released_to_dispatch_us=j["chosen"]-j["irq"],
                                 response_us=j["end"]-j["due"], tx_late=rec["tx_late"]))
        for name in ("har", "asc"):
            sample = [r for r in rows if r["mode"] == mode and r["model"] == name]
            print(mode, name, "median wait and response (us)",
                  median(r["released_to_dispatch_us"] for r in sample), median(r["response_us"] for r in sample))
    write_csv(args.output / "focal-reset-values.csv", rows)
    write_csv(args.output / "motion-wait-ownership-us.csv", attribution)
    with PdfPages(str(args.output / "execution-and-wait.pdf")) as pdf:
        for tag, modes, title in (("shared-worker", (15, 18), "A shared inference worker: two prescribed orders"),
                                  ("native-threads", (20, 19), "Two native FreeRTOS model threads: both priority orders")):
            fig, axes = plt.subplots(2, 1, figsize=(10.6, 7.15), sharex=True)
            for ax, mode in zip(axes, modes):
                draw_run(ax, *groups[mode][0])
            fig.suptitle(title, x=.125, y=.97, ha="left", fontsize=17, weight="bold")
            fig.text(.125, .905, "STM32F407  |  TIM2 board time  |  reset 1 of 3 for each condition  |  same inputs within each pair",
                     fontsize=10, color="#394853")
            axes[1].set_xlabel("Time from release of the audio window (ms)")
            keys = [("asc","Audio"), ("har","Motion"), ("tx","UART"), ("irq","TIM2 / SysTick"),
                    ("other","Other task"), ("pending","Awaiting dispatch or TX start"), ("paused","Dispatched, off CPU")]
            if tag == "shared-worker":
                keys.insert(0, ("worker","Model worker"))
            legend = [Patch(facecolor=COLORS[key], label=label) for key, label in keys]
            legend += [Line2D([], [], color="#18232b", marker="v", lw=0, label="Release (TX: due)")]
            fig.legend(handles=legend, loc="lower left", bbox_to_anchor=(.115,.073), ncol=4, frameon=False, fontsize=9)
            fig.text(.125, .035, "Job lanes count switch-observed residency after dispatch. The dark IRQ spans use handler-entry and exit hooks.\n"
                     + ("Blue ticks below audio mark operator returns. Motion can run inside the open audio call."
                        if tag == "shared-worker" else "The model threads can preempt at a release. UART has higher priority than either model."),
                     fontsize=9, color="#394853")
            fig.subplots_adjust(top=.845, bottom=.29, hspace=.42)
            fig.savefig(str(args.output / (tag + ".svg")))
            pdf.savefig(fig)
            plt.close(fig)


if __name__ == "__main__":
    main()
