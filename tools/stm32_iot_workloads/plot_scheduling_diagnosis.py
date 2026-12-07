"""Build the two annotated TinyML timelines on leon from archived board traces."""

import argparse
import sys
from io import BytesIO
from pathlib import Path
from subprocess import run

import cairo
import gi
import matplotlib

gi.require_version("Rsvg", "2.0")
from gi.repository import Rsvg

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties
from matplotlib.patches import Patch, Rectangle


FONT_DIR = Path("/usr/share/fonts/opentype/noto")
REGULAR = FontProperties(fname=str(FONT_DIR / "NotoSansCJK-Regular.ttc"))
BOLD = FontProperties(fname=str(FONT_DIR / "NotoSansCJK-Bold.ttc"), weight="bold")
INK = "#203344"
SECONDARY = "#465c6d"
COLORS = {
    "other": "#e2e8ed", "asc": "#356c99", "har": "#a55226",
    "io": "#207363", "irq": "#55466e",
}
WAIT = "#f7e3b1"
WAIT_INK = "#77501a"
ESP_ROLES = ("other", "asc", "har", "io", "io", "other")


def label(target, x, y, value, *, size=11, bold=False, color=INK, **kwargs):
    return target.text(x, y, value, fontsize=size, color=color,
                       fontproperties=BOLD if bold else REGULAR, va="center", **kwargs)


