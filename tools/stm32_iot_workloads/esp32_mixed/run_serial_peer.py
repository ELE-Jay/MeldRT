"""Run the ESP32 TinyML workload with a real USB–UART peer on leon."""

import argparse
import fcntl
import hashlib
from pathlib import Path
from statistics import median
import time

import serial

from run_trial import PARTS, PILOT, WORKLOADS, Board, decode, read, reference_data, require, save, sha
from run_esp32_followup import verified


MARKER = b"\xa5\x5a"
FRAME = 16
RESETS = (1, 2, 3)
EXPANDED_WORKLOADS = ((2,2), (2,3), (2,2), (2,3))
EXPANDED_PAIRS = ((0,1), (0,1), (3,2), (3,2))
EXPANDED_IMAGES = {"one-reference": (1,False), "two-reference": (2,False),
                   "one-espnn": (1,True), "two-espnn": (2,True)}


def records(buffer):
    while buffer:
        if buffer.startswith(MARKER):
            if len(buffer) < FRAME:
                return
            item = bytes(buffer[:FRAME])
            del buffer[:FRAME]
            yield True, item
            continue
        marker, newline = buffer.find(MARKER), buffer.find(b"\n")
        if marker < 0 and newline < 0:
            return
        end = marker if marker >= 0 and (newline < 0 or marker < newline) else newline+1
        item = bytes(buffer[:end])
        del buffer[:end]
        yield False, item


def frame_key(packet, workloads=WORKLOADS):
    case, seq = packet[2:4]
    require(case < len(workloads) and seq < 5*workloads[case][1] and
            packet[4:] == bytes((17*seq+13*i)&255 for i in range(4, FRAME)), "Malformed serial frame")
    return case, seq


def capture(folder, port_name, workloads=WORKLOADS):
    buffer, echoes, malformed = bytearray(), [], []
    folder.mkdir(exist_ok=False)
    with serial.Serial(port_name, 115200, timeout=.01, write_timeout=1) as port, \
            (folder/"uart.raw").open("xb") as stream:
        port.dtr = False
        port.rts = True
        time.sleep(.25)
        port.rts = False
        stop = time.monotonic()+35
        ready = False
        while time.monotonic() < stop:
            chunk = port.read(port.in_waiting or 1)
            stream.write(chunk)
            buffer.extend(chunk)
            for is_frame, body in records(buffer):
                if is_frame:
                    require(ready, "Data frame preceded the UART handshake")
                    try:
                        case, seq = frame_key(body,workloads)
                    except ValueError:
                        malformed.append(body.hex())
                        continue
                    start = time.monotonic_ns()
                    require(port.write(body) == len(body), "Short serial echo")
                    end = time.monotonic_ns()
                    echoes.append(dict(case=case, seq=seq, frame=body.hex(),
                                       observed_ns=start, echo_written_ns=end))
                elif b"EXT SERIAL_READY" in body:
                    require(not ready and port.write(b"+")==1, "Repeated or failed handshake")
                    ready = True
                elif b"TINY DONE" in body:
                    stream.flush()
                    observation=dict(echoes=echoes,uart_sha256=sha(folder/"uart.raw"))
                    if malformed:
                        observation["malformed"]=malformed
                    save(folder/"peer.json",observation)
                    return
                elif b"TINY FAIL" in body:
                    raise ValueError(body.decode(errors="replace").strip())
    raise TimeoutError(f"Serial workload did not finish: {folder}")


def replay(folder, core_count, gold, inputs, workloads=WORKLOADS, input_pairs=None):
    raw = folder/"uart.raw"
    observer = read(folder/"peer.json")
    require(observer["uart_sha256"]==sha(raw), "Serial transcript digest mismatch")
    entries = list(records(bytearray(raw.read_bytes())))
    valid, malformed = [], []
    for frame, body in entries:
        if frame:
            try:
                frame_key(body,workloads)
            except ValueError:
                malformed.append(body.hex())
            else:
                valid.append(body.hex())
    require(valid == [row["frame"] for row in observer["echoes"]] and
            malformed == observer.get("malformed",[]),"Peer does not match the physical UART frames")
    keys = {frame_key(bytes.fromhex(row["frame"]),workloads) for row in observer["echoes"]}
    require(len(keys)==len(observer["echoes"]), "Repeated serial request")
    cases = decode(b"".join(body for frame, body in entries if not frame),
                   core_count,gold,inputs,serial_peer=True,workloads=workloads,input_pairs=input_pairs)
    for case, item in cases.items():
        require(all((case,p["seq"]) in keys for p in item["udp"] if p["end_us"]),
                "Board completion lacks a verified host echo")
    return cases


