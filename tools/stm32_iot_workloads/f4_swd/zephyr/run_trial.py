"""SRAM-load the F407 Zephyr app and compare it to archived FreeRTOS/TFLM runs."""

import argparse
from contextlib import ExitStack
from pathlib import Path
from statistics import median
import struct

from acquire import openocd, saved, sha, tclpath
from report_cross import compare_output
from scheduler_trial import board_session, freeze, read, reference_data, require
from window_analysis import decode_window


RAM = 0x20000000
RAM_END = RAM+128*1024
CASES = ((13, "history", 1), (15, "tx-history", 1))
EXPANDED_CASES = ((10, "har-window", 1), (11, "asc-window", 1),
                  (13, "history", 0), (15, "tx-history", 0))
RESETS = (1, 2, 3)


def symbols(path):
    result = {}
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) in (3, 4):
            result[parts[-1]] = (int(parts[0], 16), int(parts[1], 16) if len(parts)==4 else 0)
    return result


def capture(directory, image, layout, run_id, mode, segment, uid, parameter=0, wait_ms=12000):
    attempt = directory/("attempt-%03d" % (1+len(list(directory.glob("attempt-*")))))
    attempt.mkdir()
    destination, witness = attempt/"mailbox.bin", attempt/"loaded.bin"
    request, size = layout["request"]
    evidence, length = layout["evidence"]
    data = image.read_bytes()
    stack, start = struct.unpack_from("<II", data)
    require(size == 20 and RAM <= stack <= RAM_END and start&1 and
            RAM <= (start&~1) < RAM+len(data), "SRAM vector or request layout mismatch")
    elf = (image.parent/"zephyr.elf").read_bytes()
    require(elf[:7] == b"\x7fELF\x01\x01\x01", "Expected a little-endian ARM ELF32 image")
    phoff, = struct.unpack_from("<I", elf, 28)
    entry_size, entry_count = struct.unpack_from("<HH", elf, 42)
    segments = [struct.unpack_from("<8I", elf, phoff+i*entry_size) for i in range(entry_count)]
    loaded = [(p[3], p[3]+p[4]) for p in segments if p[0] == 1 and p[4]]
    for address, extent in ((request, size), (evidence, length)):
        require(RAM <= address < address+extent <= RAM_END and
                not any(lo < address+extent and address < hi for lo, hi in loaded),
                "Zephyr's uninitialized buffer overlaps loaded content")
    require(request+size <= evidence or evidence+length <= request, "Overlapping SRAM witnesses")
    guard = ("reset halt; mem2array uid 32 0x1fff7a10 3; " +
             "".join("if {{$uid({}) != 0x{}}} {{error WRONG_CHIP_UID}}; ".format(i, word)
                     for i, word in enumerate(uid)))
    command = guard + "load_image {} {} bin; dump_image {} {} {}; ".format(
        tclpath(image), hex(RAM), tclpath(witness), hex(RAM), len(data))
    command += "verify_image {} {} bin; ".format(tclpath(image), hex(RAM))
    saved(attempt/"request.json", dict(id=run_id, mode=mode, segment=segment,
                                      parameter=parameter, binary_sha256=sha(image)))
    command += "".join("mww 0x{:x} 0x{:x}; ".format(request+4*i, word)
                       for i, word in enumerate((0x53463431, run_id, mode, segment, parameter)))
    command += ("mww 0xe000ed08 0x{:x}; reg msp 0x{:x}; reg xpsr 0x01000000; "
                "resume 0x{:x}; wait_halt {}; dump_image {} 0x{:x} {}; reg pc; "
                "mdw 0xe000ed28 2".format(RAM, stack, start&~1, wait_ms, tclpath(destination), evidence, length))
    openocd(attempt/"openocd.log", command, timeout=max(30, wait_ms / 1000 + 15), work_size=0)
    require(witness.read_bytes() == data, "SRAM readback differs")
    return destination


