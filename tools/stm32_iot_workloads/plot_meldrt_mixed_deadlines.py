"""Plot verified deadline counts and one paired UART example on leon."""

import argparse
from collections import Counter
import json
from pathlib import Path
import socket
from statistics import median

from matplotlib.patches import Patch
from plot_scheduling_diagnosis import (
    COLORS, REGULAR, SECONDARY, WAIT, WAIT_INK, label, lane, plt, save_vector_pdf, timeline,
)

FAMILY_LABELS = {
    "alternating-deadlines": "双前台任务",
    "alternating-deadlines-telemetry": "含遥测",
    "compact-status": "短报告与详细告警",
    "diagnostic-bursts": "突发诊断与遥测",
}


def draw_comparison(root, cohorts, stem="mixed-deadline"):
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.6), constrained_layout=True)
    configs = [f"{cohort['board']} · {cohort['engine'].split(' + ')[0].split(' v')[0]}"
               for cohort in cohorts]
    profiles = [f"{FAMILY_LABELS[p['family']]}\n{p['scale']} 档"
                for p in cohorts[0]["settings"]]
    counts = [[p["results"]["joint"]["joint"] - p["best_native"] for p in c["settings"]]
              for c in cohorts]
    improvement = [[100 * (1 - p["results"]["joint"]["both_median_us"] /
                            p["best_native_both_median_us"]) for p in c["settings"]] for c in cohorts]
    for ax, title, cells in zip(axes, ("同时按时完成次数", "较晚报文的完成时延中位数"), (counts, improvement)):
        limit = max(1, max(abs(value) for row in cells for value in row))
        ax.imshow(cells, cmap="BrBG", vmin=-limit, vmax=limit, aspect="auto")
        ax.set_title(title, fontproperties=REGULAR, fontsize=13, pad=12)
        ax.set_xticks(range(4))
        ax.set_xticklabels(profiles, fontproperties=REGULAR)
        ax.set_yticks(range(len(configs)))
        ax.set_yticklabels(configs, fontproperties=REGULAR)
        ax.tick_params(length=0, pad=7, labelsize=9)
        for spine in ax.spines.values():
            spine.set_visible(False)
        for i, cohort in enumerate(cohorts):
            for j, setting in enumerate(cohort["settings"]):
                value = cells[i][j]
                text = (f"{setting['results']['joint']['joint']} : {setting['best_native']}"
                        if ax is axes[0] else f"{value:+.2f}%")
                label(ax, j, i, text, size=11, ha="center", bold=True,
                      color="white" if abs(value) > 0.62 * limit else "#203344")
    fig.suptitle("MeldRT 与逐组表现最好的实测原生策略", fontproperties=REGULAR, fontsize=17)
    label(axes[0], .5, -.23, "每组 24 个窗口 · MeldRT : 原生", transform=axes[0].transAxes,
          ha="center", size=9, color=SECONDARY)
    label(axes[1], .5, -.23, "正值表示 MeldRT 用时更短", transform=axes[1].transAxes,
          ha="center", size=9, color=SECONDARY)
    save_vector_pdf(fig, root / f"{stem}-comparison.pdf")
    fig.savefig(root / f"{stem}-comparison.png", dpi=180)
    plt.close(fig)


def example_to_plot(cohorts):
    for control in ("best_native", "previous_meldrt"):
        cases = []
        for cohort in cohorts:
            for setting in cohort["settings"]:
                recovered = [e for e in setting["examples"] if e["meldrt"]["joint"] and not e[control]["joint"]]
                repeats = Counter(e["position"] for e in recovered)
                for example in recovered:
                    cases.append((repeats[example["position"]], cohort, setting, example))
        if cases:
            _, cohort, setting, example = max(cases, key=lambda x: x[0])
            return cohort, setting, example, control
    for control in ("best_native", "previous_meldrt", "fixed_frame_guard"):
        cases = []
        for cohort in cohorts:
            for setting in cohort["settings"]:
                by_position = {}
                for example in setting["examples"]:
                    before, after = example.get(control), example["meldrt"]
                    if not before or not before["joint"] or not after["joint"]:
                        continue
                    saved = max(before["end_peer"], before["end_report"]) - max(after["end_peer"], after["end_report"])
                    by_position.setdefault(example["position"], []).append((saved, example))
                for measure in by_position.values():
                    faster = [pair for pair in measure if pair[0] > 2000]
                    if len(faster) >= 2:
                        gain = median(item[0] for item in faster)
                        _, example = min(faster, key=lambda pair: abs(pair[0] - gain))
                        cases.append((len(faster), gain, cohort, setting, example))
        if cases:
            _, _, cohort, setting, example = max(cases, key=lambda item: item[:2])
            return cohort, setting, example, control
    return None


