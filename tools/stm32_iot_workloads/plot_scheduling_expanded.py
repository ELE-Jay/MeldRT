"""Draw the expanded, previously unmeasured scheduling conditions on leon."""

import argparse
import sys
from pathlib import Path
from subprocess import run

from plot_scheduling_diagnosis import BOLD, COLORS, REGULAR, SECONDARY, WAIT_INK
from plot_scheduling_diagnosis import bars, esp_spans, label, lane, note, plt, save_vector_pdf
from plot_scheduling_followup import evidence


def page(title, subtitle):
    fig=plt.figure(figsize=(11.7,7.1),facecolor="white")
    label(fig,.045,.939,title,size=22,bold=True)
    label(fig,.045,.883,subtitle,size=10.5,color=SECONDARY)
    return fig


def table(fig, header, rows, widths, box):
    ax=fig.add_axes(box)
    ax.axis("off")
    grid=ax.table(cellText=rows,colLabels=header,colWidths=widths,cellLoc="center",
                  bbox=(0,0,1,1))
    grid.auto_set_font_size(False)
    for (row,col),cell in grid.get_celld().items():
        cell.set_facecolor("#e9f0f5" if row==0 else "#f4f7f9" if row%2 else "white")
        cell.set_edgecolor("white")
        cell.set_text_props(fontproperties=BOLD if row==0 else REGULAR,fontsize=10)


def axis(fig, right, box):
    ax=fig.add_axes(box)
    ax.set(xlim=(0,right),ylim=(0,2.7),yticks=[])
    ax.set_xlabel("相对释放时间（ms）",fontproperties=REGULAR,color=SECONDARY)
    ax.set_axisbelow(True)
    ax.grid(axis="x",color="#ecf0f3")
    for key in ("left","top","right"):
        ax.spines[key].set_visible(False)
    return ax


def axes_legend(fig, source, names):
    handles=[source.Patch(color=COLORS[key],label=caption) for key,caption in names]
    fig.legend(handles=handles,loc="center left",bbox_to_anchor=(.04,.066),ncol=len(handles),
               prop={"fname":REGULAR.get_file(),"size":9.5},frameon=False)


def expanded_stm32(base, source):
    root=base/"runs/f4-gate-expanded-v1"
    result=source.read(root/"summary.json")
    if result["protocol_sha256"]!=source.sha(root/"protocol.json"):
        raise ValueError("Unbound expanded STM32 results")
    names=("tuned-native","app-bit","hidden","bit")
    counts={(r["gap"],r["policy"]):r for r in result["groups"]}
    rows=[]
    for gap in (6000,12000,20000,28000):
        ratings=[counts[gap,name] for name in names]
        rows.append([f"{gap/1000:g} ms"]+[f"{r['joint']}/{r['pairs']}" for r in ratings])
    fig=page("STM32 扩围 · 运行时信息与原生抢占",
             "联合达标要求报告、独立动作与串口全部按时。每格为两种输入各三次复位。")
    table(fig,["动作到达偏移","调好的原生优先级","原生接口加分支信息","检查点隐藏分支","检查点收到分支"],
          rows,[.16,.23,.23,.19,.19],[.05,.57,.9,.24])
    label(fig,.05,.522,"12 ms 相位示例 · 动作和串口同时释放",size=11,bold=True)
    ax=axis(fig,43,[.155,.17,.795,.305])
    phase=root/"gap-12000"
    native=source.read(phase/"native-selection.json")["policy"]
    roles={1:"asc",4:"har",2:"io","irq":"irq"}
    for y,key,name in ((2.10,native,"原生优先级"),(.79,"app-bit","原生加分支信息")):
        rec,raw=evidence(source,phase/f"r1-in2-d38000-{key}")
        report,motion=rec["jobs"][:2]
        origin=report["due"]
        spans=[((a-origin)/1000,(b-origin)/1000,roles.get(owner,"other"))
               for a,b,owner in source.cpu_spans(raw,origin,origin+43000)]
        lane(ax,y,name)
        bars(ax,spans,y)
        due=(motion["due"]-origin+5000)/1000
        done=(motion["end"]-origin)/1000
        ax.vlines(due,y-.32,y+.41,linestyle="--",color=WAIT_INK,lw=1.1)
        ax.plot(done,y-.26,marker="D",color=COLORS["har"],ms=4,clip_on=True)
        align="left" if done<=33 else "right"
        note(ax,done+.25 if align=="left" else done-.25,y-.43,
             f"动作完成 {done:.3f} ms",ha=align,color=COLORS["har"])
    note(ax,17.25,2.56,"动作截止 17 ms",color=WAIT_INK,bold=True)
    axes_legend(fig,source,(("asc","报告线程"),("har","独立动作"),("io","UART"),("irq","已记录中断")))
    label(fig,.045,.028,"报告、独立动作和串口的相对时限分别为 38、5、20 ms。轨迹取输入 27 的第 1 次复位。",
          size=9,color=SECONDARY)
    return fig


