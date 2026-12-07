"""Verify native ESP32 vision schedules against the output oracle and received UART frames."""

import argparse
import fcntl
from pathlib import Path
import shutil
from statistics import median

from run_trial import Board, PILOT, read, read_raw_capture, require, save, sha, verified
from run_serial_peer import restore_binding

from check import IMAGES, PERIOD_US, REPORTS, check_job, load_gold, target_payload

SYSTEMS = ("freertos", "zephyr", "meldrt")
RESETS = (1, 2, 3)
MELDRT_PROFILE = "MELDRT CONFIG 1 240000000 1000"


def decode(rows, gold):
    result = []
    observed_frames = []
    case = None
    done = False
    for row in rows:
        line = row["line"].strip()
        if line.startswith("PKT "):
            require(not done and case is None, "Report overlapped the final trace")
            observed_frames.append(line)
            continue
        if not line.startswith("VIS "):
            continue
        _, kind, *tokens = line.split()
        require(not done and kind != "INIT", "Vision firmware failed")
        fields = list(map(int, tokens))
        if kind == "CASE":
            mode, nmodel, total, nedge, dropped = fields
            require(case is None and mode == len(result) < 3 and (nmodel,total) ==
                    (2 if mode == 2 else 1, REPORTS if mode else 0) and not dropped, "Missing or overflowing schedule")
            sent = ["PKT {}{:02x} {:07x}".format(mode, i, target_payload(mode,i)) for i in range(total)]
            require(observed_frames == sent, "The physical UART recorder did not receive the registered payloads")
            observed_frames.clear()
            case = dict(mode=mode, expected_jobs=nmodel, expected_frames=total,
                        expected_edges=nedge, jobs=[], frames=[], edges=[])
        elif kind == "JOB":
            require(case is not None, "Model outside case")
            index, image, release, start, end, label, fingerprint, status = fields
            require(index == len(case["jobs"]) < case["expected_jobs"] and image == IMAGES[index]
                    and release <= start < end and not status, "Incorrect model release or completion")
            check_job(label, fingerprint, image, gold)
            case["jobs"].append(dict(image=image, release_us=release, start_us=start, end_us=end))
        elif kind == "TX":
            require(case is not None, "UART outside case")
            index, release, start, end, payload = fields
            due = (index+1)*PERIOD_US
            require(index == len(case["frames"]) < case["expected_frames"] and due-1500 <= release <= start < end
                    and payload == target_payload(case["mode"],index), "Incorrect UART release or completion")
            case["frames"].append([due,release,start,end])
        elif kind == "SW":
            require(case is not None, "Switch outside case")
            timestamp, role = fields
            require(role in (0,1,2,4,5) and (not case["edges"] or case["edges"][-1][0] <= timestamp),
                    "Misordered switch trace")
            case["edges"].append([timestamp,role])
        elif kind == "END":
            require(case is not None and all(len(case[name]) == case["expected_"+name]
                                             for name in ("jobs","frames","edges")), "Incomplete case")
            for index, job in enumerate(case["jobs"]):
                role = next((role for t,role in reversed(case["edges"]) if t <= job["start_us"]), None)
                require(role == index, "Model did not begin in its registered native thread")
            for _,_,start,_ in case["frames"]:
                role = next((role for t,role in reversed(case["edges"]) if t <= start), None)
                require(role == 2, "UART did not begin in its registered native thread")
            result.append(case)
            case = None
        elif kind == "DONE":
            done = True
        else:
            raise ValueError("Unrecognized firmware record")
    require(done and case is None and len(result) == 3 and not observed_frames, "Incomplete independent boot")
    return result


