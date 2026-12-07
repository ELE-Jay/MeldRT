"""Run a causal confidence-gated report on F407, or replay its captured bytes offline."""
import argparse
from collections import defaultdict
from functools import partial
from pathlib import Path
import random
from statistics import median
import struct
import subprocess

from acquire import run_one, saved, sha, symbols
from report_shape_trial import REPORT, TRIAL_SIZE
from scheduler_trial import TRIAL_BYTES, board_session, decode_trial, freeze, read, reference_data, require, shifted
from layer_analysis import OP_SEQUENCE

INPUTS = (17,18,27,28)
KINDS = {"hidden":("kernel",24,0), "bit":("kernel",24,1), "operators":("kernel",25,1),
         "report-first":("stock",20,0), "motion-first":("stock",19,0), "app-bit":("stock",19,1)}
GATE = struct.Struct("<22I")
RELEASE_HINTS = struct.Struct("<2I20I")
LIMITS = (38000,41000)
MOTION = 5000
GAP = 16000
THRESHOLD = struct.unpack("<I",struct.pack("<f",.8))[0]


def words_for(cell, priors, *, meldrt=False, uart_reserve=0):
    image,mode,publish=KINDS[cell["policy"]]
    har,audio,*remaining=priors
    estimates = [audio, uart_reserve, *([0]*5)] if meldrt else remaining if mode==25 else [0]*7
    words=[cell["gap"], MOTION, cell["limit"], har, *estimates]
    if image=="kernel":
        words.append(audio+har if mode==24 else 0)
    return tuple(words+[cell["input"],publish])


def make_plan(base, inputs):
    old=read(base/"runs/f4-information-v1/protocol.json")
    hashes={}
    for name in ("stock","kernel"):
        build=base/"build/f4-gate-v1"/name
        for f in ("source-sha256.txt","SHA256SUMS"):
            subprocess.run(["sha256sum","--status","-c",f],cwd=build,check=True)
        require(not (build/"tasks.c").exists() if name=="stock" else (build/"tasks.c").is_file(),"Kernel identity")
        for f in ("recorded-inputs.bin","recorded-inputs.json","window_inputs.h"):
            require(sha(build/f)==sha(base/"build/f4-recorded-v1"/f), "Unmatched input bytes")
        hashes[name]=sha(build/"workload.elf")
        symbols(build)
    order=[]
    def add(k,idx,reset,limit,gap):
        order.append(dict(policy=k,input=idx,reset=reset,limit=limit,gap=gap,id=940001+len(order)))
    for idx in (0,1):
        for k in ("bit","motion-first"):
            add(k,idx,0,LIMITS[0],64000)
    conditions=[(idx,k,l) for idx in (2,3) for k in KINDS for l in
                ((LIMITS[0],) if k in ("report-first","motion-first") else LIMITS)]
    for reset in (1,2,3):
        sample=list(conditions)
        random.Random(32080+reset).shuffle(sample)
        for idx,k,l in sample: add(k,idx,reset,l,GAP)
    return dict(order=order,images=hashes,inputs=sha(base/"build/f4-recorded-v1/recorded-inputs.json"),
                prior_us=old["prior_us"],uid=old["uid"],original_flash=old["original_flash"],
                gate="First HAR top probability < 0.80f triggers confirmation on the paired buffered window. Final label from the most confident evaluated window, first on ties. Every report also returns the acoustic classification. No host-provided continuation value.",
                stimulus="Inputs 17/18 used for feasibility, 27/28 for scheduling. Each reset issues both reports in opposite gate order. The first contends; the second checks state reset and opposite branch. Archived solo outputs known, fresh scheduling trials.",
                policies="Hidden and bit use identical whole-model service subtraction and kernel cost rule. Unknown tail uses equal mixture; published bit selects zero or one HAR. Operator arm substitutes per-operator ASC remainder. Stock baselines are both priority orders; application-only rule raises report priority on a low-confidence decision at the tight budget using vTaskPrioritySet, otherwise keeps motion higher.",
                limits="5 ms motion, 38 and 41 ms report (previous workload's 35 and 38 ms plus approximately 3 ms gate). 16 ms phase; offset 64 ms for feasibility.",
                units="Three resets per held scheduling cell, two buffered first-window tensors. Stock fixed priorities are captured once and assessed at both limits.")


