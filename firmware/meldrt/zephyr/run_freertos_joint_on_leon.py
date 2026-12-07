"""Bind an ESP-IDF/FreeRTOS deployment to the paired ESP32 frame workload."""

import argparse
import fcntl
from pathlib import Path
import socket
import subprocess
import sys

from run_joint_on_leon import read_uart_cases, summarize_profile, validate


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
    tools = prior/"source/tools"
    sys.path[:0] = list(map(str, (tools, tools/"stm32_iot_workloads/f4_swd", tools/"stm32_iot_workloads/esp32_mixed")))
    from run_esp32_followup import Board, read_raw_capture, verified
    from run_serial_peer import restore_binding
    from scheduler_trial import freeze, read, require, sha

    root = reference/"freertos-baseline"
    run = root/f"runs/esp32-{args.tag}"
    prior_run = reference/"runs/esp32-v1"
    old = read(prior_run/"protocol.json")
    parent = base/"runs/esp32-mixed-tinyml-espnn-v1"
    mac = read(parent/"registration.json")["board_mac"]
    original = read(parent/"restoration.json")["original_flash_sha256"]
    require(read(prior_run/"restoration.json") == dict(original_flash_sha256=original, verified=True)
            and old["board_mac"] == mac, "Reference board or restoration differs")
    subprocess.run([sys.executable, "-B", reference/"source/firmware/meldrt/zephyr/run_joint_on_leon.py",
                    base, prior, reference, "esp32", "replay"], stdout=subprocess.DEVNULL, check=True)
    build = root/"build/esp32-freertos"
    subprocess.run(["sha256sum", "--status", "-c", build/"SHA256SUMS"], check=True)
    cfg_path, oracle = prior/"build/mixed/inputs.json", prior/"build/mixed/oracle.txt"
    require(sha(cfg_path) == old["inputs"] and sha(oracle) == old["oracle"], "Workload or oracle differs")
    cfg = read(cfg_path)
    gold = {image:(digest, margin) for image, _, _, digest, margin in
            (map(int, line.split()) for line in oracle.read_text().splitlines())}
    unit, resets = old["budget_unit_us"], old["resets"]
    scenarios = old["plan"]["joint-stock"]
    images = build/"images"
    firmware = {file.name:sha(file) for file in sorted(images.glob("*.bin"))}
    if args.action == "run":
        run.mkdir(parents=True)
    freeze(run/"protocol.json", dict(board=mac, original_flash=original, cases=scenarios,
           images=firmware, compare_against=sha(prior_run/"protocol.json"), oracle=old["oracle"], resets=resets))
    rows = []

    def collect(board=None):
        if board is not None:
            offsets = board.flash(run, images)
        for reset in resets:
            if board is not None:
                board.capture(run, reset, 205, stop="JT DONE", monotonic_clock=True)
            read_raw_capture(run, reset)
            words, packets = read_uart_cases(run/f"reset{reset}.raw", require)
            require(len(words) == len(scenarios) == len(packets), "Incomplete FreeRTOS reset")
            for index, (case, values, payload) in enumerate(zip(scenarios, words, packets), 1):
                rows.append(dict(validate(values, (index, *case), cfg, gold, unit, payload, require), reset=reset))
            print(f"FreeRTOS reset {reset} verified", flush=True)
        if board is not None:
            board.verify(offsets, run/"verify-after.log")
        verified(run, images, mac)

    restoration = dict(original_flash_sha256=original, verified=True)
    if args.action == "replay":
        collect()
    else:
        dev = Board(pilot, run, mac, "/dev/ttyUSB0")
        with (pilot/"tm-sync-power.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            restore_binding(dev, parent)
            try:
                collect(dev)
            finally:
                dev.restore()
                freeze(run/"restoration.json", dict(original_flash_sha256=dev.backup_sha, verified=True))
    require(read(run/"restoration.json") == restoration, "ESP32 original Flash changed")
    meldrt = [r for r in read(prior_run/"records.json") if r["mode"] == 5]
    scores = {label:summarize_profile([r for r in rows + meldrt if r["profile"] == profile], cfg, resets, require)
              for profile, label in enumerate(("original_deadlines", "short_reply_deadline"))}
    freeze(run/"records.json", rows)
    freeze(run/"summary.json", scores)
    print(scores, flush=True)


if __name__ == "__main__":
    main()
