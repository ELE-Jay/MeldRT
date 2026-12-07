"""Replay individual board captures and export scheduling results on leon."""
import argparse
import csv
from functools import partial
import hashlib
import json
from pathlib import Path
from statistics import median
import struct

from analyze import decode, decode_model_control, describe
from window_analysis import decode_window, trace_edges


def read(path):
    return json.loads(path.read_text())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def replay(base, run_name, plan, fwpath, decoder, parameter, expected):
    folder=base/"runs"/run_name
    manifest=read(folder/("completed-"+plan+".json"))
    assert sha(fwpath)==manifest["firmware_sha256"] and len(set(manifest["runs"]))==len(manifest["runs"])==expected
    records=[]
    for name in manifest["runs"]:
        path=folder/name
        rec=read(path/"verified.json")
        assert rec["firmware_sha256"]==manifest["firmware_sha256"]
        capture=path/rec["capture"]
        assert sha(capture)==rec["capture_sha256"]
        raw=capture.read_bytes()
        ref=0 if rec["mode"]==1 else manifest["reference_cycles"]
        result=decoder(raw,rec["run_id"],rec["mode"],rec[parameter],ref)
        assert all(rec[k]==v for k,v in result.items())
        records.append((rec,raw))
    assert len({rec["run_id"] for rec,raw in records})==expected
    restored=sorted(folder.glob("connection-*/restored.json"))[-1]
    original=sha(folder/"original-flash.bin")
    assert sha(restored.parent/"flash-after.bin")==read(restored)["final_sha256"]==original
    return records,original


