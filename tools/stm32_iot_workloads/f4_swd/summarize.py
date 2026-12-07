"""Replay completed F4 board records and write a short result sheet on the acquisition host."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median

from analyze import decode


def read(path):
    return json.loads(path.read_text())


def replay(root, build, plan):
    manifest = read(root / ("completed-" + plan + ".json"))
    fw = build / ("workload.elf" if plan == "models" else "workload.bin")
    assert hashlib.sha256(fw.read_bytes()).hexdigest() == manifest["firmware_sha256"]
    names = manifest["runs"]
    assert len(set(names)) == len(names)
    reference = manifest["reference_cycles"]
    records = []
    for name in names:
        folder = root / name
        entry = read(folder / "verified.json")
        raw = (folder / entry["capture"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == entry["capture_sha256"]
        assert entry["firmware_sha256"] == manifest["firmware_sha256"]
        recalculated = decode(raw, entry["run_id"], entry["mode"], entry["nominal_ms"],
                              0 if entry["mode"] == 1 else reference)
        assert all(entry[k] == val for k,val in recalculated.items())
        records.append(entry)
    assert len({entry["run_id"] for entry in records}) == len(records)
    restore = sorted(root.glob("connection-*/restored.json"))[-1]
    snapshot = root / "original-flash.bin"
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == read(restore)["original_sha256"]
    assert (restore.parent / "flash-after.bin").read_bytes() == snapshot.read_bytes()
    return records


def pressure_chart(rows, dest):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(5.8,3.2), constrained_layout=True)
    for mode, label, style in ((2,"Shared FIFO worker","o-"),(3,"Higher-priority UART worker","s-")):
        group = [r for r in rows if r["mode"] == mode]
        loads = sorted({r["nominal_ms"] for r in group})
        y = [median(r["release_to_uart_tc"]["p95"] for r in group if r["nominal_ms"]==n)/1000 for n in loads]
        ax.plot(loads, y, style, label=label, linewidth=1.8, markersize=5)
    ax.axhline(20, linewidth=.9, ls="--", color=".4", label="20 ms report period")
    ax.set_xticks([0,50,100,150,200])
    ax.set(xlabel="Nominal long-job compute time (ms)", ylabel="Release to USART TX complete, P95 (ms)")
    ax.set_ylim(bottom=-5)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(frameon=False, fontsize=8)
    fig.savefig(str(dest),format="svg")
    plt.close(fig)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("experiment", type=Path)
    p.add_argument("--model-campaign")
    opt=p.parse_args()
    base=opt.experiment.resolve()
    full=replay(base/"runs/f4-swd-v2", base/"build/f4-swd", "full")
    rows=["# STM32F4 scheduling measurements using SWD",
          "", "Each condition has three independent resets, a 5 s release interval, and a drain. "
          "Durations below are medians of the per-reset nearest-rank P95, measured on the board. "
          "FreeRTOS 10.0.1 runs at 168 MHz, with a 1 kHz tick and a 1 MHz hardware timer. "
          "Each USART2 frame carries 16 bytes at 115200 baud, 8N1. "
          "SWD reads each measurement record after the workload finishes.", "",
          "| Nominal compute (ms) | FIFO TX P95 (ms) | FIFO late / due | Preemptible TX P95 (ms) | Preemptible late / due |",
          "|---:|---:|---:|---:|---:|"]
    assert len(full) == 33
    for ms in (0,50,100,150,200):
        line=[str(ms)]
        for mode in (2,3):
            group=[r for r in full if (r["mode"],r["nominal_ms"])==(mode,ms)]
            assert len(group)==3
            line.extend(["%.3f"%(median(r["release_to_uart_tc"]["p95"] for r in group)/1000),
                         "%d / %d"%(sum(r["missed_20ms_including_unsent"] for r in group),
                                    sum(r["frame_slots"] for r in group))])
        rows.append("| "+" | ".join(line)+" |")
    samples=[r for r in full if r["mode"]==1]
    rows += ["","ADC1 read four samples of VREFINT every 50 ms and calculated their integer mean. "
             "Across three resets this produced {} block completions. "
             "The P95 values for release to result were {} µs and for ready to dispatch were {} µs.".format(
                 sum(r["counts"]["sample_completions"] for r in samples),
                 [r["release_to_block_mean"]["p95"] for r in samples],
                 [r["ready_to_switch_in"]["p95"] for r in samples]),"",
             "The UART endpoint is the board's observation of the transmission-complete flag. "
             "PC-side valid frame rate and USB delivery latency remain unmeasured. "
             "The synthetic long jobs use the same calibrated operation count for both scheduling modes."]
    if opt.model_campaign:
        name=opt.model_campaign
        models=replay(base/"runs"/name, base/"build"/name, "models")
        assert len(models)==18
        tensors={}
        rows += ["","## ST X-CUBE-AI fixed-input replay",
                 "", "Four distinct preassembled tensors per model repeat at 4 Hz per enabled model. "
                 "Both models use the pinned FP-AI-SENSING1 4.0.3 weights and the Cortex-M4 4.1.0 runtime. "
                 "The shared worker executes ASC first in dual mode. The release timestamp is for ready-made tensors. "
                 "Sensor acquisition, feature extraction and classification accuracy require separate measurements.", "",
                 "| Condition | HAR returns | HAR release to return P95 (ms) | ASC returns | ASC release to return P95 (ms) |",
                 "|---|---:|---:|---:|---:|"]
        for m,label in ((4,"HAR"),(5,"ASC"),(6,"Dual"),(7,"ADC and ASC"),(8,"UART and HAR"),(9,"UART and ASC")):
            group=[r for r in models if r["mode"]==m]
            assert len(group)==3
            line=[label]
            for k in ("har","asc"):
                results=[r["models"][k] for r in group if k in r["models"]]
                if not results:
                    line.extend(["—","—"]); continue
                for item in results:
                    assert set(item["outputs_by_input_bits"])=={"0","1","2","3"}
                    canonical=tensors.setdefault(k,item["outputs_by_input_bits"])
                    assert canonical==item["outputs_by_input_bits"]
                line.extend([str(sum(r["completed"] for r in results)),
                             "%.3f"%(median(r["release_to_return"]["p95"] for r in results)/1000)])
            rows.append("| "+" | ".join(line)+" |")
        rows += ["","The outputs of each network matched bit-for-bit for the same four tensors "
                 "across all measured conditions. The transport and scheduling results in this report describe the F4 SRAM builds."]
    dest=base/"f4-swd-results"
    dest.mkdir(exist_ok=True)
    pressure_chart(full,dest/"uart-latency.svg")
    (dest/"RESULTS.md").write_text("\n".join(rows)+"\n")
    print("Replayed",len(full),"scheduling runs and",len(models) if opt.model_campaign else 0,
          "model runs; verified original flash against final dump.")


if __name__=="__main__":
    main()
