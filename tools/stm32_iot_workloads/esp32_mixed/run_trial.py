"""Acquire and replay matched unicore/SMP ESP32 runs on leon."""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import statistics
import sys

from report_cross import compare_output
from report_windows import sha, read
from scheduler_trial import reference_data, require

PILOT = Path("/home/leon/esp32-pilot")
sys.path.insert(0, str(PILOT/"audit-workspace/tools"))
from run_esp32_followup import Board, read_raw_capture, verified

BUILDS = ("one", "two")
PARTS = {"application.bin":"tinyml_coexistence.bin", "bootloader.bin":"bootloader/bootloader.bin",
         "partitions.bin":"partition_table/partition-table.bin"}
WORKLOADS = ((1,1), (2,1), (2,4))
RESETS = 5


def save(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")


def stage(base, esp_nn):
    work=base/"build/esp32-mixed-tinyml-v1"
    hashes={}
    for n in BUILDS:
        variant=n+("-nn" if esp_nn else "")
        compiled=work/variant
        config=(work/("sdkconfig."+variant)).read_text()
        require(("CONFIG_FREERTOS_UNICORE=y" in config)==(n=="one"),"Wrong processor configuration")
        for setting in ("CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ=240","CONFIG_FREERTOS_HZ=1000",
                        "CONFIG_LWIP_TCPIP_TASK_AFFINITY_CPU0=y","CONFIG_LWIP_NETIF_LOOPBACK=y"):
            require(setting in config,"Unexpected setting "+setting)
        symbols=(compiled/"tinyml_coexistence.map").read_text()
        require("tinyml_switch" in symbols,"Missing native switch observer")
        require(("esp_nn_conv_s8" in symbols)==esp_nn,"Image does not link the registered convolution backend")
        target=compiled/"images"
        target.mkdir(exist_ok=True)
        hashes[n]={}
        for name,rel in PARTS.items():
            path=target/name
            source=compiled/rel
            if not path.exists(): path.symlink_to(source)
            require(path.resolve()==source and source.is_file(),"Unexpected image path")
            hashes[n][name]=sha(path)
    app=work/"esp32_mixed"
    for name in ("har","asc"):
        f=name+".tflite"
        require(sha(app/"main"/f)==sha(base/"build/f4-cross-v1/tflm-runtime"/f),"Model bytes changed")
    require(sha(app/"main/window_inputs.h")==sha(base/"build/f4-recorded-v1/window_inputs.h"),"Tensor input differs")
    return work,hashes


def decode(raw, cores, gold, inputs, *, serial_peer=False, workloads=WORKLOADS, input_pairs=None):
    result={}
    current=None
    done=False
    for line in raw.decode(errors="replace").splitlines():
        fields=line.split()
        if len(fields)<2 or fields[0]!="TINY": continue
        kind=fields[1]
        if kind=="DONE":
            done=True
            continue
        require(not done and kind!="FAIL","Firmware failed")
        values=list(map(int,fields[2:]))
        if kind=="CASE":
            ident,count,jobs,burst,end=values
            require(current is None and ident not in result and 0<=ident<len(workloads)
                    and count==cores and (jobs,burst)==workloads[ident],"Workload identity")
            current=ident
            result[ident]={"end":end,"jobs":[],"udp":[],"cores":{},"edges":{}}
            continue
        require(current is not None,"Event outside a measured case")
        case=result[current]
        if kind=="MODEL":
            i,post,dispatch,start,end,ok,witness=values[:7]
            require(i==len(case["jobs"]) and i<workloads[current][0],"Unexpected model")
            index=input_pairs[current][i] if input_pairs is not None else i
            j=inputs["segments"][1]["jobs"][index]
            model,source=j["model"],j["source_id"]
            error,same,accepted=compare_output(model,values[7:],gold[model,source])
            require(0<=post<=dispatch<=start<end<=case["end"] and ok==1 and j["fnv"]==witness and same and accepted,
                    "Failed model timing, input or result")
            case["jobs"].append(dict(model=model,source=source,ready_us=post,start_thread_us=dispatch,
                                     start_model_us=start,end_us=end,max_output_error=error))
        elif kind==("SERIAL" if serial_peer else "UDP"):
            index,post,start,received,end=values
            batch=index//workloads[current][1]
            if serial_peer:
                require(received==0 and 0<=post<=start<=case["end"] and
                        (end==0 or start<=end<=case["end"]),"Serial round trip order")
            else:
                require(0<=post<=start<=received<=end<=case["end"],"Loopback UDP order")
            require(index==len(case["udp"]),"UDP sequence")
            require(abs(post-(4+batch*20)*1000)<1600,"Incorrect release phase")
            case["udp"].append(dict(seq=index,ready_us=post,start_us=start,server_us=received,end_us=end))
        elif kind=="CORE":
            core,count,lost=values
            require(0<=core<cores and str(core) not in case["cores"] and lost==0,"Missing or overflowing switch trace")
            case["cores"][str(core)]=count
            case["edges"][str(core)]=[]
        elif kind=="SW":
            core,ts,role=values
            case["edges"][str(core)].append((ts,role))
        elif kind=="END":
            require(values==[current],"Bad case end")
            current=None
        else:
            raise ValueError("Unknown record: "+line)
    require(done and current is None and set(result)==set(range(len(workloads))),"Incomplete serial capture")
    for i,case in result.items():
        jobs,burst=workloads[i]
        require(len(case["jobs"])==jobs and len(case["udp"])==5*burst and len(case["cores"])==cores,
                "Missing job, network completion or core")
        for core,edges in case["edges"].items():
            require(len(edges)==case["cores"][core] and all(0<=t<=case["end"]+1000 and 0<=r<=5 for t,r in edges)
                    and all(a[0]<=b[0] for a,b in zip(edges,edges[1:])),"Native trace count/order")
        for j,job in enumerate(case["jobs"]):
            core="0" if j==0 else str(cores-1)
            switched=[role for t,role in case["edges"][core] if t<=job["start_thread_us"]]
            require(switched and switched[-1]==j+1,"Model dispatch does not have the registered core owner")
        require(all(any(role==r for _,role in case["edges"]["0"]) for r in ((3,5) if serial_peer else (3,4,5))),
                "Missing I/O or release thread switches")
    return result


def summarize(checked):
    rows={}
    for n,boots in checked.items():
        rows[n]={}
        for i in range(len(WORKLOADS)):
            cases=[boot[i] for boot in boots]
            jobs=[{"model":cases[0]["jobs"][j]["model"],
                   "response_us":statistics.median(c["jobs"][j]["end_us"]-c["jobs"][j]["ready_us"] for c in cases),
                   "dispatch_wait_us":statistics.median(c["jobs"][j]["start_thread_us"]-c["jobs"][j]["ready_us"] for c in cases)}
                  for j in range(WORKLOADS[i][0])]
            tx=[p["end_us"]-p["ready_us"] for c in cases for p in c["udp"]]
            rows[n][str(i)]={"jobs":jobs,"udp_median_us":statistics.median(tx),"udp_max_us":max(tx),
                             "udp_late_20ms":sum(dt>20000 for dt in tx),"udp_total":len(tx)}
    return rows


def collect(base,root,port,mac,esp_nn,reuse):
    work,images=stage(base,esp_nn)
    registration=dict(board_mac=mac,protocol="Fixed-priority FreeRTOS, frozen motion and audio tensors, localhost UDP",
                      resets_per_image=RESETS,order=["one","two"],sdk="ESP-IDF 5.2.5",tflite_micro="Espressif 1.3.3",
                      esp_nn=esp_nn,
                      flash_images=images,component_lock_sha256=sha(work/"esp32_mixed/dependencies.lock"))
    save(root/"registration.json",registration)
    board=Board(PILOT,root,mac,port)
    with (PILOT/"tm-sync-power.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        identity=board.command(board.base+["flash_id"],root/"flash-id.log")
        require("Detected flash size: 4MB" in identity,"Existing loader expects 4 MiB Flash")
        if reuse:
            require(PILOT in reuse.parents and read(reuse/"registration.json")["board_mac"]==mac,
                    "Backup is not associated with this device")
            prior=read(reuse/"restoration.json")
            scope=hashlib.sha256(str(reuse).encode()).hexdigest()[:16]
            board.backup_path=PILOT/"private-backups"/(reuse.name+"-"+scope)/"original-flash.bin"
            board.backup_sha=sha(board.backup_path)
            require(prior["verified"] and board.backup_path.stat().st_size==0x400000
                    and board.backup_sha==prior["original_flash_sha256"],"Invalid archived backup")
            board.identify(root/"identity-before.log")
            save(root/"backup-reuse.json",dict(restoration=prior,source_campaign=reuse.name))
        else:
            board.backup()
        confirmation=board.command(board.base+["verify_flash","0",str(board.backup_path)],root/"original-verify.log")
        require("verify OK (digest matched)" in confirmation,"Full original Flash read did not verify")
        try:
            for n in BUILDS:
                folder=root/n
                folder.mkdir()
                variant=n+("-nn" if esp_nn else "")
                pairs=board.flash(folder,work/variant/"images")
                for reset in range(1,RESETS+1):
                    board.capture(folder,reset,35,stop="TINY DONE",monotonic_clock=True)
                board.verify(pairs,folder/"verify-after.log")
        finally:
            board.restore()
            save(root/"restoration.json",{"original_flash_sha256":board.backup_sha,"verified":True})


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("base",type=Path)
    p.add_argument("root",type=Path)
    p.add_argument("action",choices=("run","replay"))
    p.add_argument("--port",default="/dev/ttyUSB0")
    p.add_argument("--mac")
    p.add_argument("--esp-nn",action="store_true")
    p.add_argument("--reuse-original-from",type=Path)
    a=p.parse_args()
    base,root=a.base.resolve(),a.root.resolve()
    require(PILOT in base.parents and PILOT in root.parents,"Use the persistent leon workspace")
    if a.action=="run":
        require(a.mac is not None,"Explicit verified board identity required")
        root.mkdir()
        collect(base,root,a.port,a.mac,a.esp_nn,
                a.reuse_original_from.resolve() if a.reuse_original_from else None)
    reg=read(root/"registration.json")
    require(read(root/"restoration.json")["verified"],"Missing verified restoration")
    inputs=read(base/"build/f4-recorded-v1/recorded-inputs.json")
    _,gold=reference_data(base,inputs)
    esp_nn=reg.get("esp_nn",False)
    work,hashes=stage(base,esp_nn)
    require(reg["flash_images"]==hashes,"Flash inputs changed since registration")
    result={}
    for cores,n in enumerate(BUILDS,1):
        folder=root/n
        variant=n+("-nn" if esp_nn else "")
        verified(folder,work/variant/"images",reg["board_mac"])
        result[n]=[]
        for i in range(1,RESETS+1):
            read_raw_capture(folder,i)
            result[n].append(decode((folder/f"reset{i}.raw").read_bytes(),cores,gold,inputs))
    figures=summarize(result)
    save(root/"summary.json",figures)
    save(root/"timeline-input.json",{n:result[n][0] for n in result})
    print(json.dumps(figures,indent=2))


if __name__=="__main__":
    main()
