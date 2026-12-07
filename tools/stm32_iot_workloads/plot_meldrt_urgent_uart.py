"""Illustrate a paired UART deadline recovery from the audited tenfold workload."""

import argparse
import json
from pathlib import Path
import socket

from plot_scheduling_diagnosis import COLORS, SECONDARY, WAIT_INK, label, plt, save_vector_pdf


MODES = ("fixed-report", "fixed-peer", "native-cpu", "native-uart", "native-cpu-uart", "meldrt")


def load_pair(report):
    cohort = report / "timed-nnom-stm32"
    if not (cohort / "build/stm32-v1-verified").is_file():
        raise ValueError("The figure needs verified board replays")
    run = cohort / "runs/stm32-v1"
    matrix = json.loads((cohort / "build/matrix/stm32/matrix.json").read_text())
    profile, = [i for i, p in enumerate(matrix["profiles"])
                if (p["family"], p["scale"]) == ("urgent-alert", 10)]
    result = json.loads((run / "summary.json").read_text())[profile]
    rows = json.loads((run / "records.json").read_text())
    records = {
        arm: {(r["reset"], r["image"]): r for r in rows if r["deployment"] == arm
              and r["mode"] == MODES.index(result["selected"][arm]) and r["profile"] == profile
              and r["image"] in matrix["evaluation"]}
        for arm in ("joint-stock", "joint")
    }
    ordinary, meldrt = records["joint-stock"], records["joint"]
    candidates = sorted(k for k, r in meldrt.items() if r["joint"] and not ordinary[k]["joint"]
                        and ordinary[k]["end_report"] > ordinary[k]["due_report"])
    if not candidates:
        raise ValueError("No paired recovery of the urgent UART report")
    first = candidates[0]
    return first, (ordinary[first], meldrt[first]), result


def draw(report):
    (reset, image), pair, result = load_pair(report)
    fig = plt.figure(figsize=(10.8, 4.55), facecolor="white")
    label(fig, .06, .92, "短时限告警在串口队列里等了多久", size=20, bold=True)
    label(fig, .06, .85, "STM32F407 · NNoM · 十倍紧急告警 · 输入 {}，第 {} 次实板复位".format(image, reset),
          size=10, color=SECONDARY)

    starts = [r["tx_report"]/1000 for r in pair]
    enqueued = [r["queue_report"]/1000 for r in pair]
    ends = [r["end_report"]/1000 for r in pair]
    deadline = pair[0]["due_report"]/1000
    bounds = ((min(enqueued)-1.5, max(starts)+4), (min(ends)-3, max(ends)+5))
    boxes = ((.17,.27,.34,.44),(.59,.27,.34,.44))
    queue_axis, finish_axis = (fig.add_axes(box) for box in boxes)
    for ax, box, lim, heading in zip((queue_axis, finish_axis), boxes, bounds,
                                    ("报文入队至开始发送", "最后一个字节发送完成")):
        ax.set(xlim=lim, ylim=(-.45,1.48), yticks=[])
        ax.set_axisbelow(True)
        ax.grid(axis="x", color="#e6edf1", linewidth=.7)
        for spine in ("top", "left", "right"):
            ax.spines[spine].set_visible(False)
        ax.tick_params(axis="x", labelsize=9, colors=SECONDARY)
        label(fig, box[0], .75, heading, bold=True, size=11)
    for y, arm, name, queued, start, end in zip(
            (1.,0.),("joint-stock","joint"),("Zephyr","MeldRT"),enqueued,starts,ends):
        score=result["results"][arm]
        label(queue_axis,-.04,y,name,transform=queue_axis.get_yaxis_transform(),ha="right",size=11)
        label(queue_axis,-.04,y-.23,"{}/{} 同时达标".format(score["joint"],score["windows"]),
              transform=queue_axis.get_yaxis_transform(),ha="right",size=8.5,color=SECONDARY)
        tone = COLORS["io"] if end <= deadline else WAIT_INK
        queue_axis.hlines(y,queued,start,color=tone,lw=4)
        queue_axis.plot(queued,y,"o",color=COLORS["asc"],ms=5)
        queue_axis.plot(start,y,"D",color=tone,ms=5)
        label(queue_axis,queued,y+.24,"等待 {:.2f} ms".format(start-queued),size=9,color=tone)
        finish_axis.plot(end,y,"D",color=tone,ms=6)
        label(finish_axis,end+.25,y-.19,"{:.2f} ms".format(end),size=9,color=tone)
    finish_axis.axvline(deadline,linestyle="--",lw=1,color=WAIT_INK)
    label(finish_axis,deadline,1.38,"截止 {:.2f} ms".format(deadline),ha="center",size=9,color=WAIT_INK)
    label(fig,.55,.17,"距该批次计划到达的时间（ms）",ha="center",size=9.5,color=SECONDARY)
    label(fig,.06,.065,"两行采用相同输入、张量布局、DMA 驱动与截止时间。达标数来自全部留出窗口。",
          size=9,color=SECONDARY)
    save_vector_pdf(fig, report / "urgent-uart-timeline.pdf")
    plt.close(fig)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("report",type=Path)
    root=p.parse_args().report.resolve()
    if socket.gethostname().split(".")[0]!="leon" or Path("/home/leon/esp32-pilot") not in root.parents:
        p.error("Run the evidence-backed chart on leon")
    draw(root)
