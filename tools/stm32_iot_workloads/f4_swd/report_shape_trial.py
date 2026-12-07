"""Run or replay a paired report-composition experiment in the F407 SRAM harness on leon."""
import argparse
from collections import Counter, defaultdict
from functools import partial
from pathlib import Path
import random
from statistics import median
import struct
import subprocess

from acquire import run_one, saved, sha
from scheduler_trial import (INFO_ECHO, INFO_POINT, TRIAL_BYTES, board_session, decode_trial,
                             freeze, read, reference_data, require, shifted)
from layer_analysis import OP_SEQUENCE

TRIAL_SIZE = TRIAL_BYTES + INFO_ECHO.size + 35 * INFO_POINT.size
REPORT = struct.Struct("<31I")
POLICIES = ("pooled", "type", "operator")
MODES = {"motion-priority":19, "audio-priority":20, "pooled":24, "type":24, "operator":25}
GAP = 12000
MOTION_LIMIT = 5000
LIMITS = (35000, 38000)


def request_words(policy, shape, gap, limit, priors):
    motion_cost, audio_cost, *remaining = priors
    if policy in ("motion-priority", "audio-priority"):
        return (gap, MOTION_LIMIT, limit, motion_cost, *([0]*7), shape)
    tail_cost = shape * motion_cost
    if policy == "operator":
        return (gap, MOTION_LIMIT, limit, motion_cost, *(v + tail_cost for v in remaining), 0, shape)
    extra = (motion_cost + 1) // 2 if policy == "pooled" else tail_cost
    return (gap, MOTION_LIMIT, limit, motion_cost, *([0] * 7), audio_cost + extra, shape)


def plan_for(base, build, inputs):
    prior = base / "runs/f4-information-v1/protocol.json"
    calibration = read(prior)
    required = ("recorded-inputs.bin", "recorded-inputs.json", "window_inputs.h")
    require(all(sha(build/n) == sha(base/"build/f4-recorded-v1"/n) for n in required), "Stimulus mismatch")
    for name in ("SHA256SUMS", "source-sha256.txt"):
        subprocess.run(["sha256sum", "--status", "-c", name], cwd=build, check=True)
    require(calibration["stimulus_sha256"] == sha(build/"recorded-inputs.json"), "Different stimulus")
    require([(j["model"], j["source_id"]) for j in inputs["segments"][0]["jobs"]][::3] ==
            [("har", 17), ("har", 19)], "Earlier cached motion tensors changed")
    order = []
    for reset in (1, 2, 3):
        for shape in (0, 1):
            order.append((reset, shape, 64000, LIMITS[0], "type"))
    for reset in (1, 2, 3):
        cells = [(shape, limit) for shape in (0, 1) for limit in LIMITS]
        random.Random(1343 + reset).shuffle(cells)
        for index, (shape, limit) in enumerate(cells):
            offset = (shape + LIMITS.index(limit) + reset) % 3
            for policy in POLICIES[offset:] + POLICIES[:offset]:
                order.append((reset, shape, GAP, limit, policy))
    return dict(firmware=sha(build/"workload.elf"), image_data=[sha(build/f) for f in required],
                prior_protocol=sha(prior), prior_us=calibration["prior_us"], chip=calibration["uid"],
                original_flash=calibration["original_flash"],
                rationale="Round-one archived 12 ms gap, 5 ms motion deadline. 35 ms report budget separates predicted actions at the first checkpoint for single vs joint reports; 38 ms is a looser control. Diagnostic conditions, selected before these runs.",
                design="Equal frequency of audio-only and audio plus a buffered HAR tensor; the independent foreground motion request remains present. Same cut points in ASC, atomic optional HAR tail. Same declared deadlines, input tensors, priorities, UART and image in all arms. Pooled gets no report type, type knows the extra whole-HAR cost, operator adds that same cost to the measured layer remainder.",
                endpoints="Entire report returned (including optional inference); foreground motion network return; physical TX complete. 64 ms phase offset checks individual feasibility on the same image and UART schedule. Three independent resets per cell, tensors repeated.",
                discovery_capture=sha(base/"runs/f4-information-v1/r1-gap12000-motion5000-arm24/verified.json"),
                order=[dict(reset=r, shape=s, gap=g, limit=l, policy=p, run_id=920001+i)
                       for i, (r,s,g,l,p) in enumerate(order)])


