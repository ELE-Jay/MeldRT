"""Collect or replay protected handoff latency and priority authority on STM32F407."""

import argparse
import json
import math
from pathlib import Path
import socket
from statistics import median
import struct
import subprocess
import sys


MODES = ("native_syscall", "native_ipc", "meldrt")
RESETS = 5
SAMPLES = 96
WARMUP = 16
FRAMES = 30
MAGIC = 0x484E4431
FIELDS = "magic boot mode mpu count uart uart_late checks baud acl_read acl_write acl_faults revoked_read revoked_write revoked_faults service_after unexpected complete".split()
HEADER = struct.Struct("<"+"I"*len(FIELDS))
TRIAL = struct.Struct("<IIIi")
CYCLES_PER_US = 168


def decode(raw, boot, mode):
    if len(raw) != HEADER.size+SAMPLES*TRIAL.size:
        raise ValueError("Wrong SRAM witness size")
    head = dict(zip(FIELDS, HEADER.unpack_from(raw)))
    if (head["magic"],head["boot"],head["mode"],head["complete"],head["unexpected"]) != (MAGIC,boot,mode,MAGIC,0):
        raise ValueError(f"Incomplete or unexpected boot witness {head}")
    if not head["mpu"] & 1 or head["checks"] != 63 or head["count"] != SAMPLES or not head["service_after"]:
        raise ValueError(f"Required MPU, hint, timer or UART control failed {head}")
    if (head["acl_read"],head["revoked_read"],head["revoked_write"],head["revoked_faults"]) != (3,0xffffffff,3,2):
        raise ValueError(f"Object authority control differs {head}")
    if (head["acl_write"],head["acl_faults"]) not in ((6,0),(3,1)):
        raise ValueError(f"Unexpected direct mutation outcome {head}")
    samples = []
    for begin,dispatch,returned,result in TRIAL.iter_unpack(raw[HEADER.size:]):
        latency = (dispatch-begin) & 0xffffffff
        end = (returned-begin) & 0xffffffff
        if result != 1 or not 0 < latency <= end < 168*100_000:
            raise ValueError(f"No matching preemption path mode={mode}, latency={latency}, end={end}, result={result}")
        samples.append(latency)
    head["latency_cycles"] = samples
    return head


