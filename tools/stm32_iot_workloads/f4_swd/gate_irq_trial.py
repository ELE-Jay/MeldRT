"""Repeat the frozen confidence task with interrupt-driven UART on leon."""

import argparse
from contextlib import ExitStack
from pathlib import Path
import random
import socket
import subprocess

from confidence_trial import INPUTS, collect
from scale_deadline_trial import GAPS, RESETS, REPORT_LIMIT, outcomes
from scheduler_trial import board_session, freeze, read, reference_data, require, sha


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("base", type=Path)
    p.add_argument("build", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("action", choices=("run","replay"))
    p.add_argument("--meldrt", action="store_true")
    p.add_argument("--uart-reserve-us", type=int, default=200)
    opts = p.parse_args()
    base, build, root = (path.resolve() for path in (opts.base,opts.build,opts.output))
    require(socket.gethostname().split(".")[0] == "leon" and
            all(Path("/home/leon/esp32-pilot") in path.parents for path in (base,build,root)),
            "Use the persistent experiment host")
    require(0 <= opts.uart_reserve_us <= 20000, "Invalid CPU reserve")
    for name in ("source-sha256.txt","SHA256SUMS"):
        subprocess.run(["sha256sum","--status","-c",name],cwd=build,check=True)
    symbols = (build / "symbols.txt").read_text()
    require("uart_irq" in symbols and ("meldrt_notify_at_priority" in symbols) == opts.meldrt,
            "Build does not contain the registered interrupt or scheduling path")
    original = base / "runs/f4-gate-expanded-v1"
    previous = read(original / "protocol.json")
    require(sha(original / "protocol.json") == read(original/"summary.json")["protocol_sha256"],
            "Archived experiment changed")
    stimulus = base / "build/f4-recorded-v1/recorded-inputs.json"
    require(sha(stimulus) == previous["inputs"], "Archived model input changed")
    for name in ("recorded-inputs.bin","recorded-inputs.json","window_inputs.h"):
        require(sha(build/name) == sha(stimulus.parent/name), "Build has a different input")
    inputs = read(stimulus)
    _, gold = reference_data(base, inputs)
    order = []
    for gap in GAPS:
        fixed = read(original / f"gap-{gap}/native-selection.json")["policy"]
        require(fixed == "motion-first", "Registered native policy differs")
        for reset in RESETS:
            pairs = [(i,policy) for i in (2,3) for policy in ((fixed,"app-bit") if opts.meldrt else (fixed,))]
            random.Random(gap + reset).shuffle(pairs)
            for index, policy in pairs:
                order.append(dict(id=1400000+len(order), input=index, reset=reset, policy=policy,
                                  gap=gap, limit=REPORT_LIMIT))
    plan = dict(order=order,images=dict(stock=sha(build/"workload.elf")),inputs=sha(stimulus),
                uid=previous["uid"],original_flash=previous["original_flash"],prior_us=previous["prior_us"],
                uart="USART2 TX-ready and transmission-complete interrupts",
                kernel="MeldRT" if opts.meldrt else "FreeRTOS",
                uart_reserve_us=opts.uart_reserve_us if opts.meldrt else None,
                prior_protocol=sha(original/"protocol.json"),
                decision_rule="For visible reports, use measured CPU past the gate plus calibrated ASC "
                              "and the optional HAR continuation. At motion release, minimize predicted "
                              "misses over the two orders with an allowance for UART. Break ties by deadline."
                              if opts.meldrt else None)
    root.mkdir(parents=True,exist_ok=True)
    freeze(root / "protocol.json",plan)
    freeze(root / "chip.json",plan["uid"])
    offline = opts.action == "replay"
    with ExitStack() as stack:
        if not offline:
            stack.enter_context(board_session(root,plan["original_flash"],plan["uid"]))
        rows = collect(base,root,plan,inputs,gold,offline,build_override=build,
                       meldrt=opts.meldrt,uart_reserve=opts.uart_reserve_us)
    restores = list(root.glob("connection-*/restored.json"))
    require(restores and all(read(path)["flash_sha256"] == sha(path.parent/"after.bin") ==
                             plan["original_flash"] for path in restores),"Original flash identity differs")
    policies = sorted({row["policy"] for row in rows})
    groups = {}
    for policy in policies:
        cases = [row for row in rows if row["policy"] == policy]
        passed = list(map(outcomes,cases))
        require(len(passed) == 24, "Incomplete registered cohort")
        groups[policy] = dict(report=sum(p[0] for p in passed),motion=sum(p[1] for p in passed),
                              uart=sum(p[2] for p in passed),joint=sum(map(all,passed)),resets=len(passed))
    freeze(root / "summary.json",dict(groups=groups,rows=rows,protocol_sha256=sha(root/"protocol.json")))
    print(groups,flush=True)


if __name__ == "__main__":
    main()
