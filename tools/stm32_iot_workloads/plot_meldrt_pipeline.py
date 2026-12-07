"""Plot a paired, replay-verified STM32 inference across its UART handoff."""

import argparse
import json
from pathlib import Path
import socket

from matplotlib.patches import Patch
from plot_scheduling_diagnosis import COLORS, REGULAR, SECONDARY, WAIT_INK
from plot_scheduling_diagnosis import bars, label, lane, plt, save_vector_pdf, timeline


def load_case(path, profile):
    if not (path/"build/stm32-v1-verified").is_file():
        raise ValueError("Missing recorded replay result")
    run = path/"runs/stm32-v1"
    config = json.loads((path/"build/matrix/stm32/matrix.json").read_text())
    summary = json.loads((run/"summary.json").read_text())[profile]
    active = [r for r in json.loads((run/"records.json").read_text())
              if r["deployment"] == "joint" and r["reset"] == 1 and r["profile"] == profile]
    return config["evaluation"], summary, {b["image"]: (a, b) for a, b in zip(active, active[1:])}


def draw_change(output, old, new, scores, on_time_key):
    due = old[1]["due_" + on_time_key] / 1000
    limit = 1.12 * max(due, *(max(r[1]["end_report"], r[1]["end_peer"]) / 1000 for r in (old, new)))
    ticks = range(0, int(limit)+1, 20)
    summary = [s["results"]["joint"] for s in scores]
    fig, axis = timeline(
        "下一批推理与上一批串口发送重叠",
        "STM32F407 · NNoM · 两倍连续推理 · 同一输入 {} 和第 1 次复位".format(new[1]["image"]),
        (0, limit), (-.5, 4.9), ticks, "距当前批次计划到达的时间（ms）")
    axis.axvline(due, lw=1, color=WAIT_INK, linestyle="--", zorder=2)
    label(axis, due, 4.7, "独立报文截止 {:.1f} ms".format(due), ha="center", size=10, color=WAIT_INK)
    for y, (previous, r), name, counts in zip((3.4, 1.0), (old, new), ("原执行顺序", "允许跨批重叠"), summary):
        release = (r["arrival_ms"] - previous["arrival_ms"]) & 0xffffffff
        remaining = max(previous["end_" + key] for key in ("report", "peer", "background")) - 1000 * release
        lane(axis, y+.55, "上一批串口")
        if remaining > 0:
            bars(axis, [(0, remaining/1000, "io")], y+.55)
        lane(axis, y, name)
        if r.get("prefix_us"):
            prefix_start = ((r["prefix_start_ms"] - r["arrival_ms"]) & 0xffffffff) * 1000
            prefix_end = prefix_start + r["prefix_us"]
        else:
            prefix_start = r["release_report"]
            prefix_end = r["stage"]
        segments = ((prefix_start, prefix_end, "asc"),
                    (r["start_report"], r["cpu_report"], "asc"),
                    (r["start_peer"], r["cpu_peer"], "har"))
        bars(axis, [(a/1000, b/1000, phase) for a,b,phase in segments if a < b], y)
        end = r["end_" + on_time_key] / 1000
        on_time = end <= due
        tone = COLORS["io"] if on_time else WAIT_INK
        axis.plot(end, y-.40, marker="D", color=tone, ms=5)
        label(axis, end-2 if on_time else end+2, y-.40, "{:.1f} ms".format(end),
              ha="right" if on_time else "left", color=tone, size=10)
        label(axis, -.018, y-.37, "{}/{} 联合达标".format(counts["joint"], counts["windows"]),
              transform=axis.get_yaxis_transform(), ha="right", size=9, color=SECONDARY)
    legend = [Patch(color=COLORS[key], label=text) for key,text in
              (("io", "上一批串口未排空"), ("asc", "报告推理"), ("har", "独立推理"))]
    fig.legend(handles=legend, loc="center left", bbox_to_anchor=(.043,.175),
               ncol=len(legend), frameon=False, prop={"fname": REGULAR.get_file(), "size": 9.5})
    label(fig, .047, .103, "菱形标记当前批独立报文发送完成。任务到达时间和截止时间来自同一份冻结计划。",
          color=SECONDARY, size=9)
    label(fig, .047, .065, "时间线各展示同一窗口，联合达标次数使用全部留出窗口。",
          color=SECONDARY, size=9)
    save_vector_pdf(fig, output)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    root = args.report.resolve()
    if socket.gethostname().split(".")[0] != "leon" or Path("/home/leon/esp32-pilot") not in root.parents:
        parser.error("Timeline is generated on leon")
    before = root.parent/"meldrt-workload-async-20261205-v3/timed-nnom-stm32"
    images, old_score, old = load_case(before, 4)
    new_images, new_score, new = load_case(root/"timed-nnom-stm32", 0)
    if images != new_images:
        raise ValueError("Different held-out inputs")
    for image in images:
        if image in old and image in new:
            a, b = old[image][1], new[image][1]
            if (not a["joint"] and b["joint"] and a["due_peer"] == b["due_peer"]
                    and a["end_peer"] > a["due_peer"] and b["prefix_overlap_us"] > 0):
                draw_change(root/"paced-handoff.pdf", old[image], new[image],
                            (old_score, new_score), "peer")
                return
    raise ValueError("No matched example of an overdue packet recovered with witnessed overlap")


if __name__ == "__main__":
    main()
