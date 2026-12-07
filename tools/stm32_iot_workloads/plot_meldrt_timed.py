"""Plot paired board events for two fixed sixfold workload cases on leon."""

import argparse
import hashlib
import json
from pathlib import Path
import socket

from plot_scheduling_diagnosis import COLORS, REGULAR, SECONDARY, WAIT_INK
from plot_scheduling_diagnosis import bars, label, lane, plt, save_vector_pdf
from matplotlib.patches import Patch


MODES = ("fixed-report", "fixed-peer", "native-cpu", "native-uart",
         "native-cpu-uart", "meldrt")


def read(path):
    return json.loads(path.read_text())


def paired(root, cohort, board, profile, include):
    folder = root / cohort
    run = folder / "runs" / (board + "-v1")
    build = folder / "build"
    matrix_path = build / "matrix" / board / "matrix.json"
    protocol = read(run / "protocol.json")
    if (not (build / (board + "-v1-verified")).is_file() or
            protocol["workload_matrix"] != hashlib.sha256(matrix_path.read_bytes()).hexdigest()):
        raise ValueError("Workload or replay receipt does not match")
    matrix = read(matrix_path)
    result = read(run / "summary.json")[profile]
    if result["scale"] != 6:
        raise ValueError("Expected the sixfold profile")
    rows = read(run / "records.json")
    arms = []
    for arm in ("joint-stock", "joint"):
        mode = MODES.index(result["selected"][arm])
        arms.append({row["image"]: row for row in rows if row["deployment"] == arm
                     and row["mode"] == mode and row["reset"] == 1 and row["profile"] == profile})
    for image in matrix["evaluation"]:
        native, meldrt = (arm[image] for arm in arms)
        if include(native, meldrt):
            return native, meldrt, result
    raise ValueError("No paired case matched the reported behavior")


def draw_panel(fig, data, top, title, focus, due_label):
    native, meldrt, scores = data
    due = native["due_" + focus] / 1000
    axis = fig.add_axes([.15, top - .235, .795, .213])
    xmax = 1.08 * max(due, *(max(r["end_report"], r["end_peer"]) / 1000 for r in (native, meldrt)))
    axis.set(xlim=(0, xmax), ylim=(-.60, 1.8), yticks=[])
    axis.set_axisbelow(True)
    axis.grid(axis="x", color="#e6edf1", linewidth=.7)
    axis.tick_params(axis="x", colors=SECONDARY, labelsize=9, length=3)
    for side in ("left", "top", "right"):
        axis.spines[side].set_visible(False)
    axis.spines["bottom"].set_color("#a5b5c0")
    label(fig, .05, top + .050, title, bold=True, size=14)
    label(fig, .05, top + .018, "相同输入 {}，第 1 次实板复位".format(native["image"]),
          color=SECONDARY, size=9.5)
    axis.axvline(due, color=WAIT_INK, linestyle="--", lw=1.1, zorder=2)
    label(axis, due, 1.67, "{} {:.1f}".format(due_label, due),
          color=WAIT_INK, size=9.5, ha="center")

    for y, arm, name, row in ((1.01, "joint-stock", "Zephyr", native),
                              (.00, "joint", "MeldRT", meldrt)):
        lane(axis, y, name)
        spans = [(0, row["arrival_lag_us"], "other"),
                 (row["release_report"], row["stage"], "asc"),
                 (row["start_report"], row["cpu_report"], "asc"),
                 (row["start_peer"], row["cpu_peer"], "har")]
        bars(axis, [(start / 1000, end / 1000, role) for start, end, role in spans], y)
        start, end = (row[key + "_" + focus] / 1000 for key in ("tx", "end"))
        tone = COLORS["io"] if end <= due else WAIT_INK
        axis.hlines(y - .30, start, end, color=tone, lw=2, zorder=3)
        axis.plot(end, y - .30, marker="D", ms=5, color=tone)
        label(axis, end + 5, y - .30, "{:.1f} ms".format(end), color=tone, size=9)
        if row["arrival_lag_us"] >= 40_000:
            delay = row["arrival_lag_us"] / 1000
            label(axis, delay / 2, y, "等待 {:.0f} ms".format(delay), ha="center",
                  color=SECONDARY, size=9)
        count = scores["results"][arm]
        label(axis, -.018, y - .32, "{}/{} 联合达标".format(count["joint"], count["windows"]),
              transform=axis.get_yaxis_transform(), ha="right", color=SECONDARY, size=8.5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    root = args.report.resolve()
    if socket.gethostname().split(".")[0] != "leon" or Path("/home/leon/esp32-pilot") not in root.parents:
        parser.error("This figure is generated from leon evidence")

    timed = paired(root, "timed-tflm-stm32", "stm32", 5,
                   lambda native, meldrt: meldrt["joint"] and not native["joint"]
                   and native["end_peer"] > native["due_peer"])
    overload = paired(root, "timed-nnom-serial", "esp32", 3,
                      lambda native, meldrt: both_reports_late(native, meldrt) and meldrt["branch"] == 0)
    fig = plt.figure(figsize=(11.7, 7.6), facecolor="white")
    label(fig, .05, .953, "六倍负载下，推理与串口何时完成", bold=True, size=21)
    draw_panel(fig, timed, .850, "STM32F407 · TFLM · 连续推理", "peer", "独立任务报文截止")
    draw_panel(fig, overload, .516, "ESP32 · NNoM · 异步告警", "report", "告警报文截止")
    label(fig, .55, .221, "距该批次计划到达的时间（ms）", ha="center", color=SECONDARY, size=10)
    handles = [Patch(color=COLORS[k], label=value) for k, value in
               (("other", "批次排队"), ("asc", "报告推理"), ("har", "另一项推理"),
                ("io", "按时发送"))]
    handles.append(Patch(color=WAIT_INK, label="晚于截止"))
    fig.legend(handles=handles, bbox_to_anchor=(.045, .151), loc="center left", ncol=len(handles),
               frameon=False, prop={"fname": REGULAR.get_file(), "size": 9.5})
    label(fig, .05, .081, "色带是板端记录的阶段区间，包含中断。菱形是目标报文末帧发完的时间。",
          color=SECONDARY, size=9.5)
    label(fig, .05, .051, "每行分数使用该设置的全部留出窗口，时间线各展示一个与原生 Zephyr 配对的窗口。",
          color=SECONDARY, size=9.5)
    save_vector_pdf(fig, root / "timed-scheduling.pdf")
    plt.close(fig)


def both_reports_late(native, meldrt):
    return all(row["end_report"] > row["due_report"] for row in (native, meldrt))


if __name__ == "__main__":
    main()
