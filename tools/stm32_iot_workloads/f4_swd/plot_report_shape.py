"""Draw reset-one CPU traces for both frozen report budgets from a replayed cohort."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import Patch
from matplotlib.lines import Line2D

from acquire import sha
from plot_wait_timeline import cpu_spans
from report_shape_trial import GAP, LIMITS, POLICIES, read, require

COLORS = {"asc": "#416c96", "tail": "#8762a3", "har": "#db903c", "uart": "#238673",
          "irq":"#463b45", "idle": "#e5e9e9"}
LABELS = {"pooled":"Pooled cost", "type":"Report type", "operator":"Type + operator",
          "motion-priority":"Motion first", "audio-priority":"Report first"}

def panel(ax, root, rows, shape, policies):
    for y, policy in enumerate(reversed(policies)):
        cell=next(c for c in rows if c["shape"] == shape and c["policy"] == policy)
        name='r{reset}-gap{gap}-shape{shape}-limit{limit}-{policy}'.format(**cell)
        rec=read(root/name/"verified.json")
        capture=root/name/rec["capture"]
        require(sha(capture) == rec["capture_sha256"], "Figure input hash differs")
        report=rec["reports"][0]
        origin=report["due"]
        motion=next(j for j in rec["jobs"] if j["model"] == "har")
        tail=report["tail"]
        for a,b,owner in cpu_spans(capture.read_bytes(),origin,origin+42500):
            segments=[(a,b,{0:"idle",1:"asc",2:"uart",3:"idle",4:"har","irq":"irq",None:"idle"}[owner])]
            if owner == 1 and tail and a<tail["end"] and b>tail["start"]:
                segments=[(a,min(b,tail["start"]),"asc"),(max(a,tail["start"]),min(b,tail["end"]),"tail"),
                          (max(a,tail["end"]),b,"asc")]
            for left,right,activity in segments:
                if right>left:
                    ax.broken_barh([((left-origin)/1000,(right-left)/1000)],(y-.19,.38),
                                   facecolors=COLORS[activity],linewidth=0)
        for moment,marker in [(report["done"],"D"),(motion["end"],"o")]:
            ax.plot((moment-origin)/1000,y+.29,marker=marker,mfc="white",mec="#24323b",lw=0,ms=5)
    ax.axvline(GAP/1000,color="#444",ls=":",lw=1)
    ax.axvline((GAP+rows[0]["motion_budget"])/1000,color="#b76817",ls="--",lw=1)
    ax.axvline(rows[0]["limit"]/1000,color="#416c96",ls="--",lw=1)
    ax.set_xlim(-.25,42.5)
    ax.set_ylim(-.6,len(policies)-.3)
    ax.set_yticks(range(len(policies)))
    ax.set_yticklabels([LABELS[p] for p in reversed(policies)])
    ax.set_title("Audio + cached motion inference" if shape else "Audio only",loc="left",weight="bold",fontsize=11)
    for side in ("top","left","right"):
        ax.spines[side].set_visible(False)
    ax.tick_params(axis="y",length=0)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    args=parser.parse_args()
    root=args.root
    summary=read(root/"summary.json")
    require(summary["protocol_sha256"]==sha(root/"protocol.json"),"Protocol hash differs")
    from report_shape_trial import MOTION_LIMIT
    native_root=root/"native-reference"
    native=read(native_root/"summary.json")
    require(native["protocol_sha256"]==sha(native_root/"protocol.json"),"Native protocol hash differs")
    views=[(root,summary,POLICIES,limit,"Single-core CPU trace") for limit in LIMITS]
    views.append((native_root,native,("audio-priority","motion-priority"),LIMITS[0],"Stock FreeRTOS priorities"))
    with PdfPages(str(root/"report-scheduling.pdf")) as pdf:
        for location,data,policies,limit,title in views:
            cells=[dict(c,motion_budget=MOTION_LIMIT) for c in data["rows"] if c["reset"]==1 and c["limit"]==limit and c["gap"]==GAP]
            require(len(cells)==2*len(policies),"Incomplete figure cell")
            fig,axes=plt.subplots(2,1,figsize=(9,6.5),sharex=True)
            for shape,ax in enumerate(axes):
                panel(ax,location,cells,shape,policies)
            axes[-1].set_xlabel("Board time from report release (ms)")
            fig.suptitle(f"{title}   |   {limit//1000} ms report budget",x=.16,ha="left",weight="bold",fontsize=15)
            fig.text(.16,.908,"Reset 1 from each three-reset cell. Motion release at 12 ms (dotted); deadlines at 17 ms and "
                     +str(limit//1000)+" ms (dashed).",fontsize=9)
            handles=[Patch(color=COLORS[k],label=s) for k,s in (("asc","Audio worker"),("tail","Cached HAR call"),("har","Periodic HAR thread"),
                      ("uart","UART TX"),("irq","Observed IRQ"),("idle","Idle / other"))]
            handles += [Line2D([],[],mfc="white",mec="#24323b",lw=0,marker=m,label=s) for m,s in (("D","Report complete"),("o","Periodic HAR complete"))]
            fig.legend(handles=handles,ncol=4,loc="lower center",frameon=False,fontsize=9,bbox_to_anchor=(.5,.025))
            fig.subplots_adjust(left=.16,right=.97,top=.82,bottom=.19,hspace=.52)
            pdf.savefig(fig)
            plt.close(fig)

if __name__=="__main__":
    main()
