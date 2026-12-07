"""Draw the paired first-inference preemption trace on leon."""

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
                if (p["family"], p["scale"]) == ("independent-alarm", 2)]
    records = json.loads((run / "records.json").read_text())
    by_mode = {
        mode: {(r["reset"], r["image"]): r for r in records
               if r["profile"] == profile and r["deployment"] == "joint" and r["mode"] == mode
               and r["image"] in manifest["evaluation"]}
        for mode in (6, 5)
    }
    expected = {(reset, image) for reset in manifest["resets"] for image in manifest["evaluation"]}
    if any(set(mode) != expected for mode in by_mode.values()):
        raise ValueError("The paired held-out windows differ")
    before, after = by_mode[6], by_mode[5]
    key = next((reset, image) for reset in manifest["resets"] for image in manifest["evaluation"]
               if before[reset, image]["end_peer"] > before[reset, image]["due_peer"]
               and after[reset, image]["joint"] and after[reset, image]["queue_peer"] < after[reset, image]["stage"])
    return key, before[key], after[key]


def draw(root):
    (reset, image), before, after = load_pair(root)
    due = before["due_peer"] / 1000
    xmax = (max(before["end_peer"], after["end_peer"], after["stage"]) // 10_000 + 2) * 10
    fig, ax = timeline(
        "告警到达时，内核可先运行告警模型",
        f"STM32F407 · NNoM · 两倍独立告警 · 同一固件、输入 {image}、第 {reset} 次复位",
        (0, xmax), (-.3, 4.6), range(0, xmax, 10), "距计划到达的时间（ms）")
    for y, record, title in ((3.2, before, "首段结束后仲裁"), (1.15, after, "告警到达即仲裁")):
        lane(ax, y, "推理")
        lane(ax, y - .55, "告警串口")
        label(ax, 0, y + .63, title, bold=True, size=11)
        prefix_start, prefix_end, peer_start, peer_end, queued, tx, finished = (
            record[key] / 1000
            for key in ("release_report", "stage", "start_peer", "cpu_peer", "queue_peer", "tx_peer", "end_peer"))
        prefix = ([(prefix_start, peer_start, "asc"), (queued, prefix_end, "asc")]
                  if peer_start < prefix_end else [(prefix_start, prefix_end, "asc")])
        bars(ax, prefix + [(peer_start, peer_end, "har")], y)
        bars(ax, [(tx, finished, "io")], y - .55)
        ax.plot(finished, y - .55, "D", color=COLORS["io"] if finished <= due else WAIT_INK, ms=5)
        label(ax, finished, y - .91, f"{finished:.2f} ms", ha="center", size=9,
              color=COLORS["io"] if finished <= due else WAIT_INK)
    ax.axvline(due, linestyle="--", lw=1, color=WAIT_INK)
    label(ax, due + 1, 4.24, f"告警截止 {due:.2f} ms", color=WAIT_INK, size=9)
    fig.legend(handles=[Patch(color=COLORS[key], label=value) for key, value in (
        ("asc", "报告首段"), ("har", "告警推理"), ("io", "告警发送"))],
        loc="center left", bbox_to_anchor=(.04, .195), ncol=3, frameon=False, prop=REGULAR)
    label(fig, .05, .095, "从两种内核模式的配对事件还原阶段区间。两份前台输出均在各自截止时间内完成才算达标。",
          size=9.5, color=SECONDARY)
    save_vector_pdf(fig, root / "early-release-timeline.pdf")
    fig.savefig(root / "early-release-timeline.png", dpi=180)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release_report", type=Path)
    report = parser.parse_args().release_report.resolve()
    if socket.gethostname().split(".")[0] != "leon" or Path("/home/leon/esp32-pilot") not in report.parents:
        parser.error("Run beside the verified measurement archive on leon")
    draw(report)
