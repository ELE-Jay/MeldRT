"""Matched stock-priority reference; one physical capture per shape, order and reset."""
import argparse
from pathlib import Path
from statistics import median
import subprocess

from report_shape_trial import (GAP, LIMITS, MOTION_LIMIT, board_session, collect, freeze, read,
                                reference_data, require, saved, sha)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("base", type=Path)
    p.add_argument("action",choices=("freeze","run","replay"))
    args=p.parse_args()
    base=args.base.resolve()
    root=base/"runs/f4-report-shape-v1/native-reference"
    root.mkdir(exist_ok=True)
    build=base/"build/f4-report-shape-stock-v1"
    for n in ("SHA256SUMS","source-sha256.txt"):
        subprocess.run(["sha256sum","--status","-c",n],cwd=build,check=True)
    primary=read(root.parent/"protocol.json")
    require(primary["image_data"]==[sha(build/f) for f in ("recorded-inputs.bin","recorded-inputs.json","window_inputs.h")],
            "Native inputs differ")
    require(not (build/"tasks.c").exists() and "prvWindowSelectReady" not in (build/"symbols.txt").read_text(),
            "Priority reference must use stock FreeRTOS")
    order=[]
    for reset in (1,2,3):
        for shape in ((0,1) if reset%2 else (1,0)):
            schedulers=["audio-priority","motion-priority"]
            if (shape+reset)%2: schedulers.reverse()
            for policy in schedulers:
                order.append(dict(reset=reset,shape=shape,gap=GAP,limit=LIMITS[0],policy=policy,run_id=930001+len(order)))
    plan=dict(prior_us=primary["prior_us"],firmware=sha(build/"workload.elf"),order=order,
              primary=sha(root.parent/"protocol.json"),reason="Both fixed priority orders, the same offered report shapes, 12 ms gap, 50 Hz UART. Re-assess the same traces under both report deadlines. App issues the same vendor calls; native kernel has no checkpoint scheduling override.")
    freeze(root/"protocol.json",plan)
    if args.action=="freeze":return
    inputs=read(build/"recorded-inputs.json")
    _,gold=reference_data(base,inputs)
    if args.action=="run":
        with board_session(root,primary["original_flash"],primary["chip"]):
            collect(base,root,build,plan,inputs,gold,offline=False)
    restored=sorted(root.glob("connection-*/restored.json"))
    require(restored and all(read(r)["flash_sha256"]==sha(r.parent/"after.bin")==primary["original_flash"] for r in restored),
            "Missing native Flash verification")
    results=collect(base,root,build,plan,inputs,gold,offline=True)
    rows=[]
    for c,r in results:
        report=r["reports"][0]
        motion=next(j for j in r["jobs"] if j["model"]=="har")
        require(not r["decisions"] and r["kernel_deferrals"]==0,"Unexpected policy intervention")
        rows.append(dict(**c,report_us=report["done"]-report["due"],motion_us=motion["end"]-motion["due"],
                         frames=r["counts"]["board_uart_frames"],tx_late=r["tx_late"]))
    saved(root/"summary.json",dict(rows=rows,protocol_sha256=sha(root/"protocol.json")))
    for shape in (0,1):
        for policy in ("audio-priority","motion-priority"):
            group=[r for r in rows if r["shape"]==shape and r["policy"]==policy]
            require(len(group)==3,"Missing native condition")
            print(shape,policy,"report/motion median us",*[median(r[k] for r in group) for k in ("report_us","motion_us")],
                  "missed report/motion pairs for 35,38 ms",[(sum(r["report_us"]>limit for r in group),
                  sum(r["motion_us"]>MOTION_LIMIT for r in group)) for limit in LIMITS])
    print("UART",sum(r["tx_late"] for r in rows),"/",sum(r["frames"] for r in rows))

if __name__=="__main__":
    main()