def stage(out, system):
    idf = out/"esp32-vision-freertos"
    zephyr = out/"esp32-vision-zephyr"
    if system == "freertos":
        config = (out/"sdkconfig.vision-freertos").read_text()
        require(all(x in config for x in ("CONFIG_FREERTOS_UNICORE=y","CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ=240",
                                           "CONFIG_FREERTOS_HZ=1000")), "FreeRTOS profile differs")
    else:
        zconf = (zephyr/"zephyr/.config").read_text()
        require(all(x in zconf for x in ("CONFIG_SOC_ESP32_PROCPU=y",
                                          "CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC=240000000",
                                          "CONFIG_SYS_CLOCK_TICKS_PER_SEC=1000"))
                and "CONFIG_SMP=y" not in zconf, "Zephyr profile differs")
    components = {
        "freertos": {"application.bin":idf/"tinyml_vision.bin", "bootloader.bin":idf/"bootloader/bootloader.bin",
                     "partitions.bin":idf/"partition_table/partition-table.bin"},
        "zephyr": {"application.bin":zephyr/"zephyr/zephyr.bin"},
    }
    inputs = components[system]
    directory = out/f"esp32-vision-{system}-images"
    directory.mkdir(exist_ok=True)
    for name, source in inputs.items():
        link = directory/name
        if not link.is_symlink():
            link.symlink_to(source)
        require(link.resolve() == source and source.is_file(), "Firmware binding")
    return directory, {name:sha(path) for name,path in inputs.items()}


