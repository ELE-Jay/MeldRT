"""Bind a native RT-Thread deployment to the paired STM32 frame workload."""

import argparse
from pathlib import Path
import socket
import struct
import subprocess
import sys

from run_joint_on_leon import RECORD, summarize_profile, validate
from run_mixed_on_leon import FLASH, stm32_program, stm32_uid_guard


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("prior", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("action", choices=("run", "replay"))
    parser.add_argument("--tag", default="v1")
    args = parser.parse_args()
    pilot = Path("/home/leon/esp32-pilot")
    base, prior, reference = (p.resolve() for p in (args.base, args.prior, args.reference))
    if (socket.gethostname().split(".")[0] != "leon" or not args.tag.isalnum()
            or not all(pilot in path.parents for path in (base, prior, reference))):
        raise ValueError("Use the persistent leon experiment directory")
    sys.path.insert(0, str(prior/"source/tools/stm32_iot_workloads/f4_swd"))
    from acquire import openocd, tclpath
    from scheduler_trial import board_session, freeze, read, require, sha
    from zephyr.run_trial import symbols

    root = reference/"rtthread-baseline"
    run = root/f"runs/stm32-{args.tag}"
    prior_run = reference/"runs/stm32-v1"
    old = read(prior_run/"protocol.json")
    parent = read(base/"runs/f4-zephyr-tflm-v1/protocol.json")
    uid, original = parent["uid"], parent["original_flash"]
    require(old["board_uid"] == uid and old["original_flash"] == original, "Reference board differs")
    subprocess.run([sys.executable, "-B", reference/"source/firmware/meldrt/zephyr/run_joint_on_leon.py",
                    base, prior, reference, "stm32", "replay"], stdout=subprocess.DEVNULL, check=True)
    build = root/"build/stm32-rtthread"
    subprocess.run(["sha256sum", "--status", "-c", build/"SHA256SUMS"], check=True)
    image = build/"workload.bin"
    req, width = symbols(build/"symbols.txt")["request"]
    addr, size = symbols(build/"symbols.txt")["joint_rows"]
    stack, start = struct.unpack_from("<II", image.read_bytes())
    require(width == 20 and size == 120 * RECORD.size and start & 1
            and FLASH <= (start & ~1) < FLASH + image.stat().st_size and 0x20000000 < stack <= 0x20020000
            and 0x20000000 <= req <= 0x20020000 - width and 0x20000000 <= addr <= 0x20020000 - size,
            "RT-Thread Flash or SRAM layout differs")
    cfg_path, oracle = prior/"build/mixed/inputs.json", prior/"build/mixed/oracle.txt"
    require(sha(cfg_path) == old["inputs"] and sha(oracle) == old["oracle"], "Workload or oracle differs")
    cfg = read(cfg_path)
    gold = {image_id:(digest, margin) for image_id, _, _, digest, margin in
            (map(int, line.split()) for line in oracle.read_text().splitlines())}
    unit, resets, cases = old["budget_unit_us"], old["resets"], old["plan"]["joint-stock"]
    if args.action == "run":
        run.mkdir(parents=True)
    freeze(run/"protocol.json", dict(board=uid, flash=original, cases=cases, firmware=sha(image),
           compare_against=sha(prior_run/"protocol.json"), oracle=old["oracle"], resets=resets))
    rows = []

    def collect():
        if args.action == "run":
            stm32_program(image, run/"program.log", uid)
        for reset in resets:
            boot = 6126300 + 100 * reset
            raw = run/f"reset{reset}.bin"
            if args.action == "run":
                openocd(run/f"reset{reset}.log",
                        f"reset halt; {stm32_uid_guard(uid)}verify_image {tclpath(image)} {hex(FLASH)} bin; "
                        f"mww {hex(req+4)} {boot}; mww {hex(req+16)} {unit}; "
                        f"resume; wait_halt 200000; dump_image {tclpath(raw)} {hex(addr)} {size}",
                        timeout=220, work_size=0)
            freeze(run/f"capture{reset}.json", dict(raw=sha(raw), firmware=sha(image)))
            words = [values for values in RECORD.iter_unpack(raw.read_bytes()) if values[0]]
            require(len(words) == len(cases), "Incomplete RT-Thread reset")
            for n, (case, values) in enumerate(zip(cases, words)):
                rows.append(dict(validate(values, (boot + n, *case), cfg, gold, unit, None, require), reset=reset))
            print(f"RT-Thread reset {reset} verified", flush=True)

    if args.action == "replay":
        collect()
    else:
        with board_session(run, original, uid):
            backup = next(run.glob("connection-*/before.bin"))
            try:
                collect()
            finally:
                stm32_program(backup, run/"restore.log", uid)
    receipt = next(run.glob("connection-*/restored.json"))
    require(read(receipt)["flash_sha256"] == sha(receipt.parent/"after.bin") == original, "Original Flash differs")
    meldrt = [row for row in read(prior_run/"records.json") if row["mode"] == 5]
    scores = {name:summarize_profile([row for row in rows + meldrt if row["profile"] == profile], cfg, resets, require)
              for profile, name in enumerate(("original_deadlines", "short_reply_deadline"))}
    freeze(run/"records.json", rows)
    freeze(run/"summary.json", scores)
    print(scores, flush=True)


if __name__ == "__main__":
    main()
