"""Draw a rechecked sixfold alarm window with and without the drain barrier."""

import argparse
import json
from pathlib import Path
import socket

from matplotlib.patches import Patch
from plot_scheduling_diagnosis import (
    COLORS, REGULAR, SECONDARY, WAIT_INK, bars, label, lane, plt, save_vector_pdf, timeline,
)


def load_pair(root):
    cohort = root / "timed-nnom-stm32"
    if not (cohort / "build/stm32-v1-verified").is_file():
        raise ValueError("The figure requires a verified STM32 replay")
    run = cohort / "runs/stm32-v1"
    manifest = json.loads((cohort / "build/matrix/stm32/matrix.json").read_text())
    profile, = [i for i, p in enumerate(manifest["profiles"])
                if (p["family"], p["scale"]) == ("independent-alarm", 6)]
    records = json.loads((run / "records.json").read_text())
    pairs = {}
    for r in manifest["resets"]:
        for mode in (7, 5):
            trace = [x for x in records if x["deployment"] == "joint" and x["reset"] == r
                     and x["profile"] == profile and x["mode"] == mode]
            if [x["image"] for x in trace] != manifest["training"] + manifest["evaluation"]:
                raise ValueError("The same arrival and input sequence must be present")
            pairs.update({(r, right["image"], mode): (left, right) for left, right in zip(trace, trace[1:])})
    for r in manifest["resets"]:
        for image in manifest["evaluation"]:
            before, after = pairs[r, image, 7], pairs[r, image, 5]
            if not before[1]["joint"] and after[1]["joint"] and after[1]["previous_wire_overlap_us"]:
                return r, image, before, after
    raise ValueError("No sixfold deadline recovery across the UART boundary")


def draw(root):
    reset, image, before, after = load_pair(root)
    due = after[1]["due_peer"] / 1000
    end = max(before[1]["end_peer"], after[1]["end_peer"]) / 1000
    xmax = max((int(end) // 20 + 1) * 20, (int(due) // 20 + 1) * 20)
    fig, ax = timeline(
        "上一批还在发送，下一批已开始推理",
        f"STM32F407 · NNoM · 六倍独立告警 · 输入 {image}，第 {reset} 次复位",
        (0, xmax), (-.2, 6.), range(0, xmax + 1, 20), "距新批次计划到达的时间（ms）")
    for top, pair, title in ((4.85, before, "等待上一批发完"), (2.20, after, "发送与下一批推理重叠")):
        previous, current = pair
        interval = (current["arrival_ms"] - previous["arrival_ms"]) & 0xffffffff
        previous_wire = max(previous[f"end_{role}"] for role in ("peer", "report", "background")) / 1000 - interval
        release, start, cpu, tx, finished = (current[key] / 1000 for key in (
            "release_report", "start_peer", "cpu_peer", "tx_peer", "end_peer"))
        label(ax, 0, top + .62, title, bold=True, size=11)
        for i, name in enumerate(("上一批", "新告警推理", "新告警发送")):
            lane(ax, top - i * .62, name)
        bars(ax, [(0, max(0, previous_wire), "other")], top)
        ax.plot(previous_wire, top, "|", color=SECONDARY, ms=12, clip_on=True)
        label(ax, previous_wire + 2, top, f"发完 {previous_wire:.1f}", size=9, color=SECONDARY)
        bars(ax, [(start, cpu, "har")], top - .62)
        ax.plot(release, top - .62, "|", color=COLORS["asc"], ms=12)
        bars(ax, [(tx, finished, "io")], top - 1.24)
        color = COLORS["io"] if finished <= due else WAIT_INK
        ax.plot(finished, top - 1.24, "D", color=color, ms=5)
        label(ax, finished, top - 1.61, f"{finished:.1f} ms", ha="center", size=9, color=color)
    ax.axvline(due, color=WAIT_INK, linestyle="--", lw=1)
    label(ax, due + 2, 5.75, f"告警截止 {due:.1f} ms", color=WAIT_INK, size=9)
    fig.legend(handles=[Patch(color=COLORS[k], label=v) for k, v in (
        ("other", "上一批尚有报文"), ("har", "告警推理"), ("io", "告警发送"))],
        loc="center left", bbox_to_anchor=(.04, .202), ncol=3, frameon=False, prop=REGULAR)
    label(fig, .05, .103, "两行使用同一固件、输入和时限。蓝色竖线标记该批次报告就绪，灰带只标明上一批尚未发完。",
          size=9.5, color=SECONDARY)
    save_vector_pdf(fig, root / "streaming-timeline.pdf")
    fig.savefig(root / "streaming-timeline.png", dpi=180)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stream_report", type=Path)
    root = parser.parse_args().stream_report.resolve()
    if socket.gethostname().split(".")[0] != "leon" or Path("/home/leon/esp32-pilot") not in root.parents:
        parser.error("Run against the verified evidence on leon")
    draw(root)
