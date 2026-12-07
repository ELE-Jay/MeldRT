"""Extend the F407 confidence trial at four contention phases on leon."""

import argparse
from contextlib import ExitStack
from pathlib import Path
import random

from acquire import saved, sha
from confidence_trial import INPUTS, MOTION, collect, make_plan
from scheduler_trial import board_session, freeze, read, reference_data, require


GAPS = (6000, 12000, 20000, 28000)
REPORT_LIMIT = 38000
RESETS = (1, 2, 3)
FIXED = ("motion-first", "report-first")
POLICIES = FIXED + ("app-bit", "hidden", "bit")


def outcomes(record):
    return (record["report_us"] <= REPORT_LIMIT, record["motion_us"] <= MOTION,
            record["uart_late"] == 0)


def order(gap, *, calibration):
    cases = [(i, 0, policy) for i in (0, 1) for policy in FIXED] if calibration else []
    if not calibration:
        for reset in RESETS:
            block = [(i, reset, policy) for i in (2, 3) for policy in POLICIES]
            random.Random(1204+gap+reset).shuffle(block)
            cases.extend(block)
    first_id = 1100000+gap*10+(0 if calibration else 100)
    return [dict(id=first_id+n, input=i, reset=reset, policy=policy, gap=gap, limit=REPORT_LIMIT)
            for n, (i, reset, policy) in enumerate(cases)]


def tune(rows):
    def score(policy):
        status = [outcomes(row) for row in rows if row["policy"] == policy]
        return sum(map(all, status)), sum(map(sum, status))
    return max(FIXED, key=score)


def summary(rows, tuned, result_dir):
    paired = []
    for gap in GAPS:
        for index in (2, 3):
            for reset in RESETS:
                records = {r["policy"]: r for r in rows if
                           (r["gap"], r["input"], r["reset"]) == (gap, index, reset)}
                require(set(records) == set(POLICIES), "Missing held-out match")
                require(len({r["branch"] for r in records.values()}) == 1, "Mismatched model branch")
                status = {policy: list(outcomes(r)) for policy, r in records.items()}
                status["tuned-native"] = status[tuned[gap]]
                paired.append(dict(gap=gap, source=INPUTS[index], reset=reset,
                                   branch=records["bit"]["branch"], outcomes=status))
    groups = []
    for gap in (None,) + GAPS:
        cases = [row for row in paired if gap is None or row["gap"] == gap]
        for policy in ("tuned-native",) + POLICIES:
            flags = [r["outcomes"][policy] for r in cases]
            groups.append(dict(gap=gap, policy=policy, pairs=len(flags), joint=sum(map(all, flags)),
                               report=sum(f[0] for f in flags), motion=sum(f[1] for f in flags),
                               uart=sum(f[2] for f in flags)))
    comparisons = []
    for before, after in (("tuned-native", "app-bit"), ("motion-first", "app-bit"),
                          ("hidden", "bit"), ("tuned-native", "bit")):
        matched = [(all(p["outcomes"][before]), all(p["outcomes"][after])) for p in paired]
        comparisons.append(dict(before=before, after=after, pairs=len(matched),
                                gains=matched.count((False, True)), losses=matched.count((True, False))))
    saved(result_dir/"summary.json",dict(groups=groups,paired=paired,rows=rows,comparisons=comparisons,
                                         protocol_sha256=sha(result_dir/"protocol.json")))
    print([g for g in groups if g["gap"] is None],flush=True)
    print(comparisons,flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    parser.add_argument("action",choices=("run","replay"))
    args = parser.parse_args()
    base = args.base.resolve()
    require(Path("/home/leon/esp32-pilot") in base.parents, "Use the persistent leon evidence root")
    inputs = read(base/"build/f4-recorded-v1/recorded-inputs.json")
    _, gold = reference_data(base,inputs)
    parent = make_plan(base,inputs)
    previous = read(base/"runs/f4-joint-deadline-v1/protocol.json")
    old_gaps = {cell["gap"] for cell in parent["order"]} | set(previous["gap_us"])
    require(old_gaps.isdisjoint(GAPS), "The expanded phases already have confidence-trial evidence")
    config = {key:parent[key] for key in ("images","inputs","prior_us","uid","original_flash")}
    root=base/"runs/f4-gate-expanded-v1"
    root.mkdir(exist_ok=True)
    freeze(root/"protocol.json", dict(config,gaps_us=list(GAPS),test_resets=list(RESETS),
           report_deadline_us=REPORT_LIMIT,motion_deadline_us=MOTION,uart_deadline_us=20000,
           calibration_inputs=list(INPUTS[:2]),test_inputs=list(INPUTS[2:]),policies=list(POLICIES),
           criterion="First report and independent motion complete by deadline; all 100 board UART "
                     "transmissions meet 20 ms. Select the native priority on calibration inputs only.",
           design="An earlier motion release, the first UART collision, then two points between UART "
                  "releases. Reuse the 38 ms tight budget and the registered inference models."))
    offline=args.action=="replay"
    rows, selected = [], {}
    with ExitStack() as stack:
        if not offline:
            stack.enter_context(board_session(root,config["original_flash"],config["uid"]))
        for gap in GAPS:
            phase=root/f"gap-{gap}"
            phase.mkdir(exist_ok=True)
            freeze(phase/"chip.json",config["uid"])
            calibration=order(gap,calibration=True)
            evaluation=order(gap,calibration=False)
            freeze(phase/"collection-order.json",calibration+evaluation)
            training=collect(base,phase,dict(config,order=calibration),inputs,gold,offline)
            selected[gap]=tune(training)
            freeze(phase/"native-selection.json",dict(policy=selected[gap],
                   sources=[r["capture"] for r in training]))
            rows.extend(collect(base,phase,dict(config,order=evaluation),inputs,gold,offline))
    exits=sorted(root.glob("connection-*/restored.json"))
    require(exits and all(read(r)["flash_sha256"] == sha(r.parent/"after.bin") ==
                          config["original_flash"] for r in exits),"Original Flash not confirmed")
    summary(rows,selected,root)


if __name__=="__main__":
    main()