def oracle(raw,run_id,mode,segment,reference,*,words,gold,inputs,meldrt=False):
    hints = None
    if meldrt:
        hints = RELEASE_HINTS.unpack_from(raw, len(raw)-RELEASE_HINTS.size)
        require(mode in (19,20) and hints[:2] == tuple(words[4:6]), "Native hint cost binding differs")
        raw = raw[:-RELEASE_HINTS.size]
    info=mode in (24,25)
    base_size=TRIAL_SIZE if info else TRIAL_BYTES
    gate_offset=base_size+4+5*REPORT.size
    require(len(raw)==gate_offset+8+5*GATE.size and struct.unpack_from("<I",raw,base_size)==(0,),
            "Unexpected confidence observer")
    idx,visible=struct.unpack_from("<2I",raw,gate_offset)
    require((idx,visible)==words[-2:],"Input or information condition changed")
    refs={j["source_id"]:j for s in inputs["segments"] for j in s["jobs"] if j["model"]=="har"}
    gates={}
    adjustments={}
    for slot in range(5):
        gate=GATE.unpack_from(raw,gate_offset+8+slot*GATE.size)
        report=REPORT.unpack_from(raw,base_size+4+slot*REPORT.size)
        if slot not in (0,3):
            require(not any(gate) and not any(report),"Unexpected report in idle or periodic slot")
            continue
        index=idx^(slot!=0)
        source,extra,decided,published,label,ops=gate[:6]
        start,end,batches,witness=gate[6:10]
        scores=list(gate[10:15])
        require(source==INPUTS[index] and batches==1 and witness==refs[source]["fnv"] and
                scores==gold["har",source] and not any(gate[15:]) and ops==4,"First model identity or output")
        require(bool(extra)==(max(scores)<THRESHOLD) and extra in (0,1) and start<end<=decided,
                "Runtime branch inconsistent with the actual first inference")
        require((decided<=published if visible else published==0),"Publication timing or visibility")
        done,second,count=report[:3]
        tail_start,tail_end=report[15:17]
        if extra:
            other=INPUTS[index^1]
            out=list(report[19:24])
            require(second==other and report[17:19]==(1,refs[other]["fnv"]) and out==gold["har",other]
                    and not any(report[24:]) and count==4,"Missing or incorrect confirmation")
            last=tail_start
            for n,op in enumerate(OP_SEQUENCE["har"]):
                actual,a,b=report[3+3*n:6+3*n]
                require(actual==op and last<=a<=b<=tail_end,"Malformed confirmation graph")
                last=b
            if max(out)>max(scores): scores=out
        else: require(not any(report[1:]),"Inference ran on a terminal activity decision")
        require(label==scores.index(max(scores)),"Final report activity label")
        adjustments[slot]=words[3]*extra if visible else (words[3]+1)//2
        gates[slot]=dict(source=source,extra=extra,gate_start=start,gate_end=end,decided=decided,
                         published=published,tail_start=tail_start,tail_end=tail_end,done=done,label=label)
    record=decode_trial(raw[:base_size],run_id,mode,segment,reference,
                        manifest=shifted(inputs,1,words[0]),words=words[:-2],gold=gold,
                        tail_cost_by_slot=adjustments if info else None,heapless=meldrt)
    for slot,g in gates.items():
        audio=record["jobs"][slot]
        require(audio["model"]=="asc" and audio["chosen"]<=g["gate_start"] and
                max(g["decided"],g["published"])<=audio["start"] and audio["end"]<=g["done"],
                "Branch was not available between the two real model calls")
        if g["extra"]:
            require(audio["end"]<=g["tail_start"]<g["tail_end"]<=g["done"],"Confirmation endpoints")
        for j in record["jobs"]:
            if j["model"]=="har":
                for a,b in [(g["gate_start"],g["gate_end"]),(g["tail_start"],g["tail_end"])]:
                    require(b<=j["chosen"] or a>=j["end"],"Concurrent motion instance use")
        require(all(d["at"]>max(g["published"],g["decided"]) for d in record["decisions"]
                    if d["audio"]==audio["source_id"]),"Decision used future branch information")
    require(gates[0]["extra"]!=gates[3]["extra"],"Within-reset branch contrast absent")
    if meldrt:
        choices = []
        for slot in range(5):
            report_slot, at, remaining, priority = hints[2+4*slot:6+4*slot]
            job = record["jobs"][slot] if slot < len(record["jobs"]) else None
            if not visible or job is None or job["model"] != "har":
                require(not any((report_slot,at,remaining,priority)), "Unexpected release-time decision")
                continue
            require(job["irq"] <= at <= job["chosen"], "Motion was scheduled before the recorded decision")
            expected = 2
            if report_slot:
                require(report_slot-1 in gates, "Decision does not identify a report")
                report = gates[report_slot-1]
                require(not remaining or (0 < report["published"] <= at and remaining <= words[4] + 2*words[3]),
                        "Release-time decision used an invalid report estimate")
                md = job["due"] + words[1]
                ad = record["jobs"][report_slot-1]["due"] + words[2]
                now = at + words[5]
                both = now + words[3] + remaining
                motion_key = (int(now+words[3] > md) + int(both > ad), md)
                report_key = (int(now+remaining > ad) + int(both > md), ad)
                if remaining and not motion_key < report_key:
                    expected = 4
                    require(report["done"] <= job["chosen"], "Deferred motion ran before its report")
            else:
                require(remaining == 0, "Report estimate without an active report")
            require(priority == expected, "Release priority disagrees with the measured input")
            choices.append(dict(slot=slot,report_slot=report_slot,at=at,remaining=remaining,priority=priority))
        record["release_choices"] = choices
    record.update(reports=[gates[0],gates[3]],prior_words=list(words))
    return record