def timeline(title, subtitle, x_limits, y_limits, ticks, time_label):
    fig = plt.figure(figsize=(11.7, 6.0), facecolor="white")
    label(fig, .045, .938, title, size=23, bold=True)
    label(fig, .045, .877, subtitle, size=10.5, color=SECONDARY)
    ax = fig.add_axes([.155, .31, .79, .505])
    ax.set(xlim=x_limits, ylim=y_limits, xticks=ticks, yticks=[])
    ax.set_xlabel(time_label, fontproperties=REGULAR, color=SECONDARY, labelpad=6)
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="#e6edf1", linewidth=.7)
    ax.tick_params(axis="x", colors=SECONDARY, labelsize=9, length=3)
    for side in ("left", "top", "right"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color("#a5b5c0")
    return fig, ax


def lane(ax, y, name):
    ax.axhspan(y-.22, y+.22, color="#f1f4f6", lw=0, zorder=1)
    label(ax, -.018, y, name, transform=ax.get_yaxis_transform(), ha="right", size=10)


def bars(ax, spans, y):
    for role, color in COLORS.items():
        intervals = [(a, b-a) for a, b, owner in spans if owner == role]
        ax.broken_barh(intervals, (y-.22, .44), facecolors=color, lw=0, zorder=3)


def note(ax, x, y, value, **kwargs):
    label(ax, x, y, value, size=10, zorder=5, **kwargs)


def bracket(ax, left, right, y, value, *, color=WAIT_INK):
    ax.annotate("", (right, y), (left, y),
                arrowprops=dict(arrowstyle="|-|", color=color, lw=1.15, shrinkA=0, shrinkB=0))
    note(ax, (left+right)/2, y+.14, value, ha="center", bold=True, color=color)


def legend(fig, io_name, *, irq=False):
    names = {"asc": "声学推理", "har": "动作推理", "io": io_name, "other": "其他或空闲"}
    if irq:
        names["irq"] = "已记录的中断"
    fig.legend(handles=[Patch(color=COLORS[k], label=v) for k, v in names.items()],
               loc="center left", bbox_to_anchor=(.038, .205), ncol=len(names),
               frameon=False, prop={"fname": REGULAR.get_file(), "size": 9.5},
               columnspacing=1.6)


def summary_box(fig):
    fig.add_artist(Rectangle((.045, .068), .91, .092, transform=fig.transFigure,
                             facecolor="#edf3f7", edgecolor="none", zorder=0))


def draw_stm32(root, source):
    fig, ax = timeline("STM32 单核 · 动作在等共享推理线程",
                       "FreeRTOS + X-CUBE-AI · 相同模型输入与固件 · 50 Hz 串口上报",
                       (0, 37.5), (-.17, 4.31), range(0, 37, 4),
                       "距声学任务释放的时间（ms）")
    cases = (("tx-history", 15, 3.17, "声学整次调用结束后才派发动作"),
             ("first-boundary", 18, .98, "在首个可切换的算子边界派发动作"))
    waits, ends = [], []
    for name, mode, y, title in cases:
        folder = root / "runs/f4-layer-test-v1" / f"r1-{name}-1"
        record = source.read(folder / "verified.json")
        capture = folder / record["capture"]
        if record["mode"] != mode or source.sha(capture) != record["capture_sha256"]:
            raise ValueError(f"STM32 record does not bind the expected capture: {folder}")
        jobs = source.focal(record)
        audio, motion = jobs["asc"], jobs["har"]
        origin = audio["due"]

        def ms(time_us):
            return (time_us-origin)/1000

        spans = []
        for start, end, owner in source.cpu_spans(capture.read_bytes(), origin, origin+37500):
            role = {"irq": "irq", 2: "io"}.get(owner, "other")
            spans.append((ms(start), ms(end), role))
            if owner == 1:
                during_jobs = [(audio["chosen"], min(audio["end"], motion["chosen"]), "asc"),
                               (motion["chosen"], motion["end"], "har"),
                               (motion["end"], audio["end"], "asc")]
                for lo, hi, job in during_jobs:
                    a, b = max(start, lo), min(end, hi)
                    if a < b:
                        spans.append((ms(a), ms(b), job))

        release, chosen, completed = map(ms, (motion["irq"], motion["chosen"], audio["end"]))
        wait = (motion["chosen"]-motion["irq"])/1000
        waits.append(wait)
        ends.append(completed)
        note(ax, 0, y+.59, title, bold=True)
        lane(ax, y, "CPU 在执行")
        bars(ax, spans, y)
        note(ax, 8, y, "声学占用共享线程", color="white", ha="center", bold=True)
        note(ax, (chosen+ms(motion["end"]))/2, y, "动作", color="white", ha="center", bold=True)
        if mode == 18:
            note(ax, 27, y, "继续声学", color="white", ha="center", bold=True)

        ax.vlines(completed, y+.22, y+.45, color=COLORS["asc"], lw=1.15)
        note(ax, completed, y+.57, f"声学完成 {completed:.3f}", ha="center",
             color=COLORS["asc"])
        wait_y = y-.61
        label(ax, -.018, wait_y, "动作等待", transform=ax.get_yaxis_transform(),
              ha="right", size=10, color=WAIT_INK)
        ax.broken_barh([(release, wait)], (wait_y-.16, .32),
                       facecolors=WAIT, edgecolors=WAIT_INK, linewidth=.8, zorder=3)
        ax.plot(chosen, wait_y, marker="D", ms=4.5, color=WAIT_INK, zorder=4)
        if mode == 15:
            note(ax, (release+chosen)/2, wait_y, f"等待 {wait:.3f} ms",
                 bold=True, ha="center", color=WAIT_INK)
            note(ax, chosen+.38, wait_y, f"{chosen:.3f} 派发", color=WAIT_INK)
        else:
            note(ax, chosen+.38, wait_y, f"{chosen:.3f} 派发 · 等待 {wait:.3f} ms",
                 color=WAIT_INK, bold=True)
        ax.vlines(release, wait_y-.18, y+.39, color=WAIT_INK, linestyle="--", lw=1, zorder=4)
    note(ax, release, 4.13, f"动作释放 {release:.3f} ms", ha="center",
         color=WAIT_INK, bold=True)
    ax.axhline(1.965, color="#dde5ea", lw=.75)
    legend(fig, "串口上报", irq=True)
    summary_box(fig)
    label(fig, .062, .114,
          f"提前派发后，动作少等 {waits[0]-waits[1]:.3f} ms，声学晚完成 {ends[1]-ends[0]:.3f} ms",
          size=12, bold=True)
    label(fig, .045, .038, "各取第 1 次实板复位，两个策略各有 3 次复位。等待从 TIM2 释放记到共享线程选中该任务。",
          size=9, color=SECONDARY)
    return fig


def esp_spans(record, core):
    edges = record["edges"][str(core)]
    return [(start, end, ESP_ROLES[role])
            for (start, role), (end, _) in zip(edges, edges[1:] + [[record["end"], 0]])]


def draw_esp32(root, source):
    folder = root / "runs/esp32-mixed-tinyml-espnn-v1"
    expected = {Path(path).name: digest for digest, path in
                (line.split(maxsplit=1) for line in (folder / "replay-expected.sha256").read_text().splitlines())}
    for name in ("timeline-input.json", "summary.json"):
        if source.sha(folder / name) != expected[name]:
            raise ValueError(f"ESP32 replay digest mismatch: {name}")
    recordings = source.read(folder / "timeline-input.json")
    stats = source.read(folder / "summary.json")
    one, two = [recordings[mode]["2"] for mode in ("one", "two")]
    one_cpu = esp_spans(one, 0)
    two_cpu0, two_cpu1 = esp_spans(two, 0), esp_spans(two, 1)
    motion_release = next(job["ready_us"] for job in one["jobs"] if job["model"] == "har")
    pause = max(b for a, b, owner in one_cpu if owner == "asc" and b <= motion_release)
    resume = min(a for a, b, owner in one_cpu if owner == "asc" and a >= motion_release)
    overlaps = [(max(a, c), min(b, d)) for a, b, owner in two_cpu0 if owner == "asc"
                for c, d, motion in two_cpu1 if motion == "har" and max(a, c) < min(b, d)]
    if not overlaps:
        raise ValueError("The dual-core trace contains no overlapping model ownership")
    parallel = sum(b-a for a, b in overlaps)/1000
    fig, ax = timeline("ESP32 双核让两路推理重叠，UDP 仍在 Core 0",
                       "ESP-IDF FreeRTOS + ESP-NN · 双模型与突发 UDP · 同一板与输入",
                       (12, 43), (.25, 4.44), range(12, 43, 4),
                       "距负载启动的时间（ms，截取 12–43 ms）")

    for name, y, spans in (("Core 0", 3.32, one_cpu),
                           ("Core 0", 1.63, two_cpu0), ("Core 1", .73, two_cpu1)):
        lane(ax, y, name)
        bars(ax, [(a/1000, b/1000, owner) for a, b, owner in spans if a<43000 and b>12000], y)
    note(ax, 12, 3.91, "单核 · 动作抢占声学", bold=True)
    note(ax, 12, 2.19, "双核 · 动作移到 Core 1", bold=True)
    note(ax, 19.9, 3.32, "动作", color="white", ha="center", bold=True)
    note(ax, 34.5, 3.32, "继续声学", color="white", ha="center", bold=True)
    note(ax, 19.9, 1.63, "声学", color="white", ha="center", bold=True)
    note(ax, 19.9, .73, "动作", color="white", ha="center", bold=True)
    ax.axhline(2.39, color="#dde5ea", linewidth=.75)

    bracket(ax, pause/1000, resume/1000, 2.68, f"声学暂停 {(resume-pause)/1000:.3f} ms")
    for a, b in overlaps:
        ax.fill_betweenx([.95, 1.41], a/1000, b/1000, color="#dceeea", lw=0)
    note(ax, (overlaps[0][0]+overlaps[-1][1])/2000, 1.18, f"同时占核 {parallel:.3f} ms",
         color=COLORS["io"], ha="center", bold=True)
    udp_second = sorted({packet["ready_us"] for packet in two["udp"]})[1]/1000
    ax.vlines(udp_second, .99, 4.06, color=COLORS["io"], linestyle="--", lw=.9, zorder=2)
    note(ax, udp_second, 4.24, "约 24 ms 投递 4 个 UDP 请求", color=COLORS["io"],
         ha="center", bold=True)
    legend(fig, "UDP 收发")
    summary_box(fig)
    label(fig, .061, .135, "5 次复位的中位响应时间（单核 → 双核）", size=9, color=SECONDARY)
    measures = ((.061, "声学", lambda r: r["jobs"][0]["response_us"], 3),
                (.36, "动作", lambda r: r["jobs"][1]["response_us"], 3),
                (.64, "UDP 往返", lambda r: r["udp_median_us"], 2))
    for x, caption, measure, digits in measures:
        old, new = (measure(stats[mode]["2"])/1000 for mode in ("one", "two"))
        label(fig, x, .098, f"{caption}  {old:.{digits}f} → {new:.{digits}f} ms",
              size=11.5, bold=True)
    label(fig, .045, .038,
          "时间线取各自第 1 次实板复位，按线程切换记录标示占核。UDP 为板内回环。",
          size=9, color=SECONDARY)
    return fig


def save_vector_pdf(fig, output):
    # Matplotlib 3.3's PDF backend cannot embed the installed OpenType CJK fonts.
    svg = BytesIO()
    with matplotlib.rc_context({"svg.fonttype": "none"}):
        fig.savefig(svg, format="svg")
    handle = Rsvg.Handle.new_from_data(svg.getvalue())
    handle.set_dpi(72)
    surface = cairo.PDFSurface(str(output), *(fig.get_size_inches()*72))
    if not handle.render_cairo(cairo.Context(surface)):
        raise RuntimeError(f"Failed to export {output}")
    surface.finish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    sys.path[:0] = [str(args.archive / "tools" / name)
                    for name in ("f4-rtthread-v1", "f4-information-v1")]
    import plot_wait_timeline as source

    args.output.mkdir(parents=True, exist_ok=True)
    pages = ((draw_stm32, "stm32-os-engine-timelines",
              "f4-cross-results-rtthread/stm32-os-engine-timelines.pdf"),
             (draw_esp32, "esp32-core-timelines",
              "runs/esp32-mixed-tinyml-espnn-v1/esp32-backend-core-timelines.pdf"))
    for draw, name, archived_detail in pages:
        prefix = args.output / name
        front = args.output / f"{name}-diagnosis.pdf"
        fig = draw(args.archive, source)
        save_vector_pdf(fig, front)
        plt.close(fig)
        run(["pdfunite", str(front), str(args.archive / archived_detail),
             str(prefix.with_suffix(".pdf"))], check=True)
        run(["pdftoppm", "-f", "1", "-l", "1", "-r", "125", "-png", "-singlefile",
             str(front), str(args.output / f"{name}-diagnosis")], check=True)


if __name__ == "__main__":
    main()