def measure(base, root, build, protocol, inputs, gold, offline, *, expanded):
    bin_path = build/"zephyr/zephyr.bin"
    layout = symbols(build/"symbols.txt")
    source = base/"build/f4-cross-v1/tflm-runtime"
    data = bin_path.read_bytes()
    for label in ("asc", "har"):
        offset = layout["f4_"+label+"_model"][0]-RAM
        model = (source/(label+".tflite")).read_bytes()
        require(offset >= 0 and data[offset:offset+len(model)] == model, "Model payload changed")
    previous = base/"runs/f4-cross-v1/freertos-tflm"
    rows = []
    cases=EXPANDED_CASES if expanded else CASES
    for reset in RESETS:
        for mode, case, segment in cases:
            name = f"r{reset}-{case}-{segment}"
            path = root/name
            run_id = (4200000 if expanded else 4100000)+100*reset+mode
            path.mkdir(exist_ok=True)
            receipt = path/"verified.json"
            if not receipt.exists() and not offline:
                raw = capture(path, bin_path, layout, run_id, mode, segment, protocol["uid"])
                record = decode_window(raw.read_bytes(), run_id, mode, segment, 0, inputs)
                require(all(compare_output(j["model"], j["outputs"], gold[j["model"],j["source_id"]])[2]
                            for j in record["jobs"]), "Zephyr result differs from solo reference")
                saved(receipt, dict(record, run_id=run_id, mode=mode, segment=segment,
                                    capture=str(raw.relative_to(path)), capture_sha256=sha(raw),
                                    firmware_sha256=protocol["firmware_sha256"]))
                print(name, record["counts"], flush=True)
            result = read(receipt)
            raw = path/result["capture"]
            require(sha(raw) == result["capture_sha256"] and
                    sha(raw.parent/"loaded.bin") == protocol["binary_sha256"] and
                    result["firmware_sha256"] == protocol["firmware_sha256"], "Zephyr binding")
            checked = decode_window(raw.read_bytes(), run_id, mode, segment, 0, inputs)
            require(all(result[key] == v for key, v in checked.items()), "Zephyr replay differs")
            archived = read(previous/name/"verified.json")
            old = previous/name/archived["capture"]
            require(sha(old) == archived["capture_sha256"] and
                    archived["firmware_sha256"] == protocol["reference_sha256"], "Reference binding")
            before = decode_window(old.read_bytes(), archived["run_id"], mode, segment, 0, inputs)
            require([j["outputs"] for j in checked["jobs"]] == [j["outputs"] for j in before["jobs"]],
                    "The operating systems produced different model outputs")
            for system, observed in (("Zephyr", checked), ("FreeRTOS", before)):
                focus=inputs["segments"][segment]["focus_us"]
                jobs={}
                for model in {j["model"] for j in observed["jobs"]}:
                    job=min((j for j in observed["jobs"] if j["model"]==model),
                            key=lambda j: abs(j["due"]-focus))
                    jobs[model]=job["end"]-job["due"]
                rows.append(dict(os=system, reset=reset, case=case, jobs=jobs,
                                 frames=observed["counts"]["board_uart_frames"],
                                 uart_late=observed["tx_late"]))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("action", choices=("run", "replay"))
    parser.add_argument("--expanded", action="store_true")
    args = parser.parse_args()
    base = args.base.resolve()
    require(Path("/home/leon/esp32-pilot") in base.parents, "Run in the persistent leon archive")
    root = base/"runs"/("f4-zephyr-expanded-v1" if args.expanded else "f4-zephyr-tflm-v1")
    root.mkdir(exist_ok=True)
    build = base/"build/f4-zephyr-tflm-v1"
    prior = base/"runs/f4-recorded-v1"
    inputs = base/"build/f4-recorded-v1/recorded-inputs.json"
    cases=EXPANDED_CASES if args.expanded else CASES
    if args.expanded:
        measured=read(base/"runs/f4-zephyr-tflm-v1/protocol.json")
        require(not {(m,n,1) for m,n in measured["cases"]}.intersection(cases),
                "Already acquired Zephyr workload")
    plan = dict(uid=read(prior/"chip.json"), original_flash=sha(prior/"original-flash.bin"),
                input_sha256=sha(inputs), firmware_sha256=sha(build/"zephyr/zephyr.elf"),
                binary_sha256=sha(build/"zephyr/zephyr.bin"),
                reference_sha256=sha(base/"build/f4-cross-v1/freertos-tflm/workload.elf"),
                clocks="168 MHz Cortex-M4, 1 kHz tick, TIM2 1 MHz",
                cases=[list(item if args.expanded else item[:2]) for item in cases],
                resets=list(RESETS), placement="SRAM executable, model scratch in CCM",
                reference="Archive only. Same tensors, preassembled release phases, model blobs, UART frames.")
    freeze(root/"protocol.json", plan)
    data = read(inputs)
    _, gold = reference_data(base, data)
    offline = args.action == "replay"
    with ExitStack() as stack:
        if not offline:
            stack.enter_context(board_session(root, plan["original_flash"], plan["uid"]))
        rows = measure(base, root, build, plan, data, gold, offline, expanded=args.expanded)
    restored = sorted(root.glob("connection-*/restored.json"))
    require(restored and all(read(r)["flash_sha256"] == sha(r.parent/"after.bin") ==
                             plan["original_flash"] for r in restored), "Original Flash not confirmed")
    result = []
    for _, phase, _ in cases:
        for os in ("FreeRTOS", "Zephyr"):
            group = [r for r in rows if r["os"] == os and r["case"] == phase]
            result.append(dict(os=os, case=phase, resets=len(group),
                               **{key+"_median_us": median(r["jobs"][key] for r in group)
                                  for key in ("asc", "har") if all(key in r["jobs"] for r in group)},
                               uart_frames=sum(r["frames"] for r in group),
                               uart_late=sum(r["uart_late"] for r in group)))
    saved(root/"summary.json", dict(rows=rows, groups=result, protocol_sha256=sha(root/"protocol.json")))
    for row in result:
        print(row, flush=True)


if __name__ == "__main__":
    main()
