"""Replay native TFLM operator intervals and compare decisions made on a held-out trace."""
import argparse
from functools import partial
import json
from pathlib import Path
from statistics import median

from layer_analysis import calibrate, decode_layers, TFLM_SEQUENCE
from report_cross import compare_output
from report_windows import read, replay, sha, write_csv
from report_layers import plot


def read_solos(folder):
    result={}
    for path in folder.glob("r*-*-window-*/verified.json"):
        rec=read(path)
        assert rec["mode"] in (10,11)
        for j in rec["jobs"]:
            key=(j["model"],j["source_id"])
            assert result.setdefault(key,j["outputs"])==j["outputs"]
    assert len(result)==9
    return result


def main(base):
    build=base/"build/f4-cross-v1/threadx-tflm-layers"
    root=base/"runs/f4-cross-v1"
    dest=base/"f4-cross-results"
    baseline=read(dest/"summary.json")
    assert all(c["results_admitted"] for c in baseline["cells"].values())
    inputs=read(build/"recorded-inputs.json")
    priors_path=root/"threadx-tflm-priors.json"
    calibrate(base,priors_path,root/"threadx-tflm-layer-calibration",build)
    priors=read(priors_path)["words"]
    solos=read_solos(root/"threadx-tflm")
    original=read_solos(base/"runs/f4-recorded-v1")
    count=0
    for plan,n,words in (("layer-calibration",6,[0]*9),("layer-test",12,priors)):
        campaign="f4-cross-v1/threadx-tflm-"+plan
        decoder=partial(decode_layers,manifest=inputs,priors=words,op_sequence=TFLM_SEQUENCE)
        records,flash=replay(base,campaign,plan,build/"workload.elf",decoder,"segment",n)
        assert flash==baseline["flash_sha256"] and read(base/"runs"/campaign/"chip.json")==read(root/"threadx-tflm/chip.json")
        for r,_ in records:
            for j in r["jobs"]:
                key=(j["model"],j["source_id"])
                assert j["outputs"]==solos[key] and compare_output(key[0],j["outputs"],original[key])[2]
                count+=1
    rows=[]; cases={}; choices={}
    for mode in (15,16,17,18):
        group=[r for r,_ in records if r["mode"]==mode]
        assert len(group)==3
        times={"har":[],"asc":[]}; rounds=[]
        for r in group:
            ordinal=(r["run_id"]-mode*1000-r["segment"])//10000
            decisions=[(n["layer"]+1,n["switched"]) for n in r["nodes"] if n["available"]]
            rounds.append((ordinal,decisions))
            for j in r["jobs"]:
                if (j["model"],j["source_id"]) in (("har",27),("asc",24)):
                    times[j["model"]].append(j["end"]-j["due"])
            for node in r["nodes"]:
                rows.append(dict(mode=mode,reset=ordinal,**node))
        choices[mode]=dict(rounds)
        assert set(choices[mode])=={1,2,3}
        cases[mode]={"har_latency_us":int(median(times["har"])),"asc_latency_us":int(median(times["asc"])),
                     "per_reset_us":times,"round_actions":rounds,"switches":sum(a for _,d in rounds for _,a in d),
                     "uart_frames":sum(r["counts"]["board_uart_frames"] for r in group),
                     "uart_late":sum(r["tx_late"] for r in group),
                     "minimum_free_stack_words":min(r["model_stack_free_words"] for r in group)}
    changed=sum(choices[16][i]!=choices[17][i] for i in (1,2,3))
    stats={"protocol_sha256":sha(root/"stage-protocol.json"),"elf_sha256":sha(build/"workload.elf"),
           "priors_sha256":sha(priors_path),"calibration_resets":6,"held_out_resets":12,
           "outputs_verified_against_both_references":count,"changed_hidden_vs_visible_runs":changed,
           "cases":cases,"op_codes":{"11":"CONV_2D","12":"DEPTHWISE_CONV_2D","13":"MAX_POOL_2D","14":"FULLY_CONNECTED","15":"SOFTMAX"}}
    (dest/"stage-summary.json").write_text(json.dumps(stats,indent=2)+"\n")
    write_csv(dest/"threadx-tflm-checkpoint-events.csv",rows)
    plot(dest,records,inputs["segments"][1]["focus_us"],inactive_label="Idle or switching")
    names={15:"Whole calls",16:"Whole-call history",17:"Layer history",18:"First available boundary"}
    lines=["# Model-stage information on ThreadX with TensorFlow Lite Micro","",
           "Three independent resets per policy replayed the held-out 16 ms stagger and higher-priority 50 Hz reporting. "
           "Six other resets with earlier inputs supplied whole-job and remaining-stage costs before the held-out trials. "
           "Each callback follows the actual TFLM operator invocation and can dispatch a second interpreter. "
           "HAR and ASC have independent tensor arenas. The two information policies use the same decision threshold.","",
           "| Policy | Motion release-to-return (ms) | Audio release-to-return (ms) | Switches | UART late/total |",
           "|---|---:|---:|---:|---:|"]
    for mode,v in cases.items():
        lines.append("| {} | {:.3f} | {:.3f} | {} | {}/{} |".format(names[mode],v["har_latency_us"]/1000,
                     v["asc_latency_us"]/1000,v["switches"],v["uart_late"],v["uart_frames"]))
    lines+=["","The hidden and stage-visible modes made different decision sequences in {}/3 matched resets. "
            "The smallest observed worker-stack headroom was {} words. The raw records preserve each candidate decision and the time of each nested return."
            .format(changed,min(v["minimum_free_stack_words"] for v in cases.values()))]
    (dest/"STAGE_RESULTS.md").write_text("\n".join(lines)+"\n")
    print("\n".join(lines[-7:]))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("base",type=Path)
    main(p.parse_args().base.resolve())