def collect(base,root,plan,inputs,gold,offline,*,build_override=None,meldrt=False,uart_reserve=0):
    results=[]
    for c in plan["order"]:
        kind,mode,_=KINDS[c["policy"]]
        build=build_override or base/"build/f4-gate-v1"/kind
        name='r{reset}-in{input}-d{limit}-{policy}'.format(**c)
        folder=root/name
        words=words_for(c,plan["prior_us"],meldrt=meldrt,uart_reserve=uart_reserve)
        decoder=partial(oracle,words=words,gold=gold,inputs=inputs,meldrt=meldrt)
        recpath=folder/"verified.json"
        if not offline and not recpath.exists():
            # Preserve an uninterrupted device record if its decode was interrupted.
            captures=sorted(folder.glob("attempt-*/mailbox.bin"))
            if captures:
                path=captures[-1]
                req=read(path.parent/"request.json")
                require(req==dict(run_id=c["id"],mode=mode,segment=1,firmware_sha256=plan["images"][kind],
                                  reference_cycles=0,extra_request_words=list(words)),"Stale board request")
                checked=decoder(path.read_bytes(),c["id"],mode,1,0)
                saved(recpath,dict(run_id=c["id"],mode=mode,segment=1,firmware_sha256=plan["images"][kind],
                                   capture=str(path.relative_to(folder)),capture_sha256=sha(path),**checked))
            else:
                run_one(build,root,name,c["id"],mode,1,0,plan["images"][kind],decoder,"segment",words)
        rec=read(recpath)
        path=folder/rec["capture"]
        require(sha(path)==rec["capture_sha256"] and rec["run_id"]==c["id"] and rec["mode"]==mode
                and rec["firmware_sha256"]==plan["images"][kind],"Source identity")
        req=read(path.parent/"request.json")
        require(req["extra_request_words"]==list(words),"Host supplied an unexpected input")
        for f in ("workload.bin","ccm-init.bin"):
            require(sha(path.parent/f)==sha(build/f),"On-board image mismatch")
        checked=decoder(path.read_bytes(),c["id"],mode,1,0)
        require(all(rec[k]==v for k,v in checked.items()),"Archived verdict disagrees with replay")
        report=checked["reports"][0]
        motion=checked["jobs"][1]
        results.append(dict(**c,source=report["source"],branch=report["extra"],
                            report_us=report["done"]-checked["jobs"][0]["due"],motion_us=motion["end"]-motion["due"],
                            motion_wait_us=motion["chosen"]-motion["irq"],uart_late=checked["tx_late"],
                            uart=checked["counts"]["board_uart_frames"],
                            choices=[(d["layer"],d["decision"]) for d in checked["decisions"]],
                            capture=rec["capture_sha256"],path=str(folder.relative_to(root))))
    return results