def write_csv(path,rows):
    with path.open("w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def timeline(plt, trials, segment, spec, out):
    colors={"asc":"#3b6da8","har":"#bd662a",0:"#e6e8eb",1:"#556e90",2:"#208568",3:"#888f99"}
    fig,axes=plt.subplots(2,1,figsize=(8.6,3.8),sharex=True)
    focus=spec["focus_us"]
    for ax,mode in zip(axes,(14,15)):
        r,raw=next((r,raw) for r,raw in trials if r["mode"]==mode and r["segment"]==segment)
        traces=trace_edges(raw)
        # These intervals start at actual FreeRTOS switch-in markers. Time before
        # the first marker stays empty. The third lane shows observed interrupts.
        switches=[(t,who) for t,tag,who in traces if tag==1]
        for (t,who),(end,_) in zip(switches,switches[1:]+[(focus+46000,None)]):
            ax.broken_barh([((t-focus)/1000,(end-t)/1000)],(.83,.31),facecolors=colors[who])
        for tag in (2,4):
            entry=None
            for t,ev,_ in traces:
                if ev==tag: entry=t
                if ev==tag+1 and entry is not None:
                    ax.vlines((entry-focus)/1000, .18,.39, color="#656a72" if tag==4 else "#983c49",linewidth=.65)
                    entry=None
        for j in r["jobs"]:
            if focus-3000<=j["due"]<=focus+46000:
                start, end=(j[k]-focus for k in ("start","end"))
                ax.broken_barh([(start/1000,(end-start)/1000)],(1.5,.40),facecolors=colors[j["model"]],alpha=.85)
                ax.text((start+end)/2000,1.70,j["model"].upper(),ha="center",va="center",fontsize=8,color="white")
                ax.plot((j["due"]-focus)/1000,1.98,marker="v",markersize=4,color=colors[j["model"]])
        ax.set_yticks([.29,.98,1.7])
        ax.set_yticklabels(["IRQ entry","Running task","Model call"],fontsize=8)
        ax.set_xlim(-3,46); ax.set_ylim(0,2.12)
        ax.set_title("ASC first on tie" if mode==14 else "Shorter recorded service first on tie",loc="left",fontsize=10)
        for side in ("top","right","left"): ax.spines[side].set_visible(False)
    from matplotlib.patches import Patch
    axes[-1].set_xlabel("Board time from focal release (ms)")
    fig.legend(handles=[Patch(color=colors[k],label=x) for k,x in ((1,"Model task"),(2,"Reporting task"),(3,"Controller"),(0,"Idle"))],
               loc="lower center",ncol=4,frameon=False,fontsize=8)
    fig.tight_layout(rect=(0,.09,1,1))
    fig.savefig(str(out),format="svg"); plt.close(fig)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("base",type=Path)
    opt=p.parse_args(); b=opt.base.resolve()
    dest=b/"f4-window-results"; dest.mkdir(exist_ok=True)
    wbuild=b/"build/f4-recorded-v1"; mbuild=b/"build/f4-models-v2"
    meta=read(wbuild/"recorded-inputs.json")
    moment=read(b/"runs/f4-recorded-quant-v1/verified.json")
    assert moment["elf_sha256"]==sha(wbuild/"workload.elf")
    assert moment["on_board_scale"]==meta["asc_input_scale"] and moment["on_board_zero"]==meta["asc_input_zero_point"]
    maintained=sha(b/"build/f4-recorded-checked/workload.elf")
    for control,status in (("valid",0),("wrong-scale",96),("wrong-zero",96)):
        q=read(b/"runs"/("f4-recorded-control-"+control+"-v1")/"verified.json")
        assert q["elf_sha256"]==maintained and q["guard_control"]==control and q["status_before_reset"]==status
        assert q["timed_windows"]==0 and q["original_flash_sha256"]==moment["original_flash_sha256"]
    assert all(sha(b/k)==v for k,v in meta["sources"].items())
    packed=(wbuild/"recorded-inputs.bin").read_bytes()
    assert hashlib.sha256(packed).hexdigest()==meta["input_sha256"]
    for spec in meta["segments"]:
        for j in spec["jobs"]:
            size=288 if j["model"]=="har" else 960
            assert hashlib.sha256(packed[j["offset"]:j["offset"]+size]).hexdigest()==j["sha256"]
    assert len({j["sha256"] for spec in meta["segments"] for j in spec["jobs"]})==9
    windows,original=replay(b,"f4-recorded-v1","windows",wbuild/"workload.elf",partial(decode_window,manifest=meta),"segment",36)
    controls,orig2=replay(b,"f4-model-controls-v1","model-controls",mbuild/"workload.elf",decode_model_control,"nominal_ms",6)
    models,orig3=replay(b,"f4-models-v2","models",mbuild/"workload.elf",decode,"nominal_ms",18)
    original_pressure,orig4=replay(b,"f4-swd-v2","full",b/"build/f4-swd/workload.bin",decode,"nominal_ms",33)
    assert original==orig2==orig3==orig4==moment["original_flash_sha256"]
    # Require an independent solo reference for every output of every shared-worker configuration.
    solo={}
    metrics=[]
    tx=[]
    for r,raw in windows:
        for j in r["jobs"]:
            if r["mode"] in (10,11):
                key=(j["model"],j["source_id"])
                prior=solo.setdefault(key,j["outputs"]); assert prior==j["outputs"]
    for r,raw in windows:
        for j in r["jobs"]:
            assert solo[(j["model"],j["source_id"])]==j["outputs"]
            metrics.append(dict(run=r["run_id"],segment=r["segment"],mode=r["mode"],model=j["model"],
                                source_window=j["source_id"],due_us=j["due"],selected_us=j["chosen"],start_us=j["start"],
                                end_us=j["end"],eligible_mask=j["mask"],release_to_call_us=j["start"]-j["due"],
                                release_to_return_us=j["end"]-j["due"]))
        if r["mode"]>=14:
            tx.append(dict(run=r["run_id"],segment=r["segment"],mode=r["mode"],frames=r["counts"]["board_uart_frames"],
                           late=r["tx_late"],p95_us=r["tx_latency"]["p95"],max_us=r["tx_latency"]["max"]))
    assert len(solo)==9 and len(metrics)==135 and sum(r["frames"] for r in tx)==1200
    write_csv(dest/"model-windows.csv",metrics); write_csv(dest/"board-uart.csv",tx)
    rows=["# Recorded-input window contention on STM32F4","",
          "36 two-second real-board runs, three independent resets per condition and interval. "
          "The model inputs were assembled on leon from the ST bus recording and motion test sequences. "
          "Window releases reproduce the nominal application cadence. A 38 ms motion sample interval yields "
          "a HAR window every 912 ms. The first complete audio window is ready at 1056 ms "
          "(64 ms initial frame plus 31 hops of 32 ms), followed by 1024 ms steps.",
          "", "Two selected two-second intervals start at 15.500 and 23.800 s in the source timelines. "
          "They contain the first simultaneous HAR/ASC window release at 16.416 s and the first HAR "
          "window (24.624 s) released during an isolated ASC-duration interval beginning at 24.608 s. "
          "Both trials launch preassembled inputs from SRAM, starting idle in each interval. "
          "Trace origins, durations, IDs, binary input hashes and source hashes are in the build manifest.",
          "", "The single model worker uses the upstream ASC-before-motion order as its tie baseline. "
          "The alternative chooses the shorter previous solo call only when both inputs are ready. "
          "Calibration medians were HAR {} µs and ASC {} µs. The reporting task uses higher priority. "
          "Only complete network invocations can be reordered. Tensor checksums are included in dispatch-to-return time. "
          "All 135 model outputs matched the solo output for their own source window.".format(meta["history_us"]["har"],meta["history_us"]["asc"]),
          "", "Median from release to network return for the focal window over three resets (ms).",
          "", "| Source interval | Report task | Dispatch rule | HAR | ASC |", "|---|---|---|---:|---:|"]
    focus_rows=[]
    for segment,har_id,asc_id in ((0,18,16),(1,27,24)):
        for mode in (12,13,14,15):
            values={}
            for model,idx in (("har",har_id),("asc",asc_id)):
                vals=[m["release_to_return_us"] for m in metrics if m["segment"]==segment and m["mode"]==mode
                      and m["model"]==model and m["source_window"]==idx]
                assert len(vals)==3
                values[model]=median(vals)
            choice="ASC first" if mode in (12,14) else "shorter history first"
            rows.append("| {} | {} | {} | {:.3f} | {:.3f} |".format(
                "Simultaneous" if segment==0 else "HAR arrives 16 ms later","50 Hz" if mode>=14 else "off",
                choice,values["har"]/1000,values["asc"]/1000))
            focus_rows.append(dict(segment=segment,mode=mode,har_median_us=values["har"],asc_median_us=values["asc"]))
    samples=[]
    for mode,group in ((1,controls),(7,models)):
        for r,raw in group:
            if r["mode"]!=mode: continue
            samples.append(dict(run=r["run_id"],mode=mode,count=r["counts"]["sample_completions"],
                                irq_entry_p95=r["release_to_observed_irq"]["p95"],isr_body_p95=r["instrumented_isr_body"]["p95"],
                                ready_to_switch_p95=r["ready_to_switch_in"]["p95"],
                                release_to_result_p95=r["release_to_block_mean"]["p95"],
                                release_to_result_max=r["release_to_block_mean"]["max"]))
    assert len(samples)==6 and sum(r["count"] for r in samples)==600
    write_csv(dest/"same-image-adc.csv",samples)
    rows+=["","## Same-image ADC control","",
           "These ADC controls and the three original ADC-plus-ASC runs share one ELF. "
           "Each run releases 100 blocks of four conversions at 50 ms intervals. Timing uses 1 µs ticks. "
           "A zero tick difference means that both reads fell in the same timer tick. "
           "The ISR body and ready-to-switch intervals overlap and should not be added.","",
           "| Condition | Blocks | IRQ entry P95 (µs) | ISR body P95 (µs) | Ready to switch P95 (µs) | Total P95 (µs) | Observed max (µs) |",
           "|---|---:|---:|---:|---:|---:|---:|"]
    for mode in (1,7):
        s=[r for r in samples if r["mode"]==mode]
        row=["ADC only" if mode==1 else "ADC + ASC",str(sum(r["count"] for r in s))]
        row.extend(str(median(r[k] for r in s)) for k in ("irq_entry_p95","isr_body_p95","ready_to_switch_p95","release_to_result_p95"))
        row.append(str(max(r["release_to_result_max"] for r in s)))
        rows.append("| "+" | ".join(row)+" |")
    uart_control=[]
    for mode,group in ((3,controls),(8,models),(9,models)):
        for r,raw in group:
            if r["mode"]==mode:
                uart_control.append(dict(mode=mode,run=r["run_id"],tx_done=r["counts"]["frames_tx_complete"],
                                         p95_us=r["release_to_uart_tc"]["p95"],max_us=r["release_to_uart_tc"]["max"],
                                         deadline_misses=r["missed_20ms_including_unsent"]))
    assert len(uart_control)==9
    write_csv(dest/"same-image-uart.csv",uart_control)
    rates=[]
    for r,raw in original_pressure:
        if r["mode"]==1: continue
        frames=list(struct.iter_unpack("<3I",raw[4128:7128]))
        during=sum(0<done<=5000000 for _,done,_ in frames)
        intervals=[done-start for start,done in struct.iter_unpack("<2I",raw[7128:7288]) if done]
        rates.append(dict(mode=r["mode"],nominal_ms=r["nominal_ms"],run=r["run_id"],released=250,
                          complete_by_5s=during,board_frames_per_s=during/5.,complete_after_drain=sum(done>0 for _,done,_ in frames),
                          on_time=250-r["missed_20ms_including_unsent"],long_wall_p50_us=describe(intervals)["p50"]))
    for r in rates:
        baseline=median(x["board_frames_per_s"] for x in rates if x["mode"]==r["mode"] and x["nominal_ms"]==0)
        r["normalized_board_rate"]=r["board_frames_per_s"]/baseline
    write_csv(dest/"synthetic-board-throughput.csv",rates)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    for i,name in enumerate(("simultaneous","later-arrival")):
        timeline(plt,windows,i,meta["segments"][i],dest/("timeline-"+name+".svg"))
    fig,ax=plt.subplots(1,2,figsize=(7.5,2.8))
    identical=len({r["normalized_board_rate"] for r in rates})==1
    for mode,label,sty in ((2,"Shared FIFO","o-"),(3,"Preemptible reporting","s-")):
        loads=[0,50,100,150,200]
        sub=[[r for r in rates if r["mode"]==mode and r["nominal_ms"]==ms] for ms in loads]
        if not identical or mode==2:
            left_label="Both policies" if identical else label
            ax[0].plot(loads,[median(r["normalized_board_rate"] for r in g) for g in sub],sty,label=left_label)
        ax[1].plot(loads,[100*sum(r["on_time"] for r in g)/750 for g in sub],sty,label=label)
    for a in ax:
        a.set_xticks(loads); a.set_xlabel("Calibrated long work (ms)"); a.spines["top"].set_visible(False); a.spines["right"].set_visible(False)
    ax[0].set_ylabel("Normalized board TX rate"); ax[0].set_ylim(.89,1.025)
    ax[1].set_ylabel("Frames on time (%)"); ax[1].set_ylim(0,105)
    ax[0].legend(loc="lower left",fontsize=8,frameon=False)
    ax[1].legend(loc="lower left",fontsize=8,frameon=False)
    fig.tight_layout(); fig.savefig(str(dest/"throughput.svg")); plt.close(fig)
    peak=[r for r in rates if r["nominal_ms"]==200]
    high_load_note="At nominal 200 ms load, "+", ".join(
        "{} observed {:.1f} board transmissions/s and {}/{} frames on time".format(
            label,median(r["board_frames_per_s"] for r in peak if r["mode"]==mode),
            sum(r["on_time"] for r in peak if r["mode"]==mode),sum(r["released"] for r in peak if r["mode"]==mode))
        for mode,label in ((2,"FIFO"),(3,"preemptible reporting")))+". "
    rows+=["","Across the recorded-window trials with reporting, all {} of {} board transmissions met 20 ms. "
           "The per-run P95 range was {}–{} µs. The UART endpoint is the on-board transmission-complete flag."
           .format(sum(r["frames"]-r["late"] for r in tx),sum(r["frames"] for r in tx),
                   min(r["p95_us"] for r in tx),max(r["p95_us"] for r in tx)),
           "", "The model-call lane in the two timelines includes time preempted by other tasks. "
           "The running-task lane uses FreeRTOS switch-in hooks. SysTick and TIM2 observations are shown separately. "
           "Model phase boundaries inside the vendor call are not scheduling opportunities in this harness.",
           "", "The throughput CSV and figure reuse the original 30 synthetic pressure runs. "
           "The five-second rate counts board transmissions completed by the end of the release interval, "
           "including the start-up interval, and is normalized by each policy's own zero-load control. "
           +high_load_note+"Frames completed during drain are listed separately. PC receipt, sensor/DMA loss, classification "
           "accuracy and stage-aware scheduling benefit remain outside these measurements.",
           "", "The timed ELF's quantization guard checked metadata presence. A separate pre-timing control "
           "read the live initialized ASC descriptor in that same ELF. Its signed 30×32 input, scale and zero point "
           "matched the host tensor generator. The maintained firmware admitted the valid descriptor and "
           "rejected independently altered scale and zero point before it released any workload."]
    (dest/"RESULTS.md").write_text("\n".join(rows)+"\n")
    result={"new_timed_runs":42,"recorded_window_runs":36,"same_elf_controls":6,"previous_timed_runs_reused":51,
            "model_returns":len(metrics),"verified_unique_inputs":len(solo),"board_tx":sum(r["frames"] for r in tx),
            "late_tx":sum(r["late"] for r in tx),"focus_results":focus_rows,"original_flash_sha256":original}
    (dest/"summary.json").write_text(json.dumps(result,indent=2)+"\n")
    print("Verified 93 timed board runs; wrote",dest)


if __name__=="__main__":
    main()
