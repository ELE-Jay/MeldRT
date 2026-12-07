"""Run the sampling and UART sweeps on the connected F4. All storage and execution are on leon."""
import argparse
import datetime
import fcntl
import hashlib
import json
from pathlib import Path
import random
import re
import struct
import subprocess
import time

from analyze import decode

BASE = 0x20004000
MAGIC = 0x53463431
GUARD = ("mem2array chip 32 0xe0042000 1; mem2array fs 16 0x1fff7a22 1; "
         "if {(($chip(0) & 0xfff) != 0x413) || ($fs(0) != 1024)} {error WRONG_TARGET}; ")


def saved(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tclpath(path):
    value = str(path.resolve())
    if "{" in value or "}" in value:
        raise ValueError("Unsupported path for OpenOCD")
    return "{" + value + "}"


def openocd(log, commands, timeout=30, work_size=0x2000):
    cli = ["openocd", "-f", "interface/stlink-v2.cfg", "-c", "set WORKAREASIZE " + hex(work_size),
           "-f", "target/stm32f4x.cfg", "-c", "gdb_port disabled; tcl_port disabled; "
           "telnet_port disabled; reset_config none; init; "
           + GUARD + commands + "; shutdown"]
    with log.open("xb") as stream:
        proc = subprocess.run(cli, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
    if proc.returncode or "Error:" in log.read_text(errors="replace"):
        raise RuntimeError("OpenOCD failed; inspect " + str(log))
    return log.read_text(errors="replace")


def identity(log):
    data = openocd(log, "reset halt; mdw 0x1fff7a10 3; mdw 0x1fff7a10 3; mdw 0x1fff7a10 3; reset run")
    words = re.findall(r"0x1fff7a10:\s*((?:[0-9a-f]{8}\s+){2}[0-9a-f]{8})", data, re.I)
    if len(words) != 3 or words[1].split() != words[2].split():
        raise ValueError("No stable chip UID while halted")
    return words[-1].split()


def symbols(build):
    names = {}
    for line in (build / "symbols.txt").read_text().splitlines():
        f = line.split()
        if len(f) == 4:
            names[f[3]] = (int(f[0], 16), int(f[1], 16))
    binary = (build / "workload.bin").read_bytes()
    model_image = (build / "ccm-init.bin").exists()
    code_base = 0x20000000 if model_image else BASE
    data_base = 0x10000000 if model_image else BASE
    data_size = (build / "ccm-init.bin").stat().st_size if model_image else len(binary)
    sp, reset = struct.unpack_from("<II", binary)
    if (sp != (0x10010000 if model_image else 0x20020000) or reset != (names["Reset_Handler"][0] | 1)
            or not code_base < reset < code_base + len(binary) or code_base + len(binary) > 0x20020000):
        raise ValueError("Invalid SRAM vector table")
    for key in ("evidence", "request"):
        addr, size = names[key]
        if not (data_base + data_size <= addr < addr + size <= sp - 4096):
            raise ValueError("Invalid mailbox address")
    return names


def run_one(build, root, key, run_id, mode, ms, reference, fw_hash, decoder=decode, parameter="nominal_ms", tail=()):
    folder = root / key
    folder.mkdir(exist_ok=True)
    complete = folder / "verified.json"
    if complete.exists():
        record = json.loads(complete.read_text())
        if (record["firmware_sha256"] != fw_hash or record["run_id"] != run_id
                or sha(folder / record["capture"]) != record["capture_sha256"]
                or (tail and list(tail)!=record.get("prior_words"))
                or (reference and mode != 1 and record["reference_cycles"] != reference)):
            raise ValueError("Previously completed measurement has a conflicting identity")
        return record
    attempt = folder / ("attempt-%03d" % (1 + len(list(folder.glob("attempt-*")))))
    attempt.mkdir()
    data = attempt / "mailbox.bin"
    table = symbols(build)
    record = {"run_id": run_id, "mode": mode, parameter: ms, "firmware_sha256": fw_hash}
    saved(attempt / "request.json", dict(record, reference_cycles=reference, extra_request_words=tail))
    # Supply the request after binary verification. DWT/SWD memory is not polled during the window.
    uid = root / "chip.json"
    guard = "reset halt; mdw 0x1fff7a10 3; mem2array uid 32 0x1fff7a10 3; "
    for index, word in enumerate(json.loads(uid.read_text())):
        guard += "if {{$uid({}) != 0x{}}} {{error WRONG_CHIP_UID}}; ".format(index, word)
    req = table["request"][0]
    words=(MAGIC,run_id,mode,ms,reference)+tuple(tail)
    if table["request"][1]!=4*len(words):
        raise ValueError("Firmware request layout differs from the selected image and plan")
    set_args = "".join("mww 0x{:x} 0x{:x}; ".format(req + 4*i, v)
                       for i, v in enumerate(words))
    image = tclpath(build / "workload.bin")
    model_image = (build / "ccm-init.bin").exists()
    if model_image:
        # The model code uses the entire executable SRAM bank. Verify both banks with
        # host byte comparisons before running, without a debugger checksum stub in SRAM.
        load = guard + "proc filebytes {f} {set ch [open $f rb]; set raw [read $ch]; close $ch; return $raw}; "
        parts = [(build / "workload.bin", 0x20000000), (build / "ccm-init.bin", 0x10000000)]
        for src, addr in parts:
            load += "load_image {} {} bin; dump_image {} {} {}; ".format(
                tclpath(src), hex(addr), tclpath(attempt / src.name), hex(addr), src.stat().st_size)
            load += "if {{![string equal [filebytes {}] [filebytes {}]]}} {{error SRAM_CONTENT_MISMATCH}}; ".format(
                tclpath(src), tclpath(attempt / src.name))
    else:
        load = guard + "load_image {0} 0x20004000 bin; verify_image {0} 0x20004000 bin; ".format(image)
    command = (load + set_args + "resume 0x{:x}; wait_halt 12000; ".format(table["Reset_Handler"][0])
               + "dump_image {} 0x{:x} {}; reg pc".format(tclpath(data), *table["evidence"]))
    openocd(attempt / "openocd.log", command, work_size=0 if model_image else 0x2000)
    if model_image and any(sha(src) != sha(attempt / src.name) for src, _ in parts):
        raise ValueError("On-chip model image readback does not match the host image")
    record.update(decoder(data.read_bytes(), run_id, mode, ms, reference))
    record.update(capture=str(data.relative_to(folder)), capture_sha256=sha(data))
    saved(complete, record)
    print("{} completed, {}".format(key, record["counts"]), flush=True)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--plan", choices=("full", "first-sample", "models", "model-controls", "windows",
                                          "layer-calibration","layer-test"), default="full")
    parser.add_argument("--priors",type=Path,help="Frozen service estimates from independent calibration")
    opts = parser.parse_args()
    if not 1 <= opts.rounds <= 10:
        parser.error("invalid number of resets")
    b, root = opts.build.resolve(), opts.output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    table=symbols(b)
    model_image = (b / "ccm-init.bin").exists()
    window_image = (b / "recorded-inputs.json").exists()
    layer_plan=opts.plan in ("layer-calibration","layer-test")
    has_windows=layer_plan or opts.plan=="windows"
    if (model_image != (has_windows or opts.plan in ("models","model-controls")) or window_image != has_windows
            or ("layer_completed" in table) != layer_plan or bool(opts.priors)!=(opts.plan=="layer-test")):
        parser.error("the acquisition plan must match the linked image")
    fw_hash = sha(b / ("workload.elf" if model_image else "workload.bin"))
    decoder, parameter = decode, "nominal_ms"
    tail=()
    if window_image:
        from functools import partial
        from window_analysis import decode_window
        manifest = json.loads((b / "recorded-inputs.json").read_text())
        if sha(b / "recorded-inputs.bin") != manifest["input_sha256"]:
            raise ValueError("Recorded tensor manifest mismatch")
        decoder, parameter = partial(decode_window, manifest=manifest), "segment"
        if layer_plan:
            from layer_analysis import decode_layers, OP_SEQUENCE, TFLM_SEQUENCE
            prior_words=[0]*9
            if opts.priors:
                training=json.loads(opts.priors.read_text())
                if training["firmware_sha256"]!=fw_hash or len(training["words"])!=9:
                    raise ValueError("Service calibration does not match this observer firmware")
                prior_words=training["words"]
            sequence=TFLM_SEQUENCE if "tflm_observed_invoke" in table else OP_SEQUENCE
            decoder=partial(decode_layers,manifest=manifest,priors=prior_words,op_sequence=sequence)
            tail=tuple(prior_words)
    elif opts.plan == "model-controls":
        from analyze import decode_model_control
        decoder = decode_model_control
    keys = list((mode, ms) for mode in (2, 3) for ms in (0, 50, 100, 150, 200))
    controls = [(1,0), (2,0)]
    unique = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    session = root / ("connection-" + unique)
    session.mkdir()
    lock = Path("/home/leon/esp32-pilot/f407-board.lock")
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        chip = identity(session / "identify.log")
        chip_file = root / "chip.json"
        if chip_file.exists() and json.loads(chip_file.read_text()) != chip:
            raise ValueError("Board changed within this batch")
        saved(chip_file, chip)
        baseline = root / "original-flash.bin"
        before = session / "flash-before.bin"
        after = session / "flash-after.bin"
        try:
            openocd(session / "before.log", "reset halt; dump_image {} 0x08000000 0x100000; reset run".format(tclpath(before)))
            if before.stat().st_size != 1048576:
                raise ValueError("Incomplete baseline read")
            if baseline.exists():
                if sha(baseline) != sha(before):
                    raise ValueError("Original flash changed between sessions")
            else:
                before.replace(baseline)
            reference = 0
            expected = []
            for repeat in range(opts.rounds):
                order = keys.copy()
                random.Random(407 + repeat).shuffle(order)
                if layer_plan:
                    order=([(10,0),(11,0)] if opts.plan=="layer-calibration" else [(m,1) for m in (15,16,17,18)])
                    random.Random(407+repeat).shuffle(order)
                elif window_image:
                    order = [(m, s) for m in range(10, 16) for s in range(2)]
                    if repeat:
                        random.Random(407 + repeat).shuffle(order)
                elif opts.plan == "model-controls":
                    order = [(1,0),(3,0)]
                    if repeat % 2:
                        order.reverse()
                elif model_image:
                    order = [(m, 0) for m in range(4, 10)]
                    if repeat:
                        random.Random(407 + repeat).shuffle(order)
                elif repeat == 0:
                    order = controls + [x for x in order if x != (2,0)]
                else:
                    order.insert(0, (1,0))
                for mode, ms in order:
                    if opts.plan == "first-sample" and (repeat or mode != 1):
                        continue
                    names = ("","adc","fifo","preempt","har","asc","dual","adc-asc","tx-har","tx-asc",
                             "har-window","asc-window","native","history","tx-native","tx-history",
                             "os-history","layer-visible","first-boundary")
                    name = "r{}-{}-{}".format(repeat + 1, names[mode], ms)
                    run_id = (repeat + 1)*10000 + mode*1000 + ms
                    result = run_one(b, root, name, run_id, mode, ms, 0 if mode == 1 else reference, fw_hash,
                                     decoder, parameter, tail)
                    if mode == 2 and ms == 0 and repeat == 0:
                        reference = result["reference_cycles"]
                    expected.append(name)
            saved(root / ("completed-" + opts.plan + ".json"),
                  {"runs": expected, "firmware_sha256": fw_hash, "reference_cycles": reference})
        finally:
            try:
                openocd(session / "after.log", "reset halt; dump_image {} 0x08000000 0x100000; reset run".format(tclpath(after)))
                if not baseline.is_file() or sha(after) != sha(baseline):
                    raise RuntimeError("Could not confirm original flash identity")
                saved(session / "restored.json", {"original_sha256": sha(baseline), "final_sha256": sha(after),
                                                   "returned_to_original_reset_vector": True})
            finally:
                if not (session / "restored.json").exists():
                    openocd(session / "reset-recovery.log", "reset run")


if __name__ == "__main__":
    main()
