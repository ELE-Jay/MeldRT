"""Re-decode all four OS/runtime cells, verify outputs per tensor and summarize matched resets."""
import argparse
from functools import partial
import hashlib
import json
from pathlib import Path
from statistics import median
import struct

from report_windows import read, replay, sha, write_csv
from window_analysis import decode_window, trace_edges


def compare_output(model, actual, expected):
    if model=="har":
        def values(s):
            return struct.unpack("<5f",struct.pack("<5I",*s))
        tolerance=1e-4
    else:
        def values(s):
            return struct.unpack("<3b",bytes(s))
        tolerance=2
    a, e=values(actual), values(expected)
    error=max(abs(x-y) for x,y in zip(a,e))
    same_class=a.index(max(a))==e.index(max(e))
    return error,same_class,error<=tolerance and same_class


CELLS=("freertos-st","threadx-st","freertos-tflm","threadx-tflm")
RTTHREAD=("rtthread-st","rtthread-tflm")


def main(b, include_rtthread=False):
    dest=b/("f4-cross-results-rtthread" if include_rtthread else "f4-cross-results")
    dest.mkdir(exist_ok=True)
    root=b/"runs/f4-cross-v1"
    protocol=read(root/"protocol.json")
    rb=b/"build/f4-recorded-v1"
    inputs=read(rb/"recorded-inputs.json")
    frozen=(rb/"recorded-inputs.bin").read_bytes()
    for segment in inputs["segments"]:
        for j in segment["jobs"]:
            n=288 if j["model"]=="har" else 960
            assert hashlib.sha256(frozen[j["offset"]:j["offset"]+n]).hexdigest()==j["sha256"]
    ref_path=b/"runs/f4-recorded-v1"
    chip=read(ref_path/"chip.json")
    expected={(r,m,s) for r in (1,2,3) for m in range(10,16) for s in (0,1)}
    records={}
    gold={}
    jobs_out=[]
    deployed_st={}
    for name in CELLS+(RTTHREAD if include_rtthread else ()):
        original=name=="freertos-st"
        build=rb if original else b/"build/f4-cross-v1"/name
        run_name="f4-recorded-v1" if original else "f4-cross-v1/"+name
        path=b/"runs"/run_name
        assert read(path/"chip.json")==chip
        for filename,h in protocol["stimulus"].items():
            assert sha(build/filename)==h
        symbols=[l.split() for l in (build/"symbols.txt").read_text().splitlines() if l.strip()]
        if name.endswith("-st"):
            data=(build/"ccm-init.bin").read_bytes()
            for ident,count in (("s_har_ign_weights.",5556),("s_asc_weights.",7836)):
                only=[(int(w[0],16),int(w[1],16)) for w in symbols if len(w)==4 and w[-1].startswith(ident)]
                assert len(only)==1 and only[0][1]==count
                offset=only[0][0]-0x10000000
                assert offset>=0 and offset+count<=len(data)
                weights=hashlib.sha256(data[offset:offset+count]).hexdigest()
                assert deployed_st.setdefault(ident,weights)==weights
        else:
            code=(build/"workload.bin").read_bytes()
            for model in ("har","asc"):
                addrs=[int(w[0],16) for w in symbols if w[-1]=="f4_"+model+"_model"]
                assert len(addrs)==1
                offset=addrs[0]-0x20000000
                model_bytes=(b/"build/f4-cross-v1/tflm-runtime"/(model+".tflite")).read_bytes()
                assert offset>=0 and code[offset:offset+len(model_bytes)]==model_bytes
        rows,flash=replay(b,run_name,"windows",build/"workload.elf",partial(decode_window,manifest=inputs),"segment",36)
        assert {(int((r["run_id"]-r["mode"]*1000-r["segment"])//10000),r["mode"],r["segment"]) for r,_ in rows}==expected
        if original:
            baseline_flash=flash
            for r,_ in rows:
                if r["mode"] in (10,11):
                    for j in r["jobs"]:
                        k=(j["model"],j["source_id"])
                        assert gold.setdefault(k,j["outputs"])==j["outputs"]
            assert len(gold)==9
        assert flash==baseline_flash
        readback_hashes={x:sha(build/x) for x in ("workload.bin","ccm-init.bin")}
        for run_name_item in read(path/"completed-windows.json")["runs"]:
            folder=path/run_name_item
            attempt=(folder/read(folder/"verified.json")["capture"]).parent
            assert all(sha(attempt/part)==h for part,h in readback_hashes.items())
        stats={"physical_resets":len(rows),"elf_sha256":sha(build/"workload.elf"),
               "manifest_sha256":sha(path/"completed-windows.json"),
               "board_uart_frames":0,"uart_deadline_misses":0,"model_returns":0,
               "wrong_class":0,"outside_output_tolerance":0,"max_har_abs_error":0,"max_asc_code_error":0,
               "threadx_null_report_handles_reclassified":0}
        focal={"har":[],"asc":[]}
        solo={"har":[],"asc":[]}
        tx_max=[]
        for r,raw in rows:
            # In these two whole-call builds the native ThreadX exit hook passed NULL;
            # without a reporter, its unset task handle also compared equal to NULL.
            if name.startswith("threadx") and r["mode"]<14:
                stats["threadx_null_report_handles_reclassified"]+=sum(
                    tag==1 and who==2 for _,tag,who in trace_edges(raw))
            stats["board_uart_frames"]+=r["counts"]["board_uart_frames"]
            stats["uart_deadline_misses"]+=r["tx_late"]
            if r["counts"]["board_uart_frames"]:
                tx_max.append(r["tx_latency"]["max"])
            for j in r["jobs"]:
                model=j["model"]
                error,same,ok=compare_output(model,j["outputs"],gold[(model,j["source_id"])])
                stats["model_returns"]+=1
                stats["wrong_class"]+=int(not same)
                stats["outside_output_tolerance"]+=int(not ok)
                field="max_har_abs_error" if model=="har" else "max_asc_code_error"
                stats[field]=max(stats[field],error)
                wall=j["end"]-j["due"]
                service=j["end"]-j["start"]
                if r["mode"] in (10,11) and (model,j["source_id"]) in (("har",27),("asc",24)):
                    solo[model].append(service)
                if r["mode"]==15 and r["segment"]==1 and (model,j["source_id"]) in (("har",27),("asc",24)):
                    focal[model].append(wall)
                jobs_out.append(dict(config=name,run=r["run_id"],mode=r["mode"],segment=r["segment"],model=model,
                                     source_id=j["source_id"],released=j["due"],interrupt=j["irq"],selected=j["chosen"],
                                     network_start=j["start"],returned=j["end"],service_us=service,latency_us=wall,
                                     class_matches=int(same),max_output_error=error,passes=int(ok)))
        assert all(len(a)==3 for a in list(focal.values())+list(solo.values()))
        stats.update(focal_latency_us=focal,isolated_same_tensor_service_us=solo,max_board_uart_latency_us=max(tx_max),
                     results_admitted=stats["outside_output_tolerance"]==0)
        records[name]=stats
    bindings=read(b/"build/f4-cross-v1/tflm-runtime/model-bindings.json")
    assert deployed_st["s_har_ign_weights."]==bindings["har_ign"]["deployed_weight_sha256"]
    assert sha(b/"build/f4-cross-v1/tflm-runtime/asc.tflite")==sha(b/"vendor/cross-v1"/bindings["asc"]["original"])
    summary={"source":"same physical STM32F4 at 168 MHz with a 1 kHz tick and SWD-loaded SRAM firmware",
             "protocol_sha256":sha(root/"protocol.json"),"input_sha256":inputs["input_sha256"],
             "st_weight_blob_sha256":deployed_st,"model_bindings":bindings,
             "flash_sha256":baseline_flash,"cells":records,"timed_resets":sum(s["physical_resets"] for s in records.values()),
             "new_resets":sum(c["physical_resets"] for key,c in records.items() if key!="freertos-st"),
             "reused_resets":records["freertos-st"]["physical_resets"]}
    if include_rtthread:
        summary["rtthread_revision"]=(b/"vendor/rtthread-f407/REVISION").read_text().strip()
        summary["new_resets"]=sum(records[name]["physical_resets"] for name in RTTHREAD)
        summary["reused_resets"]=sum(records[name]["physical_resets"] for name in CELLS)
    (dest/"summary.json").write_text(json.dumps(summary,indent=2)+"\n")
    write_csv(dest/"matched-windows.csv",jobs_out)
    lines=["# STM32F4 OS and inference-engine comparison","",
           "The same nine recorded tensors were replayed under six release and reporting conditions in two trace intervals. "
           "Every cell contains three independent hardware resets per condition and interval. The original FreeRTOS/ST cell is reused. "
           "TFLM used the released int8 audio flatbuffer and the deployed motion parameters, with the dense lookup table expanded to float. "
           "The TFLM adapter copies inputs into its arena inside timed service. "
           "The ST adapter supplies an input pointer. The engines have different weight and scratch placement in on-chip SRAM/CCM. "
           "Within each cell the first reset round used the same order and later rounds used a repeatable shuffle. Cells were acquired in blocks. "
           "For ThreadX whole-call modes without a reporter, switch tag 2 denotes exit to no thread because the reporter handle is null. "
           "The decoder counts these markers separately. Release, network return, and UART endpoints are independent of this tag.",
           "", "Median milliseconds for held-out motion window 27 and audio window 24. The solo columns time the network call. "
           "The dual columns time nominal release to return with 50 Hz reporting. UART completion is measured at the board.",
           "", "| Configuration | Solo motion | Solo audio | Dual motion | Dual audio | Correct outputs | UART late / sent |",
           "|---|---:|---:|---:|---:|---:|---:|"]
    for label,s in records.items():
        times=[median(s[group][kind])/1000.0 for group in ("isolated_same_tensor_service_us","focal_latency_us") for kind in ("har","asc")]
        lines.append("| {} | {:.3f} | {:.3f} | {:.3f} | {:.3f} | {}/{} | {}/{} |".format(label,*times,
                     s["model_returns"]-s["outside_output_tolerance"],s["model_returns"],s["uart_deadline_misses"],s["board_uart_frames"]))
    lines+=["","Matched outputs are compared with the archived standalone ST outputs, including signed int8 conversion. "
            "The point estimates concern the stated inputs, kernel configurations, compiler, memory layout and measurement boundaries. "
            "The recordings capture inference and board-side reporting. Label accuracy and host receipt require separate observations."]
    (dest/"RESULTS.md").write_text("\n".join(lines)+"\n")
    print("\n".join(lines[-8:]))
    print("All cells meet the frozen output rule:",all(s["results_admitted"] for s in records.values()))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("base",type=Path)
    p.add_argument("--include-rtthread",action="store_true")
    args=p.parse_args()
    main(args.base.resolve(),args.include_rtthread)