def decode(raw, run_id, mode, segment, reference, *, manifest, gold, words, inputs):
    base_size = TRIAL_BYTES if mode in (19, 20) else TRIAL_SIZE
    require(len(raw) == base_size+4+5*REPORT.size, "Wrong report observer ABI")
    shape, = struct.unpack_from("<I", raw, base_size)
    require(shape == words[-1], "Incorrect report shape")
    record = decode_trial(raw[:base_size], run_id, mode, segment, reference,
                          manifest=manifest, words=words[:-1], gold=gold)
    reports = []
    jobs = record["jobs"]
    for i in range(5):
        block = REPORT.unpack_from(raw, base_size + 4 + i*REPORT.size)
        if i >= len(jobs) or jobs[i]["model"] != "asc":
            require(not any(block), "Unexpected report on non-audio slot")
            continue
        j = jobs[i]
        done, source, count = block[:3]
        require(j["end"] <= done < j["due"] + 65000, "Bad report commit time")
        extra = None
        if shape:
            cached = inputs["segments"][0]["jobs"][0 if i == 0 else 3]
            start, end, batches, witness = block[15:19]
            require(source == cached["source_id"] and witness == cached["fnv"] and batches == 1,
                    "Cached motion input or batch changed")
            require(list(block[19:24]) == gold["har",source] and not any(block[24:]),
                    "Cached motion return differs from independent isolated control")
            require(j["end"] <= start < end <= done and count == len(OP_SEQUENCE["har"]), "Tail timing")
            previous = start
            for layer, op in enumerate(OP_SEQUENCE["har"]):
                actual, begin, finish = block[3+layer*3:6+layer*3]
                require(actual == op and previous <= begin <= finish <= end, "Wrong cached motion operator")
                previous = finish
            extra = dict(source=source, start=start, end=end)
            require(all(m["end"] <= start or end <= m["chosen"] for m in jobs if m["model"] == "har"),
                    "Concurrent use of the same motion network instance")
        else:
            require(not any(block[1:]), "Unrequested computation")
        reports.append(dict(source=j["source_id"], due=j["due"], done=done, tail=extra))
    require(len(reports) == 2, "Missing report")
    record.update(reports=reports, prior_words=list(words))
    return record


def collect(base, root, build, plan, inputs, gold, *, offline):
    results = []
    for c in plan["order"]:
        policy, shape = c["policy"], c["shape"]
        mode = MODES[policy]
        key = 'r{reset}-gap{gap}-shape{shape}-limit{limit}-{policy}'.format(**c)
        folder = root/key
        words = request_words(policy, shape, c["gap"], c["limit"], plan["prior_us"])
        decoder = partial(decode, manifest=shifted(inputs,1,c["gap"]), gold=gold, words=words, inputs=inputs)
        if not (folder/"verified.json").exists() and not offline:
            run_one(build, root, key, c["run_id"], mode, 1, 0, plan["firmware"], decoder, "segment", words)
        receipt = read(folder/"verified.json")
        capture = folder/receipt["capture"]
        require(receipt["mode"] == mode and receipt["run_id"] == c["run_id"] and
                sha(capture) == receipt["capture_sha256"] and receipt["firmware_sha256"] == plan["firmware"],
                "Capture identity changed")
        request = read(capture.parent/"request.json")
        require(request["extra_request_words"] == list(words) and request["run_id"] == c["run_id"],
                "Request readback differs")
        for name in ("workload.bin", "ccm-init.bin"):
            require(sha(build/name) == sha(capture.parent/name), "SRAM readback differs")
        verified = decoder(capture.read_bytes(), c["run_id"], mode, 1, 0)
        require(all(receipt[k] == v for k,v in verified.items()), "Stored and replayed results disagree")
        results.append((c, verified))
    return results