def summarize(root,rows):
    require(len(rows)==64 and len({r["id"] for r in rows})==64,"Incomplete cohort")
    groups=defaultdict(list)
    for r in rows:
        if r["reset"]:
            for budget in (LIMITS if r["policy"] in ("motion-first","report-first") else (r["limit"],)):
                groups[r["input"],budget,r["policy"]].append(r)
    lines=["| Input | Budget ms | Policy | Report ms | Motion ms | Late reports | Late motion |",
           "|---|---:|---|---:|---:|---:|---:|"]
    for (i,b,k),g in sorted(groups.items()):
        require(len(g)==3,"Unbalanced resets")
        lines.append(f"| {INPUTS[i]} | {b/1000:g} | {k} | {median(x['report_us'] for x in g)/1000:.3f} | {median(x['motion_us'] for x in g)/1000:.3f} | {sum(x['report_us']>b for x in g)} | {sum(x['motion_us']>MOTION for x in g)} |")
    comparison=[]
    for a,b in (("hidden","bit"),("bit","operators")):
        changed=better=worse=0
        for i in (2,3):
            for limit in LIMITS:
                for x,y in zip(sorted(groups[i,limit,a],key=lambda r:r["reset"]),sorted(groups[i,limit,b],key=lambda r:r["reset"])):
                    require(x["reset"]==y["reset"] and x["branch"]==y["branch"],"Mismatched pair")
                    changed+=x["choices"]!=y["choices"]
                    old=int(x["report_us"]>limit)+int(x["motion_us"]>MOTION)
                    new=int(y["report_us"]>limit)+int(y["motion_us"]>MOTION)
                    better+=new<old; worse+=new>old
        comparison.append(dict(before=a,after=b,pairs=12,changed=changed,fewer=better,more=worse))
    result=dict(rows=rows,comparison=comparison,uart_late=sum(x["uart_late"] for x in rows),
                frames=sum(x["uart"] for x in rows),protocol_sha256=sha(root/"protocol.json"))
    saved(root/"summary.json",result)
    (root/"RESULTS.md").write_text("\n".join(lines)+"\n\n"+str(comparison)+"\n")
    print("\n".join(lines),comparison,flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("base",type=Path);p.add_argument("action",choices=("freeze","run","replay"))
    a=p.parse_args();base=a.base.resolve()
    root=base/"runs/f4-gate-v1";root.mkdir(exist_ok=True)
    inputs=read(base/"build/f4-recorded-v1/recorded-inputs.json")
    _,gold=reference_data(base,inputs)
    plan=make_plan(base,inputs)
    freeze(root/"protocol.json",plan)
    if a.action=="freeze":return
    if a.action=="run":
        with board_session(root,plan["original_flash"],plan["uid"]):
            collect(base,root,plan,inputs,gold,False)
    restored=sorted(root.glob("connection-*/restored.json"))
    require(restored and all(read(r)["flash_sha256"]==sha(r.parent/"after.bin")==plan["original_flash"]
                             for r in restored),"Original Flash not confirmed")
    summarize(root,collect(base,root,plan,inputs,gold,True))


if __name__=="__main__":
    main()
