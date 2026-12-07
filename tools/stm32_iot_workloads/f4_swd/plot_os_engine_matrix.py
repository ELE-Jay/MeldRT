"""Overlay model waiting and native CPU occupancy on the paired STM32 hardware traces."""
import argparse
from pathlib import Path

from plot_wait_timeline import COLORS, draw_run, plt, PdfPages, Patch, Line2D
from report_cross import read, sha


def plot(base):
    target = base / "f4-cross-results-rtthread"
    summary = read(target / "summary.json")
    assert all(cell["results_admitted"] for cell in summary["cells"].values())
    configs = (("freertos","FreeRTOS"), ("threadx","ThreadX"), ("rtthread","RT-Thread"))
    engines = (("st","X-CUBE-AI"), ("tflm","TensorFlow Lite Micro"))
    with PdfPages(str(target / "stm32-os-engine-timelines.pdf")) as pdf:
        for phase, title in (("tx-history","Two inference windows with 50 Hz UART traffic"),
                             ("history","The same two inference windows in isolation")):
            tx = phase.startswith("tx")
            fig, panels = plt.subplots(3, 2, sharex=True, figsize=(11.4,9))
            for i, (os, label) in enumerate(configs):
                for j, (engine, runtime) in enumerate(engines):
                    name = f"{os}-{engine}"
                    runs = base/"runs"/("f4-recorded-v1" if name=="freertos-st" else "f4-cross-v1/"+name)
                    run = runs/f"r1-{phase}-1"
                    rec = read(run/"verified.json")
                    capture = run/rec["capture"]
                    assert sha(capture)==rec["capture_sha256"]
                    assert rec["firmware_sha256"]==summary["cells"][name]["elf_sha256"]
                    draw_run(panels[i,j], rec, capture.read_bytes(), right_ms=46,
                             title=f"{label} · {runtime}", show_tx=tx,
                             threadx_idle_marker=os=="threadx" and not tx)
                    panels[i,j].tick_params(axis="both",labelsize=8)
            for ax in panels[-1]:
                ax.set_xlabel("Time from audio release (ms)", fontsize=10)
            fig.suptitle(title, x=.11, y=.971, ha="left", fontsize=17, weight="bold")
            fig.text(.11,.92,"STM32F407 · TIM2 board timestamps · Reset 1 of 3 per cell · Identical tensor inputs and release schedule",
                     fontsize=9,color="#344454")
            colors = [("worker","Inference worker"), ("asc","Audio"), ("har","Motion"), ("irq","Observed IRQ"),
                      ("other","Other task"), ("pending","Waiting to start"), ("paused","Off CPU after start")]
            if tx:
                colors.insert(3, ("tx","UART TX"))
            handles = [Patch(color=COLORS[k],label=s) for k,s in colors]
            handles.append(Line2D([],[],marker="v",color="#18232b",markersize=4,lw=0,label="Released / due"))
            fig.legend(handles=handles,ncol=5,loc="lower center",frameon=False,fontsize=9,bbox_to_anchor=(.53,.056))
            fig.text(.11,.03,"Each model runs on the same application worker within a panel. The core row uses native switch events.",
                     fontsize=9,color="#344454")
            fig.subplots_adjust(left=.11,right=.99,top=.867,bottom=.154,hspace=.68,wspace=.29)
            pdf.savefig(fig)
            plt.close(fig)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    plot(parser.parse_args().base.resolve())
