"""Draw per-core task ownership and application job events from replay-verified ESP32 data."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

COLORS=["#d6dfe4","#376e9b","#bf7037","#268574","#645b92","#52616a"]
LABELS=["Other task","Audio model","Motion model","UDP client","UDP echo","Release thread"]
CASES=["Acoustic inference with periodic UDP","Two models with periodic UDP","Two models with UDP bursts"]


def plot_capture(ax, data, title, limit):
    ax.set_xlim(0,limit)
    ylabels=[]
    for lane,(core,edges) in enumerate(data["edges"].items()):
        ylabels.append(f"Core {core}")
        for (start,role),(stop,_) in zip(edges,edges[1:]+[[data["end"],0]]):
            if start<=stop:
                ax.broken_barh([(start/1000,(stop-start)/1000)],(lane-.27,.54),
                               facecolors=COLORS[role],edgecolors="none")
    for i,job in enumerate(data["jobs"]):
        lane=len(ylabels)
        ylabels.append("Audio job" if i==0 else "Motion job")
        ready=job["ready_us"]/1000
        dispatch=job["start_thread_us"]/1000
        end=job["end_us"]/1000
        ax.broken_barh([(ready,dispatch-ready)],(lane-.21,.42),facecolors="#ead896",edgecolors="none")
        ax.hlines(lane,dispatch,end,linewidth=2.2,color=COLORS[i+1])
        ax.plot([ready,end],[lane,lane],ls="none",marker="|",color="#24323c",ms=7)
    lane=len(ylabels)
    ylabels.append("UDP echo")
    for row in data["udp"]:
        a,b=row["ready_us"]/1000,row["end_us"]/1000
        ax.hlines(lane,a,b,color=COLORS[3],linewidth=2.2)
        ax.plot(b,lane,".",color=COLORS[3],ms=4)
    ax.set_yticks(range(len(ylabels)))
    ax.set_yticklabels(ylabels,fontsize=9)
    ax.set_ylim(len(ylabels)-.55,-.55)
    ax.set_title(title,loc="left",fontsize=12,weight="bold")
    for side in ("left","top","right"):
        ax.spines[side].set_visible(False)
    ax.set_axisbelow(True)
    ax.grid(axis="x",alpha=.2)
    ax.tick_params(axis="y",length=0)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    root=parser.parse_args().root
    data=json.loads((root/"timeline-input.json").read_text())
    plan=json.loads((root/"registration.json").read_text())
    runtime="TFLM + ESP-NN" if plan.get("esp_nn") else "TFLM reference kernels"
    with PdfPages(str(root/"esp32-core-timelines.pdf")) as pdf:
        for i,workload in enumerate(CASES):
            fig,axes=plt.subplots(2,1,figsize=(10.65,7.3),sharex=True)
            captures=[data[n][str(i)] for n in ("one","two")]
            limit=(max(c["end"] for c in captures)+7999)//10000*10
            for ax,item,title in zip(axes,captures,("ESP-IDF FreeRTOS · one active CPU",
                                                    "ESP-IDF FreeRTOS · two active CPUs")):
                plot_capture(ax,item,title,limit)
            axes[-1].set_xlabel("Time from start of trial on board (ms)")
            fig.suptitle(workload,x=.137,y=.965,ha="left",fontsize=16,weight="bold")
            fig.text(.137,.912,f"ESP32, 240 MHz · {runtime} · native task switches · first of five hardware resets",
                     fontsize=9,color="#344454")
            items=[Patch(color=color,label=label) for color,label in zip(COLORS,LABELS)]
            items.append(Patch(color="#ead896",label="Posted, awaiting dispatch"))
            items.append(Line2D([],[],color="#376e9b",marker="|",label="Job response interval"))
            fig.legend(handles=items,ncol=4,loc="lower center",frameon=False,fontsize=9,bbox_to_anchor=(.55,.077))
            fig.text(.137,.048,"CPU rows show thread ownership. Other task includes lwIP and idle. Interrupt time stays with the current owner.\n"
                     "UDP is a real lwIP socket echo through the local interface. Each dot is one verified reply.",fontsize=9,color="#344454")
            fig.subplots_adjust(left=.137,right=.98,top=.85,bottom=.25,hspace=.48)
            pdf.savefig(fig)
            plt.close(fig)


if __name__=="__main__":
    main()
