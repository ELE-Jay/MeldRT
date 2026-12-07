"""Plot the first held-out alarm rescued by the cross-batch handoff on leon."""

import argparse
import json
from pathlib import Path
import socket
import tarfile

from matplotlib.patches import Patch
from plot_scheduling_diagnosis import (
    COLORS, REGULAR, SECONDARY, WAIT_INK, bars, label, lane, plt, save_vector_pdf, timeline,
)


def load_pair(root, pre_release=False):
    cohort = root / "build" if pre_release else root / "timed-nnom-stm32" / "build"
    tag, load, modes = (("v1", ("clustered-alarm", 10), (5, 9)) if pre_release
                        else ("v2", ("bursty-alarm", 8), (8, 5)))
    if not (cohort / f"stm32-{tag}-verified").is_file():
        raise ValueError("The figure requires a verified STM32 replay")
    manifest = json.loads((cohort / "matrix/stm32/matrix.json").read_bytes())
    profile, = [i for i, spec in enumerate(manifest["profiles"])
                if (spec["family"], spec["scale"]) == load]
    with tarfile.open(cohort / f"stm32-{tag}-runs.tar.gz") as archive:
        records = json.load(archive.extractfile(f"runs/stm32-{tag}/records.json"))
    for reset in manifest["resets"]:
        paired = {}
        for mode in modes:
            trace = [entry for entry in records if entry["deployment"] == "joint"
                     and entry["reset"] == reset and entry["mode"] == mode
                     and entry["profile"] == profile]
            if [entry["image"] for entry in trace] != manifest["training"] + manifest["evaluation"]:
                raise ValueError("Mismatched input sequence")
            paired[mode] = {cur["image"]: (prev, cur) for prev, cur in zip(trace, trace[1:])}
        for image in manifest["evaluation"]:
            before, after = (paired[mode][image] for mode in modes)
            if (before[1]["end_peer"] > before[1]["due_peer"] and after[1]["joint"]
                    and after[1]["carried_from"] == after[0]["job"]):
                return reset, image, before, after
    raise ValueError("No captured alarm was rescued by the report handoff")


def draw(root, pre_release=False):
    reset, image, before, after = load_pair(root, pre_release)
    due = after[1]["due_peer"] / 1000
    end = max(before[1]["end_peer"], after[1]["end_peer"]) / 1000
    xmax = (int(end) // 20 + 2) * 20
    title = "在告警释放前保留推理机会" if pre_release else "在模型调用之间让出 CPU，新告警赶上截止时间"
    workload = "十倍成簇告警" if pre_release else "八倍突发告警"
    fig, ax = timeline(
        title, f"STM32F407 · NNoM · {workload} · 输入 {image}，第 {reset} 次复位",
        (-15, xmax), (-.2, 6.4), range(0, xmax, 20), "距新批次计划到达的时间（ms）")
    names = ("到达后才交接", "到达前预留") if pre_release else ("关闭跨批交接", "启用跨批交接")
    for top, pair, title in ((4.95, before, names[0]), (2.18, after, names[1])):
        previous, current = pair
        gap = (current["arrival_ms"] - previous["arrival_ms"]) & 0xffffffff
        old_start = previous["start_report"] / 1000 - gap
        old_end = previous["cpu_report"] / 1000 - gap
        release, start, cpu, tx, finished = (current[key] / 1000 for key in (
            "release_peer", "start_peer", "cpu_peer", "tx_peer", "end_peer"))
        label(ax, -15, top + .62, title, bold=True, size=11)
        for i, name in enumerate(("上批报告", "新告警推理", "新告警发送")):
            lane(ax, top - i * .62, name)
        parts = [(old_start, old_end, "asc")]
        if current["carried_from"]:
            reserved = previous.get("reserve_wait_us", 0) / 1000
            parts = [(old_start, start - reserved, "asc"), (cpu, old_end, "asc")]
            if reserved:
                ax.broken_barh([(start - reserved, reserved)], (top - .2, .4),
                               facecolor="#fff0ce", edgecolor=WAIT_INK, linewidth=.6, zorder=3)
            label(ax, (start + cpu) / 2, top, "报告让出 CPU", ha="center", color=SECONDARY, size=9)
        bars(ax, parts, top)
        ax.plot(old_end, top, "|", color=COLORS["asc"], ms=11)
        if current["carried_from"]:
            label(ax, old_end - 1.5, top, f"算完 {old_end:.1f}", color="white", size=8.5, ha="right")
        else:
            label(ax, old_end + 2, top, f"算完 {old_end:.1f}", color=SECONDARY, size=9)
        bars(ax, [(start, cpu, "har")], top - .62)
        ax.plot(release, top - .62, "|", color=COLORS["har"], ms=11)
        label(ax, start + 2, top - .62, f"{start:.1f} 开始", color="white", size=9)
        bars(ax, [(tx, finished, "io")], top - 1.24)
        color = COLORS["io"] if finished <= due else WAIT_INK
        ax.plot(finished, top - 1.24, "D", color=color, ms=5)
        offset = -4 if finished <= due else 3
        label(ax, finished + offset, top - 1.24, f"{finished:.1f} ms", size=9, color=color,
              ha="right" if finished <= due else "left",
              bbox={"facecolor": "white", "edgecolor": "none", "pad": 2})
    ax.axvline(due, color=WAIT_INK, linestyle="--", lw=1)
    label(ax, due + 2, 6.05, f"告警截止 {due:.1f} ms", color=WAIT_INK, size=9)
    fig.legend(handles=[Patch(color=COLORS[key], label=name) for key, name in (
        ("asc", "报告计算区间"), ("har", "告警推理区间"), ("io", "告警实际发送"))],
        loc="center left", bbox_to_anchor=(.04, .202), ncol=3, frameon=False, prop=REGULAR)
    explanation = "同一固件、输入和截止时间。棕色竖线标记告警释放，菱形标记最后一帧发完。"
    if pre_release:
        elapsed = after[0]["end_report"] / 1000
        deadline = after[0]["due_report"] / 1000
        explanation = (f"浅黄区间为预留时间。上批报告自到达起 {elapsed:.1f} ms 发完，"
                       f"截止时间为 {deadline:.1f} ms。")
    label(fig, .05, .105, explanation,
          size=9.5, color=SECONDARY)
    output = "pre-release-timeline" if pre_release else "checkpoint-timeline"
    save_vector_pdf(fig, root / f"{output}.pdf")
    fig.savefig(root / f"{output}.png", dpi=180)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint_report", type=Path)
    parser.add_argument("--pre-release", action="store_true")
    args = parser.parse_args()
    root = args.checkpoint_report.resolve()
    if socket.gethostname().split(".")[0] != "leon" or Path("/home/leon/esp32-pilot") not in root.parents:
        parser.error("Run against the verified evidence on leon")
    draw(root, args.pre_release)
