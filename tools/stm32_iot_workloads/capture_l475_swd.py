"""Run one native FP-AI-SENSING1 sensor workload over ST-LINK on leon."""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import secrets
import struct
import subprocess

from model_events import parse_trace


MODES = {"har": (1, {"har_ign"}), "asc": (2, {"asc"}), "dual": (3, {"har_ign", "asc"})}
HEADER = struct.Struct("<15I")
MAILBOX_BYTES = HEADER.size + 16 * 16
SRAM2 = 0x10000000


def tcl_path(path):
    value = str(path.resolve())
    if any(c in value for c in "{}\r\n"):
        raise ValueError("Unsupported OpenOCD path")
    return "{" + value + "}"


def mailbox_address(build):
    symbols = subprocess.check_output(["arm-none-eabi-nm", "-S", str(build / "SENSING1.elf")]).decode()
    match = re.search(r"(?m)^([0-9a-f]+) ([0-9a-f]+) [Bb] mt_swd_mailbox$", symbols)
    if not match:
        raise ValueError("Build does not contain the SWD control mailbox")
    address, size = (int(x, 16) for x in match.groups())
    if size != MAILBOX_BYTES or not 0x20000000 <= address <= 0x20018000 - size:
        raise ValueError("Unexpected L475 mailbox layout")
    return address


def collect(args, address, mode, nonce, image, out):
    cli = ["openocd", "-f", "interface/{}.cfg".format(args.probe)]
    if args.serial:
        if not re.fullmatch("[a-zA-Z0-9-]+", args.serial):
            raise ValueError("Unsupported probe serial")
        cli += ["-c", "hla_serial " + args.serial]
    # Compare the entire installed application before resetting or writing the request.
    # The only writes are to the verified application's three SRAM mailbox fields.
    script = """
        gdb_port disabled; tcl_port disabled; telnet_port disabled; reset_config none
        init
        mem2array chip 32 0xe0042000 1
        if {($chip(0) & 0xfff) != 0x415} {error WRONG_MCU}
        proc bytes {f} {set ch [open $f rb]; set raw [read $ch]; close $ch; return $raw}
        proc word {a} {mem2array value 32 $a 1; return $value(0)}
        exec_capture
        shutdown
    """
    action = [
        "dump_image {} 0x08004000 {}".format(tcl_path(out / "installed-app.bin"), image.stat().st_size),
        "if {![string equal [bytes %s] [bytes %s]]} {error WRONG_FIRMWARE}" %
        (tcl_path(image), tcl_path(out / "installed-app.bin")),
        "reset run", "sleep 200",
        "set a {}".format(address),
        "for {set i 0} {$i < 150} {incr i} {"
        "if {[word $a] == 0x4d544c34 && [word [expr {$a+4}]] == 1 && "
        "[word [expr {$a+8}]] == 1 && [word [expr {$a+12}]] == 0} {break}; sleep 100}",
        "if {$i == 150} {error CONSOLE_NOT_READY}",
        "mww {} {}".format(address + 16, mode),
        "mww {} {}".format(address + 20, args.seconds * 1000),
        "mww {} {}".format(address + 12, nonce),
        "sleep {}".format(args.seconds * 1000 + 500),
        "for {set i 0} {$i < 100} {incr i} {set stage [word [expr {$a+8}]]; "
        "if {$stage == 3 || $stage >= 90} {break}; sleep 100}",
        "dump_image {} {} {}".format(tcl_path(out / "mailbox.bin"), address, MAILBOX_BYTES),
        "if {$stage != 3} {error NATIVE_WORKLOAD_DID_NOT_FINISH}",
        "set count [word [expr {$a+32}]]",
        "if {[word [expr {$a+24}]] != %d || [word [expr {$a+28}]] != 0x10000000 "
        "|| $count < 1 || $count > 2500} {error INVALID_TRACE}" % nonce,
        "dump_image {} 0x10000000 [expr {{$count*12}}]".format(tcl_path(out / "events.bin")),
    ]
    cli += ["-c", "set WORKAREASIZE 0", "-f", "target/stm32l4x.cfg",
            "-c", script.replace("exec_capture", "\n".join(action))]
    with (out / "openocd.log").open("xb") as log:
        result = subprocess.run(cli, stdout=log, stderr=subprocess.STDOUT, timeout=args.seconds + 55)
    if result.returncode or "Error:" in (out / "openocd.log").read_text(errors="replace"):
        raise RuntimeError("Capture failed. See " + str(out / "openocd.log"))


def decode(box, raw, case, nonce, ms, out):
    if len(box) != MAILBOX_BYTES:
        raise ValueError("Incomplete mailbox")
    magic, version, stage, requested, mode, duration, echo, addr, count, loss, motion, cols, pcm, rep, nt = HEADER.unpack_from(box)
    expected_mode, models = MODES[case]
    if (magic, version, stage, requested, mode, duration, echo, addr) != (
            0x4d544c34, 1, 3, nonce, expected_mode, ms, nonce, SRAM2):
        raise ValueError("The completed trace belongs to a different request")
    if not 0 < count <= 2500 or len(raw) != count * 12 or not 0 < nt <= 16:
        raise ValueError("Invalid event or task count")
    lines = ["MT HEADER {} {} {} {} {} {}".format(count, loss, motion, cols, pcm, rep)]
    for i in range(nt):
        start = HEADER.size + 16 * i
        name = box[start:start + 16].split(b"\0", 1)[0].decode("ascii")
        if not re.fullmatch("[ -~]+", name):
            raise ValueError("Invalid task name")
        lines.append("MT TASK {} {}".format(i, name))
    lines.extend("MT E {} {} {}".format(*event) for event in struct.iter_unpack("<3I", raw))
    lines.append("MT DUMP COMPLETE")
    return parse_trace("\r\n".join(lines).encode("ascii"), out, models)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("case", choices=sorted(MODES))
    parser.add_argument("out", type=Path)
    parser.add_argument("--seconds", type=int, choices=range(1, 16), default=4)
    parser.add_argument("--probe", choices=("stlink-v2-1", "stlink-v2"), default="stlink-v2-1")
    parser.add_argument("--serial")
    args = parser.parse_args()
    image = args.build / "SENSING1.bin"
    address = mailbox_address(args.build)
    args.out.mkdir(parents=True, exist_ok=False)
    nonce = secrets.randbelow(0x7ffffffe) + 1
    result = {"case": args.case, "seconds": args.seconds, "nonce": nonce,
              "firmware_sha256": hashlib.sha256(image.read_bytes()).hexdigest(), "status": "attempt"}
    session = args.out / "session.json"
    session.write_text(json.dumps(result, indent=2) + "\n")
    with (Path.home() / "esp32-pilot/f407-board.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        collect(args, address, MODES[args.case][0], nonce, image, args.out)
    report = decode((args.out / "mailbox.bin").read_bytes(), (args.out / "events.bin").read_bytes(),
                    args.case, nonce, args.seconds * 1000, args.out)
    (args.out / "model-summary.json").write_text(json.dumps(report, indent=2) + "\n")
    keys = ["har" if m == "har_ign" else m for m in MODES[args.case][1]]
    complete = report["status"] == "decoded" and all(report[k]["successful_returns"] for k in keys)
    result["status"] = "captured" if complete else "incomplete"
    session.write_text(json.dumps(result, indent=2) + "\n")
    if not complete:
        raise SystemExit("Trace retained; inspect overflow and model return counts")


if __name__ == "__main__":
    main()
