"""Render the newly verified scheduling contrasts alongside the existing plots."""

import argparse
import sys
from pathlib import Path
from subprocess import run

from plot_scheduling_diagnosis import (
    COLORS, REGULAR, SECONDARY, WAIT_INK, bars, esp_spans, label, lane, legend, note,
    plt, save_vector_pdf, summary_box, timeline,
)


def evidence(source, folder):
    record = source.read(folder/"verified.json")
    capture = folder/record["capture"]
    if source.sha(capture) != record["capture_sha256"]:
        raise ValueError("Trace digest differs: "+str(folder))
    return record, capture.read_bytes()


def deadline_page(base, source):
    root = base/"runs/f4-joint-deadline-v1"
    result = source.read(root/"summary.json")
    if source.sha(root/"protocol.json") != result["protocol_sha256"]:
        raise ValueError("Joint deadline trial does not match the frozen protocol")
    paired = result["paired"]
    chosen = source.read(root/"gap-8000/selection.json")["chosen"]
    fig, ax = timeline("STM32 原生抢占及时，检查点方案错过动作时限",
                       "FreeRTOS + X-CUBE-AI · 同一输入与截止时间 · 50 Hz 串口上报",
                       (0, 42), (.1, 4.02), range(0, 41, 4), "距报告释放的时间（ms）")
    for y, policy, heading in ((2.96, chosen, "调好的原生优先级"),
                               (1.07, "bit", "检查点方案收到运行时标志")):
        folder = root/"gap-8000"/f"r1-in2-d41000-{policy}"
        record, raw = evidence(source, folder)
        audio, motion = record["jobs"][:2]
        origin = audio["due"]
        roles = {1: "asc", 4: "har", 2: "io", "irq": "irq"}
        spans = [((a-origin)/1000, (b-origin)/1000, roles.get(owner,"other"))
                 for a,b,owner in source.cpu_spans(raw,origin,origin+42000)]
        note(ax, 0, y+.57, heading, bold=True)
        lane(ax,y,"CPU 在执行")
        bars(ax,spans,y)
        finish = (motion["end"]-origin)/1000
        deadline = (motion["due"]-origin+5000)/1000
        release = deadline-5
        ax.vlines(release,y-.42,y+.31,color=SECONDARY,linestyle="--",lw=.9,zorder=4)
        ax.vlines(deadline,y-.54,y+.42,color=WAIT_INK,linestyle="--",lw=1.2,zorder=4)
        ax.plot(finish,y-.39,marker="D",ms=4.5,color=COLORS["har"],zorder=5)
        note(ax,finish+.28,y-.39,f"动作完成 {finish:.3f} ms",color=COLORS["har"],bold=True)
        if y>2:
            note(ax,release-.05,y+.82,"动作释放",ha="right",color=SECONDARY)
            note(ax,deadline+.12,y+.82,f"动作截止 {deadline:.3f} ms",color=WAIT_INK,bold=True)
        else:
            checkpoint=next(d["at"] for d in record["decisions"] if d["audio"]==audio["source_id"])
            at=(checkpoint-origin)/1000
            ax.vlines(at,y+.22,y+.45,color=COLORS["asc"],lw=1.2)
            note(ax,at+.22,y+.51,f"首次处理就绪动作的检查点 {at:.3f} ms",
                 color=COLORS["asc"],bold=True)
    ax.axhline(2.06,color="#dfe6eb",lw=.8)
    handles=[source.Patch(color=COLORS[key],label=caption) for key,caption in
             (("asc","报告线程"),("har","独立动作推理"),("io","串口上报"),
              ("irq","记录到的中断"),("other","其他或空闲"))]
    fig.legend(handles=handles,loc="center left",bbox_to_anchor=(.038,.205),ncol=len(handles),
               frameon=False,prop={"fname":REGULAR.get_file(),"size":9.5})
    summary_box(fig)
    stats="　　 ".join(f"{name} {sum(r[key] for r in paired)}/{len(paired)}" for key,name in
                      (("native","原生"),("hidden","隐藏标志"),("bit","传入标志")))
    label(fig,.061,.114,f"报告、独立动作、串口全部按时    {stats}",size=11.5,bold=True)
    label(fig,.045,.038,"图示取 8 ms 相位第 1 次复位。统计另含 24 ms 相位，两种输入各复位 3 次。",
          size=9,color=SECONDARY)
    return fig


