"""Render the first verified deadline recovery from the cross-batch UART experiment."""

import argparse
import json
from pathlib import Path
import socket

from matplotlib.patches import Patch
from plot_scheduling_diagnosis import (
    COLORS, REGULAR, SECONDARY, WAIT, WAIT_INK, bars, label, lane, plt, save_vector_pdf, timeline,
)


def draw(root):
    evidence = json.loads((root / "uart-intervention-comparison.json").read_bytes())
    case = evidence["illustrative_window"]
    if not case:
        raise ValueError("No verified UART deadline recovery is available")
    before, after = case["control"], case["guarded"]
    due = after["due_peer"] / 1000
    assert before["due_peer"] == after["due_peer"] and before["end_peer"] > after["due_peer"] >= after["end_peer"]
    old_end = []
    for mode, current in (("control", before), ("guarded", after)):
        prior = case[f"prior_{mode}"]
        gap = (current["arrival_ms"] - prior["arrival_ms"]) & 0xffffffff
        old_end.append(prior["end_report"] / 1000 - gap)
    start = (min(before["queue_peer"], after["queue_peer"]) // 10000 - 1) * 10
    end = (int(max(before["end_peer"] / 1000, *old_end)) // 10 + 2) * 10
    fig, ax = timeline(
        "为即将就绪的告警留出串口发送机会",
        f"STM32F407 · NNoM · {case['setting']} 倍成簇告警 · 第 {case['reset']} 次复位，输入 {case['image']}",
        (start, end), (0, 5.15), range(start, end, 10), "距新批次计划到达的时间（ms）")
    for top, name, row, previous in ((3.90, "关闭串口预留", before, old_end[0]),
                                     (1.60, "启用串口预留", after, old_end[1])):
        ready, sending, finished = (row[k] / 1000 for k in ("queue_peer", "tx_peer", "end_peer"))
        label(ax, start, top + .58, name, bold=True, size=11)
        lane(ax, top, "新告警")
        lane(ax, top - .7, "上批报告")
        ax.broken_barh([(ready, sending - ready)], (top - .22, .44), facecolor=WAIT,
                       edgecolor=WAIT_INK, lw=.65, zorder=3)
        bars(ax, [(sending, finished, "io")], top)
        ax.plot(ready, top, "|", color=COLORS["har"], ms=11)
        label(ax, ready - 1.4, top + .33, f"待发 {ready:.1f}", ha="right", size=9, color=SECONDARY)
        color = COLORS["io"] if finished <= due else WAIT_INK
        ax.plot(finished, top, "D", color=color, ms=4.7, zorder=5)
        label(ax, finished - 2, top, f"{finished:.1f}", ha="right", color="white", bold=True, size=9)
        ax.plot(previous, top - .7, "D", color=COLORS["asc"], ms=4.7)
        label(ax, previous + 1.4, top - .7, f"{previous:.1f} 发完", color=SECONDARY, size=9,
              bbox={"facecolor": "white", "edgecolor": "none", "pad": 1.0})
    ax.axvline(due, color=WAIT_INK, linestyle="--", lw=1)
    label(ax, due + 1.2, 4.94, f"告警截止 {due:.1f} ms", color=WAIT_INK, size=9)
    fig.legend(handles=[
        Patch(color=WAIT, label="告警等待串口"),
        Patch(color=COLORS["io"], label="告警实际发送"),
        Patch(color=COLORS["asc"], label="上批报告发完"),
    ], loc="center left", bbox_to_anchor=(.04, .202), ncol=3, frameon=False, prop=REGULAR)
    prior = case["prior_guarded"]
    note = (f"启用预留后，上批报告自到达起 {prior['end_report']/1000:.1f} ms 发完，"
            f"也赶上了自己的 {prior['due_report']/1000:.1f} ms 截止时间。")
    label(fig, .05, .105, note, size=9.5, color=SECONDARY)
    save_vector_pdf(fig, root / "uart-intervention-timeline.pdf")
    fig.savefig(root / "uart-intervention-timeline.png", dpi=180)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wire_report", type=Path)
    root = parser.parse_args().wire_report.resolve()
    if socket.gethostname().split(".")[0] != "leon" or Path("/home/leon/esp32-pilot") not in root.parents:
        parser.error("Use the verified report on leon")
    draw(root)