def restore_binding(board, parent):
    note = read(parent/"restoration.json")
    origin=parent
    reuse=parent/"backup-reuse.json"
    if reuse.is_file():
        origin=(parent.parent/read(reuse)["source_campaign"]).resolve()
        require(PILOT in origin.parents and read(origin/"registration.json")["board_mac"]==board.mac and
                read(origin/"restoration.json")["original_flash_sha256"]==note["original_flash_sha256"],
                "Reused Flash belongs to different evidence")
    scope = hashlib.sha256(str(origin).encode()).hexdigest()[:16]
    original = PILOT/"private-backups"/(origin.name+"-"+scope)/"original-flash.bin"
    require(note["verified"] and original.stat().st_size==0x400000 and
            sha(original)==note["original_flash_sha256"], "Archived Flash does not verify")
    board.backup_path, board.backup_sha = original, note["original_flash_sha256"]
    board.identify(board.output/"identity-before.log")
    log = board.command(board.base+["verify_flash","0",str(original)],board.output/"original-verify.log")
    require("verify OK (digest matched)" in log,"Board does not contain the archived original")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("action", choices=("run","resume","replay"))
    parser.add_argument("--port", default="/dev/ttyUSB0")
    parser.add_argument("--expanded",action="store_true")
    args = parser.parse_args()
    base = args.base.resolve()
    require(PILOT in base.parents,"Run on leon in the persistent experiment directory")
    name="esp32-serial-expanded-v1" if args.expanded else "esp32-serial-peer-v1"
    root = base/"runs"/name
    build = base/"build"/name
    workloads=EXPANDED_WORKLOADS if args.expanded else WORKLOADS
    input_pairs=EXPANDED_PAIRS if args.expanded else None
    resets=range(1,6) if args.expanded else RESETS
    variants=EXPANDED_IMAGES if args.expanded else {"one":(1,True),"two":(2,True)}
    parent = base/"runs/esp32-mixed-tinyml-espnn-v1"
    inputs = read(base/"build/f4-recorded-v1/recorded-inputs.json")
    _,gold = reference_data(base,inputs)
    mac=read(parent/"registration.json")["board_mac"]
    sources=build/"esp32_mixed/main"
    frozen={
        "window_inputs.h":base/"build/f4-recorded-v1/window_inputs.h",
        **{name+".tflite":base/"build/f4-cross-v1/tflm-runtime"/(name+".tflite")
           for name in ("asc","har")},
    }
    require(all(sha(sources/name)==sha(path) for name,path in frozen.items()),"Model or input differs")
    images={}
    for label,(count,use_espnn) in variants.items():
        config=(build/f"sdkconfig.{label}").read_text()
        require(all(setting in config for setting in ("CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ=240",
                    "CONFIG_FREERTOS_HZ=1000","CONFIG_ESP_CONSOLE_UART_BAUDRATE=115200")) and
                ("CONFIG_FREERTOS_UNICORE=y" in config)==(count==1),"Unexpected ESP32 setting")
        has_espnn="esp_nn_conv_s8" in (build/label/"tinyml_coexistence.map").read_text()
        require(has_espnn==use_espnn,"Incorrect registered inference backend")
        folder=build/label/"images"
        folder.mkdir(exist_ok=True)
        for name,relative in PARTS.items():
            file,source=folder/name,folder.parent/relative
            if not file.exists():
                file.symlink_to(source)
            require(file.resolve()==source and file.is_file(), "Unbound firmware image")
        images[label]={name:sha(folder/name) for name in PARTS}
    plan=dict(images=images,board_mac=mac,baud=115200,bytes_per_frame=FRAME,reset_count=len(resets),
              release_ms=20,communication_deadline_ms=20,
              source_sha256=sha(sources/"mixed.cpp"),input_sha256=sha(sources/"window_inputs.h"),
              peer="leon echoes validated board-originated frames over the physical USB–UART bridge")
    if args.expanded:
        plan.update(workloads=[list(case) for case in workloads],
                    model_pairs=[[inputs["segments"][1]["jobs"][i]["source_id"] for i in pair]
                                 for pair in input_pairs],
                    builds={label:{"cores":count,"esp_nn":use_nn} for label,(count,use_nn) in variants.items()},
                    acquisition_order=list(variants))
    if args.action!="replay":
        root.mkdir(exist_ok=True)
        registration=root/"registration.json"
        pending=list(variants)
        session=root
        if args.action=="resume":
            require(read(registration)==plan and read(root/"restoration.json")["verified"],
                    "The interrupted acquisition must match and have restored the original Flash")
            for label,(count,_) in variants.items():
                path=root/label
                if (path/"verify-after.log").is_file():
                    verified(path,build/label/"images",mac)
                    for reset in resets:
                        replay(path/f"reset{reset}",count,gold,inputs,workloads,input_pairs)
                    pending.remove(label)
                elif path.exists():
                    require(not any(path.glob("reset*/peer.json")),
                            "Resume would replace complete captures from a partially verified image")
            require(pending,"All configurations already have complete records. Use replay.")
            session=root/("continuation-%03d" % (len(list(root.glob("continuation-*")))+1))
            session.mkdir()
        elif registration.is_file():
            require(read(registration)==plan and not any((root/name).exists() for name in images),
                    "Existing acquisition cannot be started over")
        else:
            save(registration,plan)
        board=Board(PILOT,session,mac,args.port)
        with (PILOT/"tm-sync-power.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            restore_binding(board,parent)
            try:
                for label in pending:
                    dest=root/label
                    if dest.exists():
                        dest.rename(session/("interrupted-"+label))
                    dest.mkdir()
                    pairs=board.flash(dest,build/label/"images")
                    for reset in resets:
                        capture(dest/f"reset{reset}",args.port,workloads)
                        print(f"{label}, reset {reset} captured", flush=True)
                    board.verify(pairs,dest/"verify-after.log")
            finally:
                board.restore()
                save(session/"restoration.json",{"original_flash_sha256":board.backup_sha,"verified":True})
    require(read(root/"registration.json")==plan and read(root/"restoration.json")["verified"],
            "Unverified source or Flash restoration")
    for session in root.glob("continuation-*"):
        require(read(session/"restoration.json")==read(root/"restoration.json"),
                "Resumed campaign did not confirm original Flash")
    figures,summary={},{}
    for label,(count,use_espnn) in variants.items():
        verified(root/label,build/label/"images",mac)
        boots=[replay(root/label/f"reset{reset}",count,gold,inputs,workloads,input_pairs) for reset in resets]
        figures[label]=boots[0]
        for case in range(len(workloads)):
            groups=[boot[case] for boot in boots]
            packets=[p for g in groups for p in g["udp"]]
            durations=[p["end_us"]-p["ready_us"] for p in packets if p["end_us"]]
            stats=dict(core=count, case=case, expected=len(packets), correct_echoes=len(durations),
                       late_or_missing=len(packets)-sum(dt<=20000 for dt in durations),
                       rtt_median_us=median(durations) if durations else None,
                       jobs=[dict(model=groups[0]["jobs"][j]["model"],
                                  response_us=median(g["jobs"][j]["end_us"]-g["jobs"][j]["ready_us"]
                                                     for g in groups)) for j in range(workloads[case][0])])
            if args.expanded:
                stats.update(esp_nn=use_espnn,burst=workloads[case][1],
                             sources=plan["model_pairs"][case],resets=len(resets))
            summary[f"{label}-{case}"]=stats
            print(stats,flush=True)
    save(root/"summary.json",summary)
    save(root/"timeline-input.json",figures)


if __name__=="__main__":
    main()