def summarize(data):
    report = {}
    for mode in MODES:
        rows = data[mode]
        boots = [row["latency_cycles"][WARMUP:] for row in rows]
        values = sorted(cycles for boot in boots for cycles in boot)
        medians = [median(boot) for boot in boots]
        report[mode] = dict(samples=len(values), resets=len(boots),
                            boot_median_cycles=medians, median_cycles=median(medians),
                            p95_cycles=values[math.ceil(.95*len(values))-1],
                            uart_deadline_failures=sum(row["uart_late"] for row in rows),
                            uart_completed=sum(row["uart"] for row in rows),
                            retained_read=sum(row["acl_read"]==3 for row in rows),
                            retained_priority_mutations=sum(row["acl_write"]==6 for row in rows),
                            retained_faults=sum(row["acl_faults"] for row in rows),
                            revoked_read=sum(row["revoked_read"]==3 for row in rows),
                            revoked_priority_mutations=sum(row["revoked_write"]==6 for row in rows),
                            revoked_faults=sum(row["revoked_faults"] for row in rows),
                            uart_after_security_tests=sum(row["service_after"] for row in rows))
    for mode in MODES[:2]:
        report[mode]["meldrt_faster_paired_resets"] = sum(
            b<a for a,b in zip(report[mode]["boot_median_cycles"],report["meldrt"]["boot_median_cycles"]))
    return report


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("base", type=Path)
    args.add_argument("prior", type=Path)
    args.add_argument("root", type=Path)
    args.add_argument("action", choices=("run","replay"))
    args.add_argument("--tag", default="v1")
    opts = args.parse_args()
    pilot = Path("/home/leon/esp32-pilot")
    base, prior, root = (p.resolve() for p in (opts.base,opts.prior,opts.root))
    if (socket.gethostname().split(".")[0] != "leon" or not opts.tag.isalnum() or
            not all(pilot in p.parents for p in (base,prior,root))):
        raise ValueError("Use the persistent leon experiment directory")
    source = prior/"source/tools/stm32_iot_workloads/f4_swd"
    sys.path[:0] = [str(source),str(prior/"protected-source/firmware/meldrt/zephyr")]
    from acquire import openocd, tclpath
    from run_mixed_on_leon import FLASH, stm32_program, stm32_uid_guard
    from scheduler_trial import board_session, freeze, read, require, sha
    from zephyr.run_trial import symbols

    parent = read(base/"runs/f4-zephyr-tflm-v1/protocol.json")
    uid, original = parent["uid"], parent["original_flash"]
    guard = stm32_uid_guard(uid)
    builds = {name:root/f"build/{name}" for name in ("stock","meldrt")}
    configs = {}
    for name,build in builds.items():
        subprocess.run(["sha256sum","--status","-c",build/"SHA256SUMS"],check=True)
        configs[name] = dict(line.split("=",1) for line in (build/"zephyr/.config").read_text().splitlines()
                             if line.startswith("CONFIG_"))
    diff = {key for key in configs["stock"].keys() | configs["meldrt"].keys()
            if configs["stock"].get(key) != configs["meldrt"].get(key)}
    require(diff == {"CONFIG_MELDRT_RUST_SCHEDULER","CONFIG_MELDRT_RUNTIME_STAGE"},f"Configuration mismatch {diff}")
    for conf in configs.values():
        require(conf["CONFIG_ARM_MPU"] == conf["CONFIG_USERSPACE"] == "y" and
                conf["CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC"] == "168000000" and
                conf.get("CONFIG_SMP") != "y", "Expected single-core protected profile")
    run = root/f"runs/handoff-{opts.tag}"
    offline = opts.action == "replay"
    if not offline:
        run.mkdir(parents=True)
    freeze(run/"protocol.json",dict(modes=list(MODES), resets=RESETS, rounds=SAMPLES,warmup=WARMUP,
                                     clock_hz=168_000_000, uid=uid, flash=original,
                                     images={key:sha(dir_/"zephyr/zephyr.bin") for key,dir_ in builds.items()}))
    data = {mode:[] for mode in MODES}

    def collect():
        for kind, ids in (("stock",(0,1)),("meldrt",(2,))):
            build = builds[kind]
            image = build/"zephyr/zephyr.bin"
            image_hash = sha(image)
            sym = symbols(build/"symbols.txt")
            addr, length = sym["evidence"]
            req, width = sym["request"]
            require(width==20 and length==HEADER.size+SAMPLES*TRIAL.size and
                    0x20000000<=addr<=0x20020000-length and 0x20000000<=req<=0x20020000-width,
                    "Invalid experiment buffers")
            if not offline:
                stm32_program(image,run/f"{kind}-program.log",uid)
            for reset in range(1,RESETS+1):
                for mode in ids if reset%2 else reversed(ids):
                    stem = run/f"{MODES[mode]}-{reset}"
                    boot = 6121000+100*mode+reset
                    raw = stem.with_suffix(".bin")
                    receipt = stem.with_suffix(".json")
                    if not offline:
                        command = (f"reset halt; {guard}verify_image {tclpath(image)} {hex(FLASH)} bin; "
                                   f"mww {hex(req+4)} {boot}; mww {hex(req+8)} {mode}; resume; "
                                   f"catch {{wait_halt 5000}}; halt; reg pc; mdw 0xe000ed24 7; "
                                   f"dump_image {tclpath(raw)} {hex(addr)} {length}")
                        openocd(stem.with_suffix(".log"),command,work_size=0)
                    record = decode(raw.read_bytes(),boot,mode)
                    require(record["uart"]+record["uart_late"]>=FRAMES,"Missing communications workload")
                    freeze(receipt,dict(raw=sha(raw),bin=image_hash,boot=boot))
                    data[MODES[mode]].append(record)
                    if not offline:
                        print(f"{MODES[mode]} reset {reset} verified",flush=True)

    if offline:
        collect()
    else:
        with board_session(run,original,uid):
            backup = next(run.glob("connection-*/before.bin"))
            try:
                collect()
            finally:
                stm32_program(backup,run/"restore.log",uid)
    receipt = next(run.glob("connection-*/restored.json"))
    require(read(receipt)["flash_sha256"]==sha(receipt.parent/"after.bin")==original,"Original Flash mismatch")
    final = summarize(data)
    freeze(run/"summary.json", final)
    print(json.dumps(final,sort_keys=True),flush=True)


if __name__ == "__main__":
    main()
