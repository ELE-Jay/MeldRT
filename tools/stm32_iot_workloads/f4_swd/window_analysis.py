"""Decode real TIM2, scheduler, UART and network return records for the recorded-window replay."""
import math
import struct

from analyze import describe, digest

HEADER = struct.Struct("<21I")
WINDOW = struct.Struct("<19I")
FRAME = struct.Struct("<3I")
TRACE_COUNT = 384


def decode_window(data, run_id, mode, segment, reference, manifest, allow_checkpoint=False, worker_first=None):
    spec = manifest["segments"][segment]
    if len(data) != HEADER.size + 5*WINDOW.size + (100+TRACE_COUNT)*FRAME.size:
        raise ValueError("Incomplete recorded-window result")
    h = HEADER.unpack_from(data)
    if (h[:5] != (0x53463431,2,run_id,mode,segment) or h[5]&0xfff != 0x413 or
            h[6:10] != (168000000,83,1000,1) or h[16:19] != (0,0,0) or
            not 2000000 <= h[19] <= 2250000 or h[20] != spec["focus_us"]):
        raise ValueError("Firmware identity, timing, overflow or exit mismatch: status={} faults={}".format(h[9],h[17:19]))
    jobs = []
    off = HEADER.size
    for i in range(5):
        row = WINDOW.unpack_from(data,off+i*WINDOW.size)
        if i>=len(spec["jobs"]):
            if any(row): raise ValueError("Extra model result")
            continue
        task = spec["jobs"][i]
        model = task["model"]
        if (mode==10 and model=="asc") or (mode==11 and model=="har"):
            if any(row): raise ValueError("Inactive model produced data")
            continue
        irq, mask, choice = row[:3]
        active, other = (row[3:12],row[12:]) if model=="har" else (row[12:],row[3:12])
        start,end,n,witness = active[:4]
        if (any(other) or n != 1 or witness!=task["fnv"] or mask not in (1,2,3)
                or not task["due_us"] <= irq <= choice <= start < end <= h[19]):
            raise ValueError("Unbound input, return, or event order for " + model)
        values = list(active[4:])
        if model=="har":
            probs=struct.unpack("<5f",struct.pack("<5I",*values))
            if not all(math.isfinite(p) and 0<=p<=1 for p in probs) or abs(sum(probs)-1)>.002:
                raise ValueError("Invalid HAR result")
        elif any(v>255 for v in values) or values==[255,255,255]:
            raise ValueError("Invalid ASC result")
        jobs.append(dict(model=model, source_id=task["source_id"], due=task["due_us"], irq=irq,
                         chosen=choice, mask=mask, start=start, end=end, outputs=values))
    if h[11:13] != (len(jobs),len(jobs)):
        raise ValueError("Model release or completion missing")
    # Independently reconstruct which requests were eligible at every decision.
    remaining = sorted(jobs,key=lambda j:j["chosen"])
    previous = 0
    while remaining:
        j = remaining[0]
        eligible = {k["model"] for k in remaining if k["irq"]<=j["chosen"]}
        mask = int("har" in eligible) + 2*int("asc" in eligible)
        if mask != j["mask"] or (j["chosen"]<previous and not allow_checkpoint):
            raise ValueError("Ready-set or shared-worker serialization mismatch")
        if len(eligible)==2:
            choice = worker_first or (min(eligible, key=manifest["history_us"].get) if mode==13 or mode>=15 else "asc")
            if choice!=j["model"]:
                raise ValueError("Dispatch differs from registered rule")
        previous=j["end"]
        remaining.pop(0)
    off+=5*WINDOW.size
    frames=[]
    for i in range(100):
        start,end,check=FRAME.unpack_from(data,off+i*FRAME.size)
        if mode<14:
            if start or end or check: raise ValueError("Unexpected serial activity")
            continue
        due=(i+1)*20000
        if not due<=start or not 1300<=end-start or check!=digest(i,due):
            raise ValueError("Missing or invalid board TX completion")
        frames.append((i,due,start,end))
    if h[10] != (365 if frames else 0) or h[13:15] != (len(frames),len(frames)):
        raise ValueError("Unexpected baud, release or TX count")
    off+=100*FRAME.size
    if not 0<h[15]<=TRACE_COUNT:
        raise ValueError("Invalid switch trace count")
    edges=list(struct.iter_unpack("<3I",data[off:off+h[15]*12]))
    if (any(a[0]>b[0] for a,b in zip(edges,edges[1:])) or
            any(not h[20]-3000<=t<h[20]+46000 or tag not in range(1,6) or who>(4 if worker_first else 3)
                for t,tag,who in edges)):
        raise ValueError("Invalid chronological scheduler trace")
    if not any(tag==1 and (who==1 or (worker_first and who==4)) for _,tag,who in edges):
        # A single-model negative control can have no model release in the focal interval.
        if any(h[20]-3000<=j["due"]<h[20]+46000 for j in jobs):
            raise ValueError("No observed model task dispatch in the focal interval")
    return {"counts":{"model_windows":len(jobs),"board_uart_frames":len(frames)},"jobs":jobs,
            "tx_latency":describe([end-due for _,due,_,end in frames]),
            "tx_late":sum(end-due>20000 for _,due,_,end in frames),"trace_count":len(edges)}


def trace_edges(raw):
    off=HEADER.size+5*WINDOW.size+100*FRAME.size
    count=HEADER.unpack_from(raw)[15]
    return list(struct.iter_unpack("<3I",raw[off:off+count*FRAME.size]))