def read_boot(root, reset, gold, system, *, uart_irq=False):
    rows = read_raw_capture(root, reset)
    if system == "meldrt":
        profile = [row["line"].strip() for row in rows if row["line"].startswith("MELDRT ")]
        require(profile == [MELDRT_PROFILE], "MeldRT failed or ran outside the registered profile")
        interrupts = [row["line"].strip() for row in rows if row["line"].startswith("VIS_UART_IRQ ")]
        expected = [f"VIS_UART_IRQ {2*REPORTS}"] if uart_irq else []
        require(interrupts == expected, "UART completion interrupts do not match the transmitted frames")
    cases = decode(rows, gold)
    if system == "meldrt":
        double = cases[2]
        first, second = double["jobs"]
        require(first["start_us"] < second["start_us"] < second["end_us"] < first["end_us"],
                "Second model did not preempt the first")
        require(any(role == 0 and second["end_us"] <= t < first["end_us"] for t, role in double["edges"]),
                "First model did not resume on its own native thread")
    return cases


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("base", type=Path)
    p.add_argument("action", choices=("run","replay"))
    p.add_argument("system", choices=SYSTEMS)
    p.add_argument("--port", default="/dev/ttyUSB0")
    p.add_argument("--meldrt-root", type=Path, help="Persistent native firmware build and run directory")
    p.add_argument("--attempt", default="vision", help="New MeldRT run name when diagnosing a failed acquisition")
    p.add_argument("--uart-irq", action="store_true", help="Require actual TX completion interrupts for MeldRT")
    args = p.parse_args()
    base = args.base.resolve()
    require(PILOT in base.parents, "Use the persistent leon archive")
    out = base/"build/tinyml-platform-expansion-v1"
    system = args.system
    root = base/"runs"/f"esp32-vision-{system}-v1"
    gold_path = out/"vision-oracle.txt"
    gold = load_gold(gold_path)
    if system == "meldrt":
        require(args.meldrt_root is not None and PILOT in args.meldrt_root.resolve().parents,
                "Use the persistent MeldRT evidence directory")
        require(args.attempt and Path(args.attempt).name == args.attempt and args.attempt not in (".", ".."),
                "Attempt must be a run name")
        build = args.meldrt_root.resolve()/"build"
        root = build.parent/"runs"/args.attempt
        images = build/"images"
        firmware = {name:sha(images/name) for name in ("application.bin","bootloader.bin","partitions.bin")}
        for name in ("mnist_weights.h","mnist_images.h"):
            require(sha(build/"generated"/name) == sha(out/"vision-gen"/name), "Model or input differs")
    else:
        require(args.meldrt_root is None, "Pass --meldrt-root only for native MeldRT")
        images, firmware = stage(out,system)
    parent = base/"runs/esp32-mixed-tinyml-espnn-v1"
    latest = base/"runs/esp32-serial-expanded-v1"
    original = read(parent/"restoration.json")["original_flash_sha256"]
    mac = read(parent/"registration.json")["board_mac"]
    require(read(latest/"restoration.json")["original_flash_sha256"] == original and
            read(latest/"registration.json")["board_mac"] == mac, "Registered ESP32 differs")
    plan = dict(ident=mac, system=system, firmware=firmware, original_flash=original, oracle=sha(gold_path),
                weights=sha(out/"vision-gen/mnist_weights.h"), images=sha(out/"vision-gen/mnist_images.h"),
                inputs=list(IMAGES), resets=list(RESETS), cores=1, tick_hz=1000, cpu_hz=240000000)
    if system == "meldrt":
        plan["elf"] = sha(build/"meldrt.elf")
        plan["nnom_port"] = sha(build/"generated/nnom_port.h")
        if args.uart_irq:
            plan["uart_completion"] = "tx-done-interrupt"
        controls = {}
        for control in ("freertos", "zephyr"):
            archive = base/"runs"/f"esp32-vision-{control}-v1"
            old = read(archive/"protocol.json")
            fields = ("ident","original_flash","oracle","weights","images","inputs","resets","cores","tick_hz","cpu_hz")
            require(old["system"] == control and all(old[k] == plan[k] for k in fields),
                    "Archived control has a different board or workload")
            image_dir, hashes = stage(out, control)
            require(old["firmware"] == hashes, "Archived control images differ")
            verified(archive, image_dir, mac)
            for reset in RESETS:
                read_boot(archive, reset, gold, control)
            controls[control] = sha(archive/"protocol.json")
        plan["control_protocols"] = controls
    else:
        require(not args.uart_irq, "UART interrupt witness is specific to MeldRT")
    if args.action == "run":
        root.mkdir(parents=system == "meldrt")
        save(root/"protocol.json",plan)
        if system == "meldrt":
            frozen = root/"images"
            frozen.mkdir()
            for name, digest in firmware.items():
                shutil.copyfile(images/name, frozen/name)
                require(sha(frozen/name) == digest, "Image changed before flashing")
            images = frozen
        board = Board(PILOT,root,mac,args.port)
        with (PILOT/"tm-sync-power.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            restore_binding(board,parent)
            try:
                parts = board.flash(root,images)
                for reset in RESETS:
                    board.capture(root,reset,18,stop="VIS DONE",monotonic_clock=True)
                    read_boot(root,reset,gold,system,uart_irq=args.uart_irq)
                    print(f"Validated {system} boot {reset}",flush=True)
                board.verify(parts,root/"verify-after.log")
            finally:
                board.restore()
                save(root/"restoration.json",dict(original_flash_sha256=board.backup_sha,verified=True))
    require(read(root/"protocol.json") == plan and
            read(root/"restoration.json") == dict(original_flash_sha256=original,verified=True),
            "Frozen protocol or full-Flash restoration differs")
    if system == "meldrt":
        images = root/"images"
        require(all(sha(images/name) == digest for name, digest in firmware.items()),
                "Tentative images disagree with the registered firmware")
    verified(root,images,mac)
    boots = [read_boot(root,reset,gold,system,uart_irq=args.uart_irq) for reset in RESETS]
    summary = {}
    for mode in range(3):
        groups = [boot[mode] for boot in boots]
        frames = [end-due for case in groups for due,_,_,end in case["frames"]]
        responses = [median(case["jobs"][i]["end_us"]-case["jobs"][i]["release_us"] for case in groups)
                     for i in range(groups[0]["expected_jobs"])]
        summary[str(mode)] = dict(resets=len(groups),response_us=responses,uart_frames=len(frames),
                                 uart_late=sum(t>PERIOD_US for t in frames))
    for name,data in (("summary.json",summary),("timeline-input.json",boots[0])):
        path = root/name
        if path.exists():
            require(read(path)==data, "Replay differs")
        else:
            save(path,data)
    print(summary,flush=True)


if __name__ == "__main__":
    main()
