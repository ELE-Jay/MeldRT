"""Audit the timing of runtime branch information and draw the registered first-reset traces."""
import argparse
from pathlib import Path
import struct

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from confidence_trial import GATE, GAP, KINDS, LIMITS, MOTION, REPORT, TRIAL_SIZE, oracle, words_for
from plot_wait_timeline import cpu_spans
from scheduler_trial import read, reference_data, require, saved, sha

LABELS={"hidden":"No branch signal", "bit":"One bit", "operators":"Bit + operator",
        "motion-first":"Motion first", "report-first":"Report first", "app-bit":"Bit via priority API"}
COLORS={"other":"#e1e6e9","gate":"#6696b1","asc":"#386287","har":"#d58a33","tail":"#886ba4",
        "uart":"#1f8570","irq":"#36333e"}


def receipts(root, row):
    path=root/row["path"]
    rec=read(path/"verified.json")
    capture=path/rec["capture"]
    require(sha(capture)==row["capture"]==rec["capture_sha256"],"Source binding differs")
    return rec,capture.read_bytes()


def negative_controls(base, root, rows, plan):
    inputs=read(base/"build/f4-recorded-v1/recorded-inputs.json")
    _,gold=reference_data(base,inputs)
    # The first held-out low-confidence report publishes and runs confirmation;
    # the next report in this same reset is high-confidence and terminates directly.
    row=next(r for r in rows if r["reset"]==1 and r["input"]==2 and r["policy"]=="bit" and r["limit"]==LIMITS[0])
    rec,raw=receipts(root,row)
    def check(data):
        return oracle(data,row["id"],24,1,0,words=words_for(row,plan["prior_us"]),gold=gold,inputs=inputs)
    check(raw)
    gate=TRIAL_SIZE+4+5*REPORT.size+8
    second=gate+3*GATE.size
    bad={"alter-first-prediction":(gate+40,0), "wrong-continuation":(gate+4,0),
         "publish-before-inference":(gate+12,1), "incorrect-final-class":(gate+16,999),
         "missing-confirmation":(TRIAL_SIZE+4+4,0),
         "stale-branch-on-second-report":(second+4,1)}
    rejected={}
    for name,(offset,value) in bad.items():
        changed=bytearray(raw)
        require(struct.unpack_from("<I",changed,offset)[0]!=value,"Invalid negative control")
        struct.pack_into("<I",changed,offset,value)
        try: check(changed)
        except ValueError as error: rejected[name]=str(error)
        else: raise ValueError("Corrupted trace accepted: "+name)
    saved(root/"gate-controls.json",dict(valid_capture=row["capture"],rejected=rejected))


def panel(ax, root, samples, idx):
    order=("hidden","bit","operators","motion-first","report-first","app-bit")
    for y,policy in enumerate(reversed(order)):
        row=next(r for r in samples if r["input"]==idx and r["policy"]==policy)
        rec,raw=receipts(root,row)
        gate=rec["reports"][0]
        audio,motion=rec["jobs"][:2]
        origin=audio["due"]
        segments=((gate["gate_start"],gate["gate_end"],"gate"),(gate["tail_start"],gate["tail_end"],"tail"))
        for a,b,owner in cpu_spans(raw,origin,origin+44000):
            cuts={a,b}
            if owner==1:
                for start,end,_ in segments:
                    cuts.update(t for t in (start,end) if a<t<b)
            bounds=sorted(cuts)
            for left,right in zip(bounds,bounds[1:]):
                key={None:"other",0:"other",1:"asc",2:"uart",3:"other",4:"har","irq":"irq"}[owner]
                if owner==1:
                    key=next((tag for start,end,tag in segments if start<=left<end),key)
                ax.broken_barh([((left-origin)/1000,(right-left)/1000)],(y-.22,.44),
                               facecolors=COLORS[key],linewidth=0)
        for t,symbol in ((gate["decided"],"v"),(motion["end"],"o"),(gate["done"],"D")):
            ax.plot((t-origin)/1000,y+.28,marker=symbol,mfc="white",mec="#21303b",ms=4.2,lw=0)
    ax.axhline(2.5,color="#bac3c7",lw=.65)
    ax.axvline(GAP/1000,color="#47555f",ls=":",lw=.85)
    ax.axvline((GAP+MOTION)/1000,color="#bd7622",ls="--",lw=.9)
    ax.axvline(samples[0]["display_limit"]/1000,color="#325f84",ls="--",lw=.9)
    ax.set_xlim(-.25,44)
    ax.set_yticks(range(len(order)))
    ax.set_yticklabels([LABELS[p] for p in reversed(order)])
    ax.set_ylim(-.53,5.75)
    ax.set_title("Confirmation required" if idx==2 else "First activity prediction accepted",
                 loc="left",fontsize=11,weight="bold")
    for edge in ("top","right","left"):
        ax.spines[edge].set_visible(False)
    ax.tick_params(axis="y",length=0)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    base=parser.parse_args().base.resolve()
    root=base/"runs/f4-gate-v1"
    summary,plan=read(root/"summary.json"),read(root/"protocol.json")
    require(summary["protocol_sha256"]==sha(root/"protocol.json"),"Registration changed")
    rows=summary["rows"]
    negative_controls(base,root,rows,plan)
    with PdfPages(str(root/"confidence-scheduling.pdf")) as doc:
        for budget in LIMITS:
            sample=[dict(r,display_limit=budget) for r in rows if r["reset"]==1 and
                    (r["limit"]==budget or r["policy"] in ("report-first","motion-first"))]
            require(len(sample)==12,"Incomplete trace selection")
            fig,axes=plt.subplots(2,1,figsize=(9.5,7.8),sharex=True)
            for idx,ax in zip((2,3),axes): panel(ax,root,sample,idx)
            fig.suptitle(f"Runtime branch information  |  {budget//1000} ms report deadline",x=.17,
                         ha="left",weight="bold",fontsize=16)
            fig.text(.17,.925,"STM32F407, FreeRTOS and X-CUBE-AI. First reset of each condition. Top three rows use kernel checkpoints;",fontsize=9)
            fig.text(.17,.902,"bottom three use stock preemption. Dotted line: motion release. Dashed lines: motion and report deadlines.",fontsize=9)
            axes[-1].set_xlabel("Board time from report release (ms)")
            names=(("gate","First activity inference"),("asc","Report worker"),("tail","Confirmation"),
                   ("har","Periodic motion"),("uart","UART TX"),("other","Idle / other"),("irq","Observed IRQ"))
            handles=[Patch(color=COLORS[k],label=label) for k,label in names]
            handles += [Line2D([],[],marker=m,label=s,mfc="white",mec="#21303b",ms=4.5,lw=0)
                        for m,s in (("v","Decision available"),("o","Motion complete"),("D","Report complete"))]
            fig.legend(handles=handles,ncol=5,loc="lower center",frameon=False,fontsize=8,bbox_to_anchor=(.51,.027))
            fig.subplots_adjust(left=.17,right=.98,top=.844,bottom=.16,hspace=.38)
            doc.savefig(fig);plt.close(fig)

if __name__=="__main__":
    main()