def expanded_zephyr(base, source):
    root=base/"runs/f4-zephyr-expanded-v1"
    result=source.read(root/"summary.json")
    if result["protocol_sha256"]!=source.sha(root/"protocol.json"):
        raise ValueError("Unbound expanded Zephyr results")
    groups={(v["case"],v["os"]):v for v in result["groups"]}
    rows=[]
    for tag,name in (("har-window","单模型动作"),("asc-window","单模型声学"),
                     ("history","双模型同时释放"),("tx-history","同时释放并发送 UART")):
        row=[name]
        for os in ("FreeRTOS","Zephyr"):
            for metric in ("asc_median_us","har_median_us"):
                value=groups[tag,os].get(metric)
                row.append("—" if value is None else f"{value/1000:.3f}")
        rows.append(row)
    fig=page("STM32 扩围 · Zephyr 的独立推理与同时释放",
             "同一板与 TFLM＋CMSIS-NN。响应从任务释放计到模型返回，单位为 ms。")
    table(fig,["条件","FreeRTOS 声学","FreeRTOS 动作","Zephyr 声学","Zephyr 动作"],
          rows,[.27,.19,.19,.175,.175],[.05,.57,.9,.24])
    label(fig,.05,.522,"双模型与 50 Hz UART · 第 1 次复位的前 46 ms",size=11,bold=True)
    ax=axis(fig,46,[.155,.17,.795,.305])
    inputs=source.read(base/"build/f4-recorded-v1/recorded-inputs.json")
    stamp=inputs["segments"][0]["focus_us"]
    for y,name,path in ((2.1,"FreeRTOS",base/"runs/f4-cross-v1/freertos-tflm"),(.79,"Zephyr",root)):
        rec,raw=evidence(source,path/"r1-tx-history-0")
        spans=[]
        for a,b,owner in source.cpu_spans(raw,stamp,stamp+46000):
            spans.append(((a-stamp)/1000,(b-stamp)/1000,{2:"io","irq":"irq"}.get(owner,"other")))
            if owner==1:
                for job in rec["jobs"]:
                    lo,hi=max(a,job["chosen"]),min(b,job["end"])
                    if lo<hi:
                        spans.append(((lo-stamp)/1000,(hi-stamp)/1000,job["model"]))
        lane(ax,y,name)
        bars(ax,spans,y)
    axes_legend(fig,source,(("asc","声学推理"),("har","动作推理"),("io","UART"),("irq","已记录中断")))
    label(fig,.045,.028,"每个新负载执行三次独立复位。FreeRTOS 用同一输入的存档；轨迹代码与内存布局有差异。",
          size=9,color=SECONDARY)
    return fig


def expanded_esp32(base,source):
    root=base/"runs/esp32-serial-expanded-v1"
    stats=source.read(root/"summary.json")
    data=source.read(root/"timeline-input.json")
    rows=[]
    for label_name,pretty in (("one-reference","参考算子 · 单核"),("two-reference","参考算子 · 双核"),
                              ("one-espnn","ESP-NN · 单核"),("two-espnn","ESP-NN · 双核")):
        row=[pretty]
        for phase in ((0,2),(1,3)):
            values=[stats[f"{label_name}-{case}"] for case in phase]
            row.append(f"{sum(r['late_or_missing'] for r in values)}/{sum(r['expected'] for r in values)}")
        rows.append(row)
    fig=page("ESP32 扩围 · 每批 2 帧与 3 帧的外接串口",
             "超时或缺失数。每组有两个模型输入对，单核与双核各在两种算子后端上独立复位五次。")
    table(fig,["配置","每批 2 帧","每批 3 帧"],rows,[.42,.29,.29],[.05,.57,.9,.24])
    label(fig,.05,.522,"ESP-NN · 每批 3 帧 · 第二组输入第 1 次复位",size=11,bold=True)
    visible_us=52000
    ax=axis(fig,visible_us/1000,[.155,.17,.795,.305])
    for label_name,lanes in (("one-espnn",((0,2.16,"单核"),)),
                             ("two-espnn",((0,1.31,"双核 Core 0"),(1,.41,"双核 Core 1")))):
        item=data[label_name]["3"]
        for core,y,name in lanes:
            lane(ax,y,name)
            spans=[(a/1000,min(b,visible_us)/1000,role)
                   for a,b,role in esp_spans(item,core) if a<visible_us]
            bars(ax,spans,y)
        y=lanes[0][1]-.32
        first_two_batches=item["udp"][:6]
        for packet in first_two_batches:
            if packet["end_us"] and packet["end_us"]<=visible_us:
                end=packet["end_us"]/1000
                color=COLORS["io"] if packet["end_us"]-packet["ready_us"]<=20000 else WAIT_INK
                ax.hlines(y,packet["start_us"]/1000,end,color=color,lw=1.35)
                ax.plot(end,y,"o",color=color,ms=2.8,clip_on=True)
        for ready in sorted({packet["ready_us"] for packet in first_two_batches}):
            ax.vlines(ready/1000+20,y-.1,lanes[0][1]+.28,
                      color=WAIT_INK,linestyle="--",lw=1.05)
    note(ax,24.3,2.57,"首批截止",color=WAIT_INK,bold=True)
    note(ax,44.3,2.57,"第二批截止",color=WAIT_INK,bold=True)
    axes_legend(fig,source,(("asc","声学推理"),("har","动作推理"),("io","串口线程")))
    label(fig,.045,.028,"每 20 ms 发布一批，每帧 16 B。圆点标出前两批的有效回显，棕色表示迟到。",size=9,color=SECONDARY)
    return fig


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    parser.add_argument("target",type=Path)
    args=parser.parse_args()
    base=args.base.resolve()
    sys.path[:0]=[str(base/"tools"/n) for n in ("f4-rtthread-v1","f4-information-v1")]
    import plot_wait_timeline as source

    target=args.target
    target.mkdir(exist_ok=True)
    prior=base/"discussion-scheduling-followup-v1"
    for name,drawers in (("stm32-os-engine-timelines",(expanded_stm32,expanded_zephyr)),
                         ("esp32-core-timelines",(expanded_esp32,))):
        pages=[]
        for draw in drawers:
            path=target/(draw.__name__+".pdf")
            fig=draw(base,source)
            save_vector_pdf(fig,path)
            plt.close(fig)
            pages.append(str(path))
        run(["pdfunite",str(prior/(name+".pdf")),*pages,str(target/(name+".pdf"))],check=True)


if __name__=="__main__":
    main()
