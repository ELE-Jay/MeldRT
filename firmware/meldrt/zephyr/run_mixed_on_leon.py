"""Calibrate, capture and replay the matched Zephyr/MeldRT inference workload."""

import argparse
import fcntl
from pathlib import Path
import socket
import struct
import subprocess
import sys


FIELDS = "magic job mode image unit margin branch report_start stage report_end peer_release peer_start peer_end initial_hash tail_hash peer_hash decision frames uart_late uart_max_us errors".split()
RECORD = struct.Struct("<" + "I" * len(FIELDS))
RESETS = (1, 2, 3)
PERIOD_US = 20_000
MAGIC = 0x4D495831
FLASH = 0x08000000


def parse_calibration_or_case(words, expected, cfg, gold, unit, packets=None):
    assert len(words) == len(FIELDS)
    row = dict(zip(FIELDS, words))
    assert (row["job"], row["mode"], row["image"]) == expected and row["magic"] == MAGIC
    assert row["unit"] == unit and not row["errors"]
    digest, margin = gold[row["image"]]
    assert row["initial_hash"] == digest and row["margin"] == margin
    assert row["report_start"] < row["stage"] <= row["report_end"]
    if not unit:
        assert not row["frames"] and not row["branch"]
        return row
    branch = margin < cfg["margin"]
    assert row["branch"] == branch and row["tail_hash"] == (gold[cfg["tail"]][0] if branch else 0)
    assert row["peer_hash"] == gold[cfg["peer"]][0]
    assert row["peer_release"] >= unit * 3 // 4 and row["peer_release"] <= row["peer_start"] < row["peer_end"]
    assert row["decision"] in (0, 1) and (row["mode"] % 3 == 2 or row["decision"] == 0)
    if row["decision"]:
        assert row["stage"] <= row["peer_start"] < row["peer_end"] <= row["report_end"]
    frames = (unit * 7 // 2) // PERIOD_US
    assert row["frames"] == frames and 0 <= row["uart_late"] <= frames
    if packets is not None:
        mode = row["job"] & 15
        expected_packets = [f"PKT {mode:x}{n:02x} {(0x51c4a93 ^ (mode * 0x487 + n * 0x107)) & 0xfffffff:07x}"
                            for n in range(frames)]
        assert packets == expected_packets, "Received UART payloads differ"
    tight, loose = unit * 9 // 4, unit * 17 // 5
    report_due, peer_due = (tight, loose) if row["mode"] // 3 else (loose, tight)
    row["report_ok"] = row["report_end"] <= report_due
    row["peer_ok"] = row["peer_end"] <= peer_due
    row["joint"] = row["report_ok"] and row["peer_ok"] and row["uart_late"] == 0
    return row


def summarize(data, cfg):
    tuned = {}
    native = data["stock"]
    for profile in (0, 1):
        groups = [[row for row in native if row["image"] in cfg["training"] and row["mode"] == profile * 3 + policy]
                  for policy in range(3)]
        assert all(len(group) == len(RESETS) * len(cfg["training"]) for group in groups)
        tuned[profile] = max(range(3), key=lambda p:(sum(row["joint"] for row in groups[p]),
                                                   -sum(row["uart_late"] for row in groups[p]), -p))

    def matching(rows, policy):
        return {(row["reset"], row["image"], row["mode"] // 3):row for row in rows
                if row["image"] in cfg["evaluation"] and row["mode"] % 3 == policy[row["mode"] // 3]}

    groups = dict(tuned_zephyr=matching(native,tuned), native_with_hint=matching(native,{0:2,1:2}),
                  meldrt=matching(data["stage"],{0:2,1:2}))
    reference, candidate = groups["tuned_zephyr"], groups["meldrt"]
    assert all(set(group) == set(reference) for group in groups.values())
    assert len(reference) == len(RESETS) * len(cfg["evaluation"]) * 2
    summary = {name:dict(joint=sum(row["joint"] for row in group.values()), windows=len(group),
                         uart_late=sum(row["uart_late"] for row in group.values()),
                         uart_frames=sum(row["frames"] for row in group.values()),
                         uart_worst_us=max(row["uart_max_us"] for row in group.values()),
                         priority_changes=sum(row["decision"] for row in group.values()))
               for name,group in groups.items()}
    summary["tuned_policy"] = {str(profile):policy for profile,policy in tuned.items()}
    summary["paired_improvements"] = sum(candidate[k]["joint"] and not r["joint"] for k,r in reference.items())
    summary["paired_regressions"] = sum(r["joint"] and not candidate[k]["joint"] for k,r in reference.items())
    return summary


def stm32_uid_guard(uid):
    return "mem2array uid 32 0x1fff7a10 3; " + "".join(
        f"if {{$uid({i}) != 0x{word}}} {{error WRONG_CHIP_UID}}; " for i,word in enumerate(uid))


def stm32_program(image, log, uid):
    from acquire import openocd, tclpath
    from scheduler_trial import require

    require(8 < image.stat().st_size <= 0x100000,"STM32 Flash image exceeds board capacity")
    guard = stm32_uid_guard(uid)
    openocd(log,f"reset halt; {guard}flash write_image erase {tclpath(image)} {hex(FLASH)} bin; "
            f"verify_image {tclpath(image)} {hex(FLASH)} bin; reset halt",timeout=90)


def stm32_mpu(base, root, run, *, replay, model, joint=False):
    from acquire import openocd, tclpath
    from scheduler_trial import board_session, freeze, read, require, sha
    from zephyr.run_trial import symbols

    build = root/("build/stm32-mpu-joint" if joint else "build/stm32-mpu-model" if model else "build/stm32-mpu-flash")
    image = build/"zephyr/zephyr.bin"
    config = (build/"zephyr/.config").read_text().splitlines()
    require(all(f"CONFIG_{name}=y" in config for name in ("XIP","ARM_MPU","USERSPACE","MELDRT_RUNTIME_STAGE")),
            "MPU test profile differs")
    require(("CONFIG_MELDRT_JOINT_SCHED=y" in config) == joint, "Wrong MPU scheduler variant")
    layout = symbols(build/"symbols.txt")
    request, request_size = layout["request"]
    evidence, extent = layout["evidence"]
    require(request_size==20 and extent==64 and 0x20000000<=request<=0x20020000-request_size
            and 0x20000000<=evidence<=0x20020000-extent,"MPU witness layout")
    parent = read(base/"runs/f4-zephyr-tflm-v1/protocol.json")
    uid = parent["uid"]
    prediction = 0
    if model:
        cfg = read(root/"build/mixed/inputs.json")
        gold = {image:digest for image,_,_,digest,_ in
                (map(int,line.split()) for line in (root/"build/mixed/oracle.txt").read_text().splitlines())}
        prediction = gold[cfg["tail"]]
    if not replay:
        run.mkdir()
    plan = dict(bin=sha(image),elf=sha(image.with_suffix(".elf")),uid=uid,resets=list(RESETS))
    if model:
        plan["oracle_prediction"] = prediction
    freeze(run/"protocol.json",plan)

    def execute():
        for reset in RESETS:
            job = 6120600 + reset
            raw = run/f"reset{reset}.bin"
            receipt = run/f"reset{reset}.json"
            if replay:
                require(read(receipt)["sha"]==sha(raw),"MPU witness binding")
            else:
                guard = stm32_uid_guard(uid)
                command = (f"reset halt; {guard}verify_image {tclpath(image)} {hex(FLASH)} bin; "
                           f"mww {hex(request+4)} {job}; resume; sleep {1300 if model else 400}; halt; reg pc; "
                           f"mdw 0xe000ed24 7; dump_image {tclpath(raw)} {hex(evidence)} {extent}")
                openocd(run/f"reset{reset}.log",command,work_size=0)
            values = list(struct.unpack("<16I",raw.read_bytes()))
            freeze(receipt,dict(sha=sha(raw),record=values))
            require(values[0]==values[15]==0x4d505534 and values[1]==job and values[2]&1,
                    f"Incomplete MPU test or disabled MPU ({values[3:]})")
            require(values[3:8]==[15,4095 if joint else 31,1,1,0x51afe016] and values[8]>0 and values[9]>0 and
                    values[10:15]==[0x22,0,1,1,prediction], f"MPU controls failed ({values[3:]})")
            print(f"STM32 MPU reset {reset} verified",flush=True)

    if replay:
        execute()
    else:
        with board_session(run,parent["original_flash"],uid):
            backup = next(run.glob("connection-*/before.bin"))
            try:
                stm32_program(image,run/"mpu-program.log",uid)
                execute()
            finally:
                stm32_program(backup,run/"restore.log",uid)
    receipt = next(run.glob("connection-*/restored.json"))
    require(read(receipt)["flash_sha256"]==sha(receipt.parent/"after.bin")==parent["original_flash"],
            "MPU test original Flash mismatch")
    summary = dict(verified_resets=len(RESETS),flash_restored=True)
    if model:
        summary["user_mode_predictions_verified"] = len(RESETS)
    freeze(run/"summary.json",summary)


def main():
    if not __debug__:
        raise RuntimeError("Replay requires runtime assertion checks")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("base", type=Path)
    p.add_argument("root", type=Path)
    p.add_argument("board", choices=("stm32", "esp32"))
    p.add_argument("phase", choices=("calibration", "comparison", "mpu", "mpu-model", "mpu-joint"))
    p.add_argument("--replay", action="store_true")
    p.add_argument("--tag", default="v1")
    args = p.parse_args()
    pilot = Path("/home/leon/esp32-pilot")
    assert socket.gethostname().split(".")[0] == "leon" and args.tag.isalnum()
    base, root = args.base.resolve(), args.root.resolve()
    assert all(pilot in path.parents for path in (base, root))
    source = root / "source/tools/stm32_iot_workloads"
    sys.path[:0] = list(map(str,(source/"f4_swd",source/"esp32_mixed",root/"source/tools")))
    from scheduler_trial import board_session, freeze, read, require, sha
    from zephyr.run_trial import symbols
    from acquire import openocd, tclpath

    run = root/f"runs/{args.board}-{args.phase}-{args.tag}"
    if args.phase in ("mpu","mpu-model","mpu-joint"):
        require(args.board=="stm32","MPU checks are defined for STM32F407")
        stm32_mpu(base,root,run,replay=args.replay,model=args.phase!="mpu",joint=args.phase=="mpu-joint")
        return
    mixed = root/"build/mixed"
    cfg = read(mixed/"inputs.json")
    gold = {image:(digest,margin) for image,_,_,digest,margin in
            (map(int,line.split()) for line in (mixed/"oracle.txt").read_text().splitlines())}
    calibration = args.phase == "calibration"
    unit = 0 if calibration else read(root/f"{args.board}-calibration.json")["unit_us"]
    if not args.replay:
        run.mkdir()
    variants = ("calibration",) if calibration else ("stock", "stage")
    images = cfg["calibration"] if calibration else cfg["training"]+cfg["evaluation"]
    order = [[10,i] for i in images] if calibration else [[(i+n)%6,image] for i,image in enumerate(images) for n in range(6)]
    builds = {kind:root/f"build/{args.board}-{kind}" for kind in variants}
    for build in builds.values():
        subprocess.run(["sha256sum", "--status", "-c", build/"SHA256SUMS"], check=True)
    firmware = {kind:sha(build/"zephyr/zephyr.bin") for kind,build in builds.items()}
    freeze(run/"protocol.json", dict(firmware=firmware, order=order, resets=list(RESETS), unit=unit,
                                     oracle=sha(mixed/"oracle.txt"), inputs=sha(mixed/"inputs.json")))
    data = {kind:[] for kind in variants}

    def check_rows(words, kind, reset, start, received=None):
        require(len(words) == len(order), "Incomplete set of valid workload records")
        for index, ((mode,image),values) in enumerate(zip(order,words)):
            packets = None if received is None else received[index]
            row = parse_calibration_or_case(values,(start+index,mode,image),cfg,gold,unit,packets)
            data[kind].append(dict(row,reset=reset))

    if args.board == "stm32":
        control = read(base/"runs/f4-zephyr-tflm-v1/protocol.json")
        guard = stm32_uid_guard(control["uid"])

        def stm32():
            for kind,build in builds.items():
                binary = build/"zephyr/zephyr.bin"
                layout = symbols(build/"symbols.txt")
                request,request_size = layout["request"]
                address,extent = layout["mixed_rows"]
                stack,start = struct.unpack_from("<II",binary.read_bytes())
                require(request_size == 20 and start & 1 and FLASH <= (start & ~1) < FLASH+binary.stat().st_size
                        and 0x20000000 < stack <= 0x20020000
                        and 0x20000000 <= request <= 0x20020000-request_size
                        and 0x20000000 <= address <= 0x20020000-extent,"Flash/NOLOAD layout mismatch")
                if not args.replay:
                    stm32_program(binary,run/f"{kind}-program.log",control["uid"])
                for reset in RESETS:
                    target = run/f"{kind}-{reset}"
                    job = 6120500 + 100 * reset
                    raw = target/"mailbox.bin"
                    if args.replay:
                        receipt = read(target/"capture.json")
                        require(sha(raw)==receipt["sha"] and receipt["firmware"]==firmware[kind],"STM32 witness binding")
                    else:
                        target.mkdir()
                        words = (0x53463431,job,10 if calibration else 0,0,unit)
                        setup = "".join(f"mww {hex(request+4*i)} {hex(word)}; " for i,word in enumerate(words))
                        openocd(target/"openocd.log",f"reset halt; {guard}verify_image {tclpath(binary)} {hex(FLASH)} bin; "
                                f"{setup}resume; wait_halt 75000; dump_image {tclpath(raw)} {hex(address)} {extent}",
                                timeout=95,work_size=0)
                        freeze(target/"capture.json",dict(sha=sha(raw),firmware=firmware[kind]))
                    rows = [words for words in RECORD.iter_unpack(raw.read_bytes()) if words[0]]
                    check_rows(rows,kind,reset,job)
                    if not args.replay:
                        print(f"STM32 {kind} reset {reset} verified",flush=True)

        if args.replay:
            stm32()
        else:
            with board_session(run,control["original_flash"],control["uid"]):
                original = next(run.glob("connection-*/before.bin"))
                require(original.stat().st_size == 0x100000 and sha(original) == control["original_flash"],
                        "STM32 full backup is missing")
                try:
                    stm32()
                finally:
                    stm32_program(original,run/"restore.log",control["uid"])
        for receipt in run.glob("connection-*/restored.json"):
            require(read(receipt)["flash_sha256"] == sha(receipt.parent/"after.bin") == control["original_flash"],
                    "STM32 original Flash mismatch")
        require(any(run.glob("connection-*/restored.json")),"No STM32 restoration receipt")
    else:
        from run_esp32_followup import Board, read_raw_capture, verified
        from run_serial_peer import restore_binding
        parent = base/"runs/esp32-mixed-tinyml-espnn-v1"
        mac = read(parent/"registration.json")["board_mac"]
        original = read(parent/"restoration.json")["original_flash_sha256"]

        def esp32(board=None):
            for kind,build in builds.items():
                target = run/kind
                firmware_dir = target/"images"
                if board:
                    firmware_dir.mkdir(parents=True)
                    (firmware_dir/"application.bin").symlink_to(build/"zephyr/zephyr.bin")
                    parts = board.flash(target,firmware_dir)
                require(sha(firmware_dir/"application.bin")==firmware[kind],"ESP32 firmware binding")
                for reset in RESETS:
                    if board:
                        board.capture(target,reset,105,stop="MX DONE",monotonic_clock=True)
                    words, received, packets = [], [], []
                    complete = False
                    for raw in read_raw_capture(target,reset):
                        line = raw["line"].strip()
                        if line.startswith("PKT "):
                            packets.append(line)
                        elif line.startswith("MX RESULT "):
                            words.append(list(map(int,line.split()[2:])))
                            received.append(packets)
                            packets = []
                        elif line == "MX DONE":
                            complete = True
                    require(complete and not packets,"Incomplete ESP32 serial capture")
                    check_rows(words,kind,reset,1,received)
                    if board:
                        print(f"ESP32 {kind} reset {reset} verified",flush=True)
                if board:
                    board.verify(parts,target/"verify-after.log")
                verified(target,firmware_dir,mac)

        if args.replay:
            esp32()
        else:
            board = Board(pilot,run,mac,"/dev/ttyUSB0")
            with (pilot/"tm-sync-power.lock").open("a") as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                restore_binding(board,parent)
                try:
                    esp32(board)
                finally:
                    board.restore()
                    freeze(run/"restoration.json",dict(original_flash_sha256=board.backup_sha,verified=True))
        require(read(run/"restoration.json")==dict(original_flash_sha256=original,verified=True),
                "ESP32 original Flash mismatch")

    freeze(run/"records.json",data)
    if calibration:
        times = [row["report_end"]-row["report_start"] for row in data["calibration"]]
        unit_us = ((11*max(times)+9999)//10_000)*1000
        require(5000<=unit_us<=400000,"Unusable calibrated job cost")
        summary = dict(unit_us=unit_us, samples=len(times),protocol_sha256=sha(run/"protocol.json"))
        freeze(root/f"{args.board}-calibration.json",summary)
    else:
        summary = summarize(data,cfg)
    freeze(run/"summary.json",summary)
    print(summary,flush=True)


if __name__ == "__main__":
    main()