def zephyr_page(base, source):
    root = base/"runs/f4-zephyr-tflm-v1"
    stats = source.read(root/"summary.json")
    if source.sha(root/"protocol.json") != stats["protocol_sha256"]:
        raise ValueError("Unbound Zephyr replay")
    fig, axes = plt.subplots(2,2,figsize=(11.7,7.25),sharex=True)
    for row,(system,run_root) in enumerate((
            ("FreeRTOS",base/"runs/f4-cross-v1/freertos-tflm"),("Zephyr",root))):
        for col,phase in enumerate(("history","tx-history")):
            rec,raw=evidence(source,run_root/f"r1-{phase}-1")
            mode="With 50 Hz UART" if col else "Inference only"
            source.draw_run(axes[row,col],rec,raw,right_ms=50,title=f"{system} · {mode}",
                            show_tx=bool(col))
    for ax in axes[-1]:
        ax.set_xlabel("Time from audio release (ms)")
    fig.subplots_adjust(left=.105,right=.975,top=.82,bottom=.205,wspace=.42,hspace=.54)
    label(fig,.045,.936,"STM32 同板对照 · FreeRTOS 与 Zephyr",size=22,bold=True)
    label(fig,.045,.874,"同一 TFLM＋CMSIS-NN 模型与输入 · 同一发布顺序 · 168 MHz 单核",
          color=SECONDARY)
    handles=[source.Patch(color=source.COLORS[key],label=caption) for key,caption in
             (("asc","Audio"),("har","Motion"),("tx","UART"),("worker","Shared worker"),
              ("pending","Waiting"),("irq","Observed IRQ"),("other","Other"))]
    fig.legend(handles=handles,ncol=7,loc="lower center",bbox_to_anchor=(.52,.079),frameon=False,fontsize=9)
    label(fig,.045,.036,"每幅图取第 1 次实板复位。FreeRTOS 回放已有记录。浅黄显示模型发布后等待派发。",
          size=9,color=SECONDARY)
    return fig


def serial_page(base, source):
    root = base/"runs/esp32-serial-peer-v1"
    stat = source.read(root/"summary.json")
    records = source.read(root/"timeline-input.json")
    fig,ax=timeline("ESP32 推理与外部串口同时运行",
                    "ESP-NN · 同一块 ESP32 单核与双核 · leon 校验并回显 16 B 帧",
                    (0,46),(.25,4.45),range(0,45,4),"距负载启动的时间（ms）")
    for mode,title,heading,lanes in (
            ("one","单核",3.97,((0,3.42),)),("two","双核",2.23,((0,1.66),(1,.83)))):
        data=records[mode]["2"]
        note(ax,0,heading,title,bold=True)
        for core,y in lanes:
            lane(ax,y,f"Core {core}")
            bars(ax,[(a/1000,b/1000,owner) for a,b,owner in esp_spans(data,core) if a<46000],y)
        serial_y=lanes[0][1]-.43
        for p in data["udp"]:
            if p["ready_us"]<46000 and p["end_us"]:
                left,right=p["start_us"]/1000,p["end_us"]/1000
                color=WAIT_INK if p["end_us"]-p["ready_us"]>20000 else COLORS["io"]
                ax.hlines(serial_y,left,right,color=color,lw=1.4)
                ax.plot(right,serial_y,"o",color=color,ms=3.2,clip_on=True)
        note(ax,8,lanes[0][1],"声学",ha="center",color="white",bold=True)
        note(ax,21,lanes[-1][1],"动作",ha="center",color="white",bold=True)
        deadline=data["udp"][0]["ready_us"]/1000+20
        ax.vlines(deadline,serial_y-.12,lanes[0][1]+.35,color=WAIT_INK,ls="--",lw=1,zorder=4)
        if mode=="one":
            note(ax,deadline,4.13,"首批截止",ha="center",color=WAIT_INK,bold=True)
            fourth=data["udp"][3]
            finish=fourth["end_us"]/1000
            if finish:
                note(ax,finish,serial_y-.2,f"第 4 帧 {finish:.2f} ms 返回",
                     ha="center",color=WAIT_INK,bold=True)
    ax.axhline(2.51,color="#dfe6eb",lw=.8)
    legend(fig,"串口线程")
    summary_box(fig)
    for x,mode,title in ((.061,"one","单核"),(.53,"two","双核")):
        row=stat[f"{mode}-2"]
        median_ms=row["rtt_median_us"]
        timing=f"中位响应 {median_ms/1000:.3f} ms" if median_ms is not None else "未取得有效往返"
        outcome="超过 20 ms" if row["expected"]==row["correct_echoes"] else "超时或缺失"
        label(fig,x,.112,f"{title}  {timing}，{row['late_or_missing']}/{row['expected']} {outcome}",
              size=11,bold=True)
    label(fig,.045,.038,"双模型与突发串口。线段从提交到收到回显，棕色表示超过该批时限。时间线取第 1 次复位。",
          size=9,color=SECONDARY)
    return fig


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive",type=Path)
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    base,out=args.archive,args.output
    sys.path[:0]=[str(base/"tools"/n) for n in ("f4-rtthread-v1","f4-information-v1")]
    import plot_wait_timeline as source

    out.mkdir(parents=True,exist_ok=True)
    for name, stages in (("stm32-os-engine-timelines",
                          (("f4-joint-deadline-v1",deadline_page),("f4-zephyr-tflm-v1",zephyr_page))),
                         ("esp32-core-timelines",(("esp32-serial-peer-v1",serial_page),))):
        pages=[]
        for tag,draw in stages:
            if not (base/"runs"/tag/"summary.json").is_file():
                continue
            page=out/(tag+".pdf")
            fig=draw(base,source)
            save_vector_pdf(fig,page)
            plt.close(fig)
            pages.append(page)
        if pages:
            old=base/"discussion-scheduling-diagnosis-v1"/(name+".pdf")
            run(["pdfunite",*map(str,pages),str(old),str(out/(name+".pdf"))],check=True)
            run(["pdftoppm","-r","125","-png","-singlefile",str(pages[0]),
                 str(out/(name+"-diagnosis"))],check=True)


if __name__=="__main__":
    main()
