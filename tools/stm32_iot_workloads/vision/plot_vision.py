"""Draw the validated vision results on leon."""

import argparse
import json
import math
from pathlib import Path
from subprocess import run

from matplotlib import patches

from plot_scheduling_diagnosis import COLORS, SECONDARY, bars, label, lane, note, plt, save_vector_pdf
from plot_scheduling_expanded import axes_legend, axis, page, table


def read(path):
    return json.loads(path.read_text())


def draw(target, title, subtitle, lines, series, rows, widths, columns, footnote):
    fig = page(title, subtitle)
    table(fig, columns, rows, widths, [.05,.60,.9,.21])
    label(fig,.05,.525,lines,size=11,bold=True)
    last_us = max(job["end_us"] for _,entry in series for job in entry["jobs"])
    last_us = max(last_us, *(row[-1] for _,entry in series for row in entry["frames"]))
    max_ms = math.ceil(last_us / 20000) * 20 + 5
    ax = axis(fig,max_ms,[.155,.17,.795,.30])
    lane_step = 1.12
    ax.set_ylim(0, len(series)*lane_step + .14)
    ax.set_xlabel("距本轮开始的时间（ms）",fontproperties=ax.xaxis.label.get_fontproperties(),color=SECONDARY)
    for index, (system, entry) in enumerate(series):
        y = .62 + (len(series)-1-index)*lane_step
        lane(ax,y,system)
        switches = entry["edges"]
        last = max(switches[-1][0],*(j["end_us"] for j in entry["jobs"]),
                   *(r[-1] for r in entry["frames"]))
        roles = {0:"asc",1:"har",2:"io"}
        spans = [(a/1000,b/1000,roles.get(role,"other"))
                 for (a,role),(b,_) in zip(switches, switches[1:]+[[last,5]])]
        bars(ax,spans,y)
        for idx,job in enumerate(entry["jobs"]):
            ink = COLORS["asc" if idx == 0 else "har"]
            where = job["end_us"]/1000
            ax.plot(where,y-.28,marker="D",color=ink,ms=4,clip_on=True)
            note(ax,where-.4,y-.43,f"{where:.1f} ms",ha="right",color=ink)
    has_second = any(len(entry["jobs"]) == 2 for _,entry in series)
    names = [("asc","图像识别 A")]
    if has_second:
        names.append(("har","图像识别 B"))
    names += [("io","串口上报"),("other","其余线程")]
    axes_legend(fig,patches,names)
    label(fig,.045,.028,footnote,size=9,color=SECONDARY)
    save_vector_pdf(fig,target)
    plt.close(fig)


def stm32(base,target,meldrt=None):
    root = base/"runs/f4-vision-v1"
    result = read(root/"summary.json")
    timeline = read(root/"timeline-input.json")
    types = (("FreeRTOS","freertos"),("RTX5","rtx5"))
    rows, series = [], []
    for name,kernel in types:
        single,with_uart = (result[kernel][str(mode)] for mode in (0,1))
        rows.append((name, f"{single['median_us']/1000:.3f}",f"{with_uart['median_us']/1000:.3f}",
                     f"{with_uart['uart_frames']-with_uart['uart_late']}/{with_uart['uart_frames']}"))
        rep = timeline[kernel]
        series.append((name,dict(jobs=[rep],edges=rep["edges"],frames=rep["frames"])))
    if meldrt:
        vision = meldrt/"runs/vision"
        solo, mixed = read(vision/"summary.json")
        rows.append(("MeldRT", f"{solo['median_response_us']/1000:.3f}",
                     f"{mixed['median_response_us']/1000:.3f}", f"{mixed['uart_on_time']}/{mixed['uart_frames']}"))
        rep = read(vision/"r1-uart-2/verified.json")
        series.append(("MeldRT", dict(jobs=[rep], edges=rep["edges"], frames=rep["frames"])))
    draw(target,"STM32F407 · NNoM 视觉识别与串口",
         "同一块板及同一模型。每种负载在两张图像上各复位三次，延迟取中位数。",
         "视觉与 50 Hz 上报 · 预先选定的第 1 次复位",series,rows,
         [.22,.24,.27,.27],["系统","单次识别（ms）","与上报共跑（ms）","串口发送按时"],
         "TIM2 在 4 ms 释放识别任务。菱形标出模型返回，UART 按板端发送完成判定。")


def esp32(base,target,meldrt=None):
    rows, series = [], []
    sources = [(name,base/"runs"/f"esp32-vision-{kernel}-v1")
               for name,kernel in (("FreeRTOS","freertos"),("Zephyr","zephyr"))]
    if meldrt:
        sources.append(("MeldRT",meldrt))
    for name,root in sources:
        result = read(root/"summary.json")
        solo, one, two = (result[str(mode)] for mode in range(3))
        formats = [f"{case['response_us'][0]/1000:.3f}" for case in (solo,one)]
        formats += [f"{two['response_us'][0]/1000:.3f} · {two['response_us'][1]/1000:.3f}"]
        frames = one["uart_frames"] + two["uart_frames"]
        late = one["uart_late"] + two["uart_late"]
        rows.append((name,*formats,f"{frames-late}/{frames}"))
        series.append((name,read(root/"timeline-input.json")[2]))
    draw(target,"ESP32 · 两个视觉实例与串口",
         "同一块 ESP32 启用一个核。每种固件三次复位，表中延迟为释放至预测返回的中位数。",
         "双识别与 50 Hz 上报 · B 优先于 A · 第 1 次复位",series,rows,
         [.15,.19,.23,.24,.19],
         ["系统","单次识别（ms）","与上报共跑（ms）","双识别 A · B（ms）","串口发送按时"],
         "菱形标出模型返回，UART 统计板端发送时限并核对 leon 收到的载荷。")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("base",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--meldrt-stm32",type=Path,help="STM32 release archive")
    p.add_argument("--meldrt-esp32",type=Path,help="Validated ESP32 MeldRT run directory")
    args = p.parse_args()
    args.output.mkdir(exist_ok=True)
    pages = [args.output/name for name in ("vision-stm32.pdf","vision-esp32.pdf")]
    stm32(args.base,pages[0],args.meldrt_stm32)
    esp32(args.base,pages[1],args.meldrt_esp32)
    run(["pdfunite", *(str(page) for page in pages),str(args.output/"same-board-tinyml-expansion.pdf")],check=True)
