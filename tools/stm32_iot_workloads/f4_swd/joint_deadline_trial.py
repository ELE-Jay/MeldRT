"""Compare deadline attainment using the archived confidence-report firmware."""

import argparse
import random
from contextlib import ExitStack
from pathlib import Path
from statistics import median

from acquire import saved, sha
from confidence_trial import INPUTS, MOTION, collect, make_plan
from scheduler_trial import board_session, freeze, read, reference_data, require


GAPS = (8000, 24000)
REPORT_LIMIT = 41000
RESETS = 3
NATIVE = ("motion-first", "report-first")
ARMS = ("native", "hidden", "bit")


def passes(row):
    return (row["report_us"] <= REPORT_LIMIT, row["motion_us"] <= MOTION,
            row["uart_late"] == 0)


def make_order(gap, start, cases):
    return [dict(id=start+index, input=window, reset=reset, policy=policy,
                 limit=REPORT_LIMIT, gap=gap)
            for index, (window, reset, policy) in enumerate(cases)]


def tune(rows):
    def score(policy):
        outcomes = [passes(row) for row in rows if row["policy"] == policy]
        return sum(map(all, outcomes)), sum(map(sum, outcomes))

    # NATIVE order breaks ties in favor of the already-established motion priority.
    return max(NATIVE, key=score)


def schedule(gap, selected):
    cases = []
    for reset in range(1, RESETS+1):
        block = [(index, reset, selected if arm == "native" else arm)
                 for index in (2, 3) for arm in ARMS]
        random.Random(gap+reset).shuffle(block)
        cases.extend(block)
    return make_order(gap, 974000+gap, cases)


def summarize(rows, selected, root):
    groups = []
    for gap in GAPS:
        for arm in ARMS:
            policy = selected[gap] if arm == "native" else arm
            subset = [r for r in rows if r["gap"] == gap and r["policy"] == policy]
            require(len(subset) == 2*RESETS, "Missing held-out reset")
            outcomes = [passes(row) for row in subset]
            groups.append(dict(gap_us=gap, arm=arm, policy=policy, resets=len(subset),
                               report_ontime=sum(p[0] for p in outcomes),
                               motion_ontime=sum(p[1] for p in outcomes),
                               communication_ontime=sum(p[2] for p in outcomes),
                               joint_ontime=sum(map(all, outcomes)),
                               uart_late=sum(r["uart_late"] for r in subset),
                               uart_frames=sum(r["uart"] for r in subset),
                               report_median_us=median(r["report_us"] for r in subset),
                               motion_median_us=median(r["motion_us"] for r in subset)))
    paired = []
    for gap in GAPS:
        for window in (2, 3):
            for reset in range(1, RESETS+1):
                trio = {r["policy"]: r for r in rows if
                        (r["gap"], r["input"], r["reset"]) == (gap, window, reset)}
                require(len(trio) == 3 and len({r["branch"] for r in trio.values()}) == 1,
                        "The three arms have different branch outcomes or inputs")
                paired.append(dict(gap_us=gap, source=INPUTS[window], reset=reset,
                                   branch=trio["bit"]["branch"],
                                   native=all(passes(trio[selected[gap]])),
                                   hidden=all(passes(trio["hidden"])),
                                   bit=all(passes(trio["bit"]))))
    saved(root/"summary.json", dict(groups=groups, paired=paired, held_out=rows,
                                    protocol_sha256=sha(root/"protocol.json")))
    for arm in ARMS:
        print(f"{arm}: {sum(p[arm] for p in paired)}/{len(paired)} jointly on time", flush=True)
    for comparator in ("native", "hidden"):
        gains = sum(p["bit"] and not p[comparator] for p in paired)
        losses = sum(p[comparator] and not p["bit"] for p in paired)
        print(f"bit versus {comparator}: {gains} gains, {losses} losses", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("action", choices=("freeze", "run", "replay"))
    args = parser.parse_args()
    base = args.base.resolve()
    root = base/"runs/f4-joint-deadline-v1"
    root.mkdir(exist_ok=True)
    inputs = read(base/"build/f4-recorded-v1/recorded-inputs.json")
    _, gold = reference_data(base, inputs)
    parent = make_plan(base, inputs)
    trial = {key: parent[key] for key in ("images", "inputs", "prior_us", "uid", "original_flash")}
    protocol = dict(trial, gap_us=list(GAPS), report_deadline_us=REPORT_LIMIT, motion_deadline_us=MOTION,
                    uart_deadline_us=20000, calibration_sources=list(INPUTS[:2]), test_sources=list(INPUTS[2:]),
                    test_resets=RESETS, native_candidates=list(NATIVE), arms=list(ARMS),
                    parent_sha256=sha(base/"runs/f4-gate-v1/protocol.json"),
                    primary="First report and independent motion meet their deadlines and all 100 "
                            "UART frames meet 20 ms on the board. Report tails and all outputs verified.",
                    design="New phases from the archived scheduler sensitivity study, existing 41 ms "
                           "report budget. Select native fixed priority per phase using the other "
                           "two recorded inputs before evaluating. Same kernel rule for hidden and bit.")
    freeze(root/"protocol.json", protocol)
    if args.action == "freeze":
        return
    offline = args.action == "replay"
    rows, baseline = [], {}
    for gap in GAPS:
        folder = root/f"gap-{gap}"
        folder.mkdir(exist_ok=True)
        calibration = make_order(gap, 970000+gap, ((i, 0, p) for i in (0, 1) for p in NATIVE))
        freeze(folder/"calibration.json", calibration)
        with ExitStack() as stack:
            if not offline:
                stack.enter_context(board_session(folder, trial["original_flash"], trial["uid"]))
            training = collect(base, folder, dict(trial, order=calibration), inputs, gold, offline)
            selected = tune(training)
            baseline[gap] = selected
            order = schedule(gap, selected)
            evidence = [dict(id=r["id"], capture_sha256=r["capture"], ontime=list(passes(r)))
                        for r in training]
            freeze(folder/"selection.json", dict(chosen=selected, calibration=evidence, order=order))
            rows.extend(collect(base, folder, dict(trial, order=order), inputs, gold, offline))
        restored = sorted(folder.glob("connection-*/restored.json"))
        require(restored and all(read(r)["flash_sha256"] == sha(r.parent/"after.bin") ==
                                 trial["original_flash"] for r in restored),
                "Original Flash not confirmed")
    summarize(rows, baseline, root)


if __name__ == "__main__":
    main()