def draw_example(root, cohorts, stem="mixed-deadline"):
    choice = example_to_plot(cohorts)
    if choice is None:
        return
    cohort, setting, example, control = choice
    source = (
        {"joint-stock": "Zephyr", "rtthread": "RT-Thread", "threadx": "ThreadX",
         "freertos": "FreeRTOS", "freertos-f4": "FreeRTOS"}[setting["best_native_policy"][0]]
        if control == "best_native" else (
            "MeldRT 固定帧预留" if control == "fixed_frame_guard" else "上一版 MeldRT")
    )
    before, after = example[control], example["meldrt"]
    limit = max(row[f"{field}_{role}"] for row in (before, after)
                for role in ("report", "peer") for field in ("end", "due")) / 1000
    step = 50 if limit < 450 else 100
    end = (int(limit) // step + 1) * step
    phase = FAMILY_LABELS[setting["family"]]
    fig, ax = timeline(
        "同一个负载窗口，两条消息何时发完",
        f"{cohort['board']} · {cohort['engine']} · {phase} {setting['scale']} 档 · "
        f"复位 {example['reset']}，序列位置 {example['position'] + 1}",
        (0, end), (-.1, 5.0), range(0, end + 1, step), "距计划到达的时间（ms）",
    )
    for top, name, row in ((3.90, source, before), (1.60, "MeldRT", after)):
        label(ax, 0, top + .57, name, bold=True)
        for y, role, name in ((top, "report", "报告"), (top - .78, "peer", "告警")):
            lane(ax, y, name)
            ready, start, done, due = (row[f"{k}_{role}"] / 1000 for k in ("queue", "tx", "end", "due"))
            if role == "peer":
                release, order = row["release_peer"] / 1000, row["start_peer"] / 1000
                ax.broken_barh([(release, order - release)], (y - .16, .32),
                               facecolors=COLORS["asc"], lw=0, zorder=3)
                ax.plot(order, y, "o", color=COLORS["asc"], ms=3.5, zorder=4)
                label(ax, order, y + .25, f"开始 {order:.1f}", size=8.5, ha="left")
                label(ax, due, y - .29, f"截止 {due:.1f}", size=8.5, ha="center", color=WAIT_INK)
            ax.broken_barh([(ready, start - ready)], (y - .16, .32),
                           facecolors=WAIT, lw=0, zorder=3)
            ax.hlines(y, start, done, color=COLORS["io"], linewidth=2.5, zorder=3)
            ax.plot(due, y, "|", color=WAIT_INK, ms=15, mew=1.25, zorder=4)
            ax.plot(done, y, "D", color=COLORS["io"] if done <= due else "#a34839", ms=4, zorder=5)
            label(ax, done, y + .25, f"{done:.1f}", size=8.5, ha="center")
    fig.legend(handles=[
        Patch(color=COLORS["asc"], label="告警释放到开始"),
        Patch(color=WAIT, label="等待首帧"), Patch(color=COLORS["io"], label="首帧至发送完成"),
        Patch(color=WAIT_INK, label="截止时间"), Patch(color="#a34839", label="逾期完成"),
    ], loc="center left", bbox_to_anchor=(.04, .197), ncol=5, frameon=False, prop=REGULAR)
    label(fig, .05, .105, "首帧至完成区间包含可能的帧间等待。两个方案使用同一输入及截止时间。",
          size=9.5, color=SECONDARY)
    save_vector_pdf(fig, root / f"{stem}-timeline.pdf")
    fig.savefig(root / f"{stem}-timeline.png", dpi=180)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--overlap", action="store_true")
    args = parser.parse_args()
    root = args.report.resolve()
    if socket.gethostname().split(".")[0] != "leon" or Path("/home/leon/esp32-pilot") not in root.parents:
        parser.error("Use the verified report on leon")
    stem = "overlap" if args.overlap else "mixed-deadline"
    cohorts = json.loads((root / f"{stem}-comparison.json").read_bytes())["cohorts"]
    draw_comparison(root, cohorts, stem)
    draw_example(root, cohorts, stem)


if __name__ == "__main__":
    main()