def report(root, results):
    rows = []
    by_cell = defaultdict(list)
    for c, rec in results:
        report_job = rec["reports"][0]
        motion = next(j for j in rec["jobs"] if j["model"] == "har")
        report_us = report_job["done"]-report_job["due"]
        motion_us = motion["end"]-motion["due"]
        row = dict(**c, report_us=report_us, motion_us=motion_us, report_late=report_us>c["limit"],
                   motion_late=motion_us>MOTION_LIMIT, tx_late=rec["tx_late"],
                   tx_frames=rec["counts"]["board_uart_frames"],
                   choices=[(d["layer"],d["decision"]) for d in rec["decisions"]])
        rows.append(row)
        by_cell[c["shape"],c["gap"],c["limit"],c["policy"]].append(row)
    require(len(rows) == 42 and all(len(v) == 3 for v in by_cell.values()), "Unbalanced cohort")
    lines = ["# Report type and operator forecasts on the F407", "",
             "Times are release to return in ms (median of three resets, focal pair). Each paired cell uses the same tensors.",
             "", "| Cached motion | Gap (ms) | Report limit (ms) | Information | Report | Motion | Late report, motion |",
             "|---:|---:|---:|---|---:|---:|---|"]
    for (shape,gap,limit,policy),group in sorted(by_cell.items()):
        m = lambda k: median(x[k] for x in group)/1000
        lines.append(f"| {shape} | {gap/1000:g} | {limit/1000:g} | {policy} | {m('report_us'):.3f} | {m('motion_us'):.3f} | {sum(x['report_late'] for x in group)}, {sum(x['motion_late'] for x in group)} |")
    pairs = defaultdict(dict)
    for row in rows:
        if row["gap"] == GAP:
            pairs[row["shape"],row["limit"],row["reset"]][row["policy"]] = row
        else:
            require(not row["choices"], "Feasibility control contained model contention")
    comparisons = []
    for old,new in (("pooled","type"),("type","operator")):
        changes = Counter()
        for arms in pairs.values():
            a,b = arms[old],arms[new]
            changes["decision_sequences_changed"] += (a["choices"] != b["choices"])
            changes["first_decisions_changed"] += a["choices"][0] != b["choices"][0]
            changes["fewer_misses"] += sum((a["motion_late"],a["report_late"])) > sum((b["motion_late"],b["report_late"]))
            changes["more_misses"] += sum((a["motion_late"],a["report_late"])) < sum((b["motion_late"],b["report_late"]))
        comparisons.append(dict(before=old,after=new,pairs=len(pairs),**changes))
    summary=dict(rows=rows, comparisons=comparisons, uart_late=sum(r["tx_late"] for r in rows),
                 uart_frames=sum(r["tx_frames"] for r in rows), protocol_sha256=sha(root/"protocol.json"))
    saved(root/"summary.json",summary)
    lines+=["",str(comparisons),"",f"UART late: {summary['uart_late']} / {summary['uart_frames']}"]
    (root/"RESULTS.md").write_text("\n".join(lines)+"\n")
    print("\n".join(lines),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    parser.add_argument("action",choices=("freeze","run","replay"))
    a=parser.parse_args()
    base=a.base.resolve()
    build=base/"build/f4-report-shape-v1"
    root=base/"runs/f4-report-shape-v1"
    root.mkdir(exist_ok=True)
    inputs=read(build/"recorded-inputs.json")
    _, gold=reference_data(base, inputs)
    plan=plan_for(base,build,inputs)
    freeze(root/"protocol.json",plan)
    if a.action == "freeze":
        return
    if a.action == "run":
        with board_session(root,plan["original_flash"],plan["chip"]):
            collect(base,root,build,plan,inputs,gold,offline=False)
    restored=sorted(root.glob("connection-*/restored.json"))
    require(restored and all(read(r)["flash_sha256"] == sha(r.parent/"after.bin") == plan["original_flash"]
                             for r in restored), "Missing Flash restoration check")
    report(root,collect(base,root,build,plan,inputs,gold,offline=True))


if __name__=="__main__":
    main()
