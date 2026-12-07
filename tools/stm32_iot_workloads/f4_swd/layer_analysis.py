"""Validate real layer boundaries, causal decisions, re-entry and frozen service estimates."""
import argparse
import hashlib
import json
import struct
from pathlib import Path
from statistics import median

from window_analysis import HEADER, WINDOW, FRAME, TRACE_COUNT, decode_window


PREFIX=HEADER.size+5*WINDOW.size+(100+TRACE_COUNT)*FRAME.size
OP_SEQUENCE={"har":[1,2,2,3],"asc":[4,4,5,5,6,3,6]}
TFLM_SEQUENCE={"har":[11,13,14,14,15],"asc":[12,13,11,13,14,14,15]}


def decode_layers(data,run_id,mode,segment,ref,manifest,priors,op_sequence=OP_SEQUENCE):
    if len(data)!=PREFIX+(15+5*7*7)*4:
        raise ValueError("Unexpected layer observer layout")
    result=decode_window(data[:PREFIX],run_id,mode,segment,ref,manifest,allow_checkpoint=mode>=16)
    hdr=struct.unpack_from("<15I",data,PREFIX)
    stack,*rest=hdr
    if stack<32 or list(hdr[1:10])!=priors:
        raise ValueError("Stack headroom or prior mismatch")
    result["model_stack_free_words"]=stack
    spec=manifest["segments"][segment]
    by_key={(j["model"],j["source_id"]):j for j in result["jobs"]}
    nodes=[]
    for idx in range(5):
        count=hdr[10+idx]
        job=None
        if idx<len(spec["jobs"]):
            desc=spec["jobs"][idx]
            job=by_key.get((desc["model"],desc["source_id"]))
        seq=op_sequence[job["model"]] if job else []
        if len(seq)!=count:
            raise ValueError("Layer count {} differs from generated graph {} at slot {}".format(count,seq,idx))
        prior_return=job["start"] if job else 0
        for layer in range(7):
            op,t0,t1,cpu,available,forecast,switched=struct.unpack_from("<7I",data,PREFIX+60+(idx*7+layer)*28)
            if layer>=count:
                if any((op,t0,t1,cpu,available,forecast,switched)): raise ValueError("Extra layer")
                continue
            if not (op==seq[layer] and prior_return<=t0<=t1<=job["end"] and cpu<=t1-job["chosen"]+25):
                raise ValueError("Layer identity or timing failed: {} {} {}".format(job["model"],layer,(t0,t1,cpu)))
            prior_return=t1
            # The current model keeps the CPU until an explicitly admitted other request is dispatched,
            # except for higher-priority reporting and interrupt time. No unarrived window is eligible.
            waiting=[x for x in result["jobs"] if x["model"]=="har" and x["irq"]<=t1<=x["chosen"]]
            expected=bool(mode>=16 and job["model"]=="asc" and layer<6 and waiting)
            if bool(available)!=expected:
                raise ValueError("Checkpoint ready set differs from independently timestamped releases")
            if available:
                predicted=priors[2+layer] if mode==17 else max(0,priors[1]-cpu)
                if (forecast!=predicted or bool(switched)!=(mode==18 or predicted>priors[0])):
                    raise ValueError("Observed choice differs from registered policy")
                if switched:
                    if len(waiting)!=1 or not t1<=waiting[0]["chosen"]<=t1+25 or waiting[0]["end"]>job["end"]:
                        raise ValueError("Scheduled HAR has no nested return")
                    prior_return=waiting[0]["end"]
            elif forecast or switched:
                raise ValueError("Decision without an eligible request")
            nodes.append(dict(model=job["model"],source_id=job["source_id"],layer=layer,op=op,begin=t0,end=t1,
                              cpu_elapsed=cpu,available=available,forecast=forecast,switched=switched))
    # Every overlapping pair must be a HAR really dispatched from a verified ASC checkpoint.
    nested=[(a,h) for a in result["jobs"] for h in result["jobs"]
            if a["model"]=="asc" and h["model"]=="har" and a["start"]<h["chosen"]<a["end"]]
    if len(nested)!=sum(n["switched"] for n in nodes):
        raise ValueError("Unexplained overlapping inference")
    result.update(nodes=nodes,prior_words=priors)
    return result


def calibrate(base,out,root=None,build=None):
    root=root or base/"runs/f4-layer-calibration-v1"
    build=build or base/"build/f4-layer-v1"
    manifest=json.loads((root/"completed-layer-calibration.json").read_text())
    inputs=json.loads((build/"recorded-inputs.json").read_text())
    assert hashlib.sha256((build/"workload.elf").read_bytes()).hexdigest()==manifest["firmware_sha256"]
    sequence=TFLM_SEQUENCE if " tflm_observed_invoke" in (build/"symbols.txt").read_text() else OP_SEQUENCE
    assert len(set(manifest["runs"]))==6
    full={"har":[],"asc":[]}; remaining=[[] for _ in range(7)]; used={}
    for name in manifest["runs"]:
        folder=root/name; record=json.loads((folder/"verified.json").read_text())
        raw=(folder/record["capture"]).read_bytes()
        bound=hashlib.sha256(raw).hexdigest()
        assert bound==record["capture_sha256"] and record["segment"]==0 and record["mode"] in (10,11)
        check=decode_layers(raw,record["run_id"],record["mode"],0,0,inputs,[0]*9,sequence)
        assert all(record[k]==v for k,v in check.items())
        used[name]=bound
        for job in check["jobs"]:
            full[job["model"]].append(job["end"]-job["chosen"])
            if job["model"]=="asc":
                for n in check["nodes"]:
                    if n["source_id"]==job["source_id"]:
                        remaining[n["layer"]].append(job["end"]-n["end"])
    assert len(full["har"])==9 and len(full["asc"])==6 and all(len(a)==6 for a in remaining)
    prior_values=[int(median(a)) for a in [full["har"],full["asc"]]+remaining]
    result={"firmware_sha256":manifest["firmware_sha256"],"calibration_captures":used,"words":prior_values,
            "unit":"microseconds","fit":"integer median of isolated source-interval-0 observations; whole dispatched service and ASC remaining time after each returned operator"}
    if out.exists():
        if json.loads(out.read_text())!=result:
            raise ValueError("Existing prior conflicts with calibration")
    else:
        with out.open("x") as stream:
            stream.write(json.dumps(result,indent=2)+"\n")
    print("Frozen pre-test service estimates:",prior_values)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("base",type=Path); p.add_argument("out",type=Path)
    p.add_argument("--runs",type=Path); p.add_argument("--build",type=Path)
    args=p.parse_args()
    calibrate(args.base,args.out,args.runs,args.build)
