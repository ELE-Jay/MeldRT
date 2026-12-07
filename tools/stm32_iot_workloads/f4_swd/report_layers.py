"""Replay the matched information-control experiment and write private results on leon."""
import argparse
from functools import partial
import json
from pathlib import Path
from statistics import median

from layer_analysis import calibrate, decode_layers
from report_windows import read, replay, sha, write_csv
from window_analysis import trace_edges


NAMES={15:"Whole calls",16:"OS history",17:"Layer information",18:"First available boundary"}


def plot(dest, runs, focus, inactive_label="Idle"):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    colors={"asc":"#386da9","har":"#c66b24", "uart":"#21826a","model":"#6c84a0"}
    fig,axes=plt.subplots(3,1,figsize=(8.4,5.0),sharex=True)
    latest=max(j["end"] for r,_ in runs if r["mode"] in (15,16,17) for j in r["jobs"]
               if (j["model"],j["source_id"]) in (("har",27),("asc",24)))
    right=max(43,(latest-focus+999)//1000+1)
    for ax,mode in zip(axes,(15,16,17)):
        r,raw=next((r,raw) for r,raw in runs if r["mode"]==mode)
        for n in r["nodes"]:
            if n["model"]=="asc" and n["source_id"]==24:
                t=(n["begin"]-focus)/1000; w=(n["end"]-n["begin"])/1000
                ax.broken_barh([(t,w)],(1.5,.45),facecolors=colors["asc"],edgecolors="white",linewidth=.5)
                if w>1:
                    ax.text(t+w/2,1.72,str(n["layer"]+1),ha="center",va="center",fontsize=8,color="white")
                if n["available"]:
                    ax.plot((n["end"]-focus)/1000,2.05,marker="v",color="#2c2c2c",markersize=4)
        j=next(j for j in r["jobs"] if j["model"]=="har" and j["source_id"]==27)
        ax.broken_barh([((j["start"]-focus)/1000,(j["end"]-j["start"])/1000)],(.85,.37),facecolors=colors["har"])
        switches=[(t,who) for t,tag,who in trace_edges(raw) if tag==1]
        for (start,who),(end,_) in zip(switches,switches[1:]+[(focus+46000,0)]):
            color={1:colors["model"],2:colors["uart"],3:"#9b99a0",0:"#ecebed"}[who]
            ax.broken_barh([((start-focus)/1000,(end-start)/1000)],(.19,.35),facecolors=color)
        ax.axvline(16,color=colors["har"],linestyle="--",linewidth=.85)
        ax.set_yticks([.35,1.04,1.72]);ax.set_yticklabels(["Running task","HAR call","ASC layers"],fontsize=8)
        ax.set_title(NAMES[mode],loc="left",fontsize=10)
        ax.set_ylim(.05,2.15); ax.set_xlim(-1,right)
        for side in ("top","right","left"): ax.spines[side].set_visible(False)
    axes[-1].set_xlabel("Board time from ASC window release (ms); dashed line marks HAR release")
    fig.legend(handles=[Patch(color=colors["model"],label="Model worker"),Patch(color=colors["uart"],label="Reporting task"),
                        Patch(color="#ecebed",label=inactive_label)],loc="lower center",ncol=3,frameon=False,fontsize=8)
    fig.tight_layout(rect=(0,.055,1,1))
    fig.savefig(str(dest/"timeline-checkpoints.svg"));plt.close(fig)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("base",type=Path);opt=p.parse_args()
    b=opt.base.resolve(); root=b/"runs"; dest=b/"f4-window-results"
    old_summary=read(dest/"summary.json")
    build=b/"build/f4-layer-v1"; image=build/"workload.elf"; inputs=read(build/"recorded-inputs.json")
    prior_file=root/"f4-layer-protocol-v1/frozen-priors.json"
    calibrate(b,prior_file)
    priors=read(prior_file)["words"]
    done=[]
    for campaign,plan,prior,count in (("f4-layer-calibration-v1","layer-calibration",[0]*9,6),
                                      ("f4-layer-test-v1","layer-test",priors,12)):
        records,orig=replay(b,campaign,plan,image,partial(decode_layers,manifest=inputs,priors=prior),"segment",count)
        assert orig==old_summary["original_flash_sha256"]
        done.append(records)
    training,trials=done
    solo={}
    for f in (root/"f4-recorded-v1").glob("r*-window-*/verified.json"):
        rr=read(f)
        if rr["mode"] in (10,11):
            for j in rr["jobs"]:
                k=(j["model"],j["source_id"])
                assert solo.setdefault(k,j["outputs"])==j["outputs"]
    assert len(solo)==9
    for r,_ in training+trials:
        assert all(j["outputs"]==solo[(j["model"],j["source_id"])] for j in r["jobs"])
    raw_rows=[]; returns=[]; summary={}
    for mode in NAMES:
        group=[r for r,_ in trials if r["mode"]==mode]; assert len(group)==3
        lat={"asc":[],"har":[]}; switches=[]; offers=[]; order=[]
        for r in group:
            considered=[n for n in r["nodes"] if n["available"]]
            offers.append(len(considered));switches.append(sum(n["switched"] for n in considered))
            order.append([n["layer"]+1 for n in considered])
            for n in r["nodes"]:
                raw_rows.append(dict(run=r["run_id"],mode=mode,**n))
            for j in r["jobs"]:
                returns.append(dict(run=r["run_id"],mode=mode,model=j["model"],source_id=j["source_id"],
                                    release_us=j["due"],chosen_us=j["chosen"],started_us=j["start"],returned_us=j["end"]))
                if (j["model"],j["source_id"]) in (("asc",24),("har",27)):
                    lat[j["model"]].append(j["end"]-j["due"])
        summary[mode]={"har_us":int(median(lat["har"])),"asc_us":int(median(lat["asc"])),"har_reset_us":lat["har"],
                       "asc_reset_us":lat["asc"],"considered_layers_by_reset":order,"considered":sum(offers),
                       "switched":sum(switches),"uart_frames":sum(r["counts"]["board_uart_frames"] for r in group),
                       "late":sum(r["tx_late"] for r in group),"min_stack_free_words":min(r["model_stack_free_words"] for r in group)}
    write_csv(dest/"checkpoint-events.csv",raw_rows);write_csv(dest/"checkpoint-returns.csv",returns)
    # Compare the measured access and decision for each independent reset, not just pooled endpoints.
    # Run IDs contain a mode-dependent term; the ordinal is the independently randomized campaign round.
    def round_choices(mode):
        return sorted(((r["run_id"]-1000*mode-r["segment"])//10000,
                       [(n["layer"],n["switched"]) for n in r["nodes"] if n["available"]]) for r,_ in trials if r["mode"]==mode)
    hz=round_choices(16);vz=round_choices(17)
    changed=sum(a[1]!=z[1] for a,z in zip(hz,vz))
    assert [a[0] for a in hz]==[1,2,3]==[a[0] for a in vz]
    assert summary[18]["switched"]==3
    hooks=next(x for x in old_summary["focus_results"] if x["mode"]==15 and x["segment"]==1)
    rows=["# Model-stage visibility at real layer boundaries","",
          "The same instrumented firmware ran all four conditions on the F4. "
          "The reporting task had higher FreeRTOS priority. Each condition received the same prerecorded windows "
          "and the same higher-priority 50 Hz board UART workload. The ASC and HAR requests were released at "
          "24.608 s and 24.624 s of the source timeline. Both executed in the same model thread. "
          "The experimental callback can run the waiting HAR instance between two ASC operators and then return "
          "to the suspended ASC call. This action was tested using separate network instances and activation buffers.",
          "", "All operator calls were bracketed with the same hooks in all conditions. The hidden arm received "
          "the estimated remaining ASC service from the whole-job history minus elapsed model-task time. "
          "The visible arm received the historical remaining time at the completed ASC layer. Elapsed model-task "
          "time excludes periods switched to other tasks and includes short exception handling while that task "
          "owns the CPU. Both applied the same decision: switch if remaining ASC service exceeds the HAR estimate.",
          "", "Six independent solo resets on earlier windows supplied the frozen estimates. The estimates for "
          "whole dispatched HAR and ASC jobs were {} and {} µs. Remaining ASC estimates after layers 1–7 "
          "were {} µs. The evaluation interval was selected from prior whole-call traces because it contained contention. "
          "It was withheld from layer calibration.".format(priors[0],priors[1],priors[2:]),
          "", "Focal window release to network return, median of three independent resets (ms).",
          "", "| Policy | HAR | ASC | Evaluated checkpoints | HAR switches | UART late / frames |",
          "|---|---:|---:|---:|---:|---:|"]
    for mode,s in summary.items():
        rows.append("| {} | {:.3f} | {:.3f} | {} | {} | {}/{} |".format(NAMES[mode],s["har_us"]/1000,s["asc_us"]/1000,
                    s["considered"],s["switched"],s["late"],s["uart_frames"]))
    rows+=["","The two information arms made different action sequences in {}/3 matched resets. "
           "The first-boundary control executed HAR inside the open ASC invocation in {}/3 resets, "
           "and all returns matched the prior isolated output for the same tensor.".format(changed,summary[18]["switched"]),
           "", "Without hooks, the previous whole-call baseline observed HAR {:.3f} ms and ASC {:.3f} ms. "
           "With the observer and the same whole-call scheduling rule, the corresponding times were {:.3f} and "
           "{:.3f} ms. The comparison includes the increment in instrumentation and any code-layout effects. "
           "The smallest observed unused model-task stack was {} 32-bit words."
           .format(hooks["har_median_us"]/1000,hooks["asc_median_us"]/1000,summary[15]["har_us"]/1000,
                   summary[15]["asc_us"]/1000,min(x["min_stack_free_words"] for x in summary.values())),
           "", "This observation covers one held-out contention pattern with four returning windows per reset. "
           "Source recording, tensor construction and hardware model-inference latency are separate stages. "
           "The experiment does not establish sensor window loss, PC receipt, classification accuracy, or a general effect of stage information."]
    (dest/"LAYER_RESULTS.md").write_text("\n".join(rows)+"\n")
    out={"instrumented_timed_runs":18,"calibration_resets":6,"evaluation_resets":12,
         "new_timed_runs_including_previous_step":old_summary["new_timed_runs"]+18,
         "total_timed_runs":old_summary["previous_timed_runs_reused"]+old_summary["new_timed_runs"]+18,
         "calibration_model_returns":sum(len(r["jobs"]) for r,_ in training),
         "evaluation_model_returns":sum(len(r["jobs"]) for r,_ in trials),
         "changed_decision_sequences":changed,"policies":summary,
         "protocol_sha256":sha(root/"f4-layer-protocol-v1/protocol.json"),"elf_sha256":sha(image)}
    (dest/"layer-summary.json").write_text(json.dumps(out,indent=2)+"\n")
    plot(dest,trials,inputs["segments"][1]["focus_us"])
    print("Replayed the layer calibration and 12 held-out boots; matched decision sequences differed in",changed,"of 3 rounds.")


if __name__=="__main__":
    main()
