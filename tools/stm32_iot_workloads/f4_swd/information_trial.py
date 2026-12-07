"""Compare three information settings in one kernel image on the STM32F4."""
import argparse
from collections import Counter
from functools import partial
from pathlib import Path
import random
from statistics import median
import subprocess

from acquire import run_one, saved, sha, symbols
from scheduler_trial import (PERIODS, board_session, decode_trial, freeze,
                             inputs_and_plan, read, require, shifted)

ARMS = {23: "deadlines", 24: "whole-model history", 25: "operator history"}
GAPS = (4000, 12000, 20000, 28000)
MOTION_LIMITS = (5000, 10000, 20000)
AUDIO_LIMIT = 32000


def freeze_experiment(base, root, build):
    previous = base/"runs/f4-scheduler-v1"
    subprocess.run(["sha256sum", "-c", "--status", "SHA256SUMS"], cwd=previous, check=True)
    previous_plan, inputs, gold = inputs_and_plan(base, previous)
    for name in ("SHA256SUMS", "source-sha256.txt"):
        subprocess.run(["sha256sum", "-c", "--status", name], cwd=build, check=True)
    ref = base/"build/f4-recorded-v1"
    for name in ("recorded-inputs.json", "recorded-inputs.bin", "window_inputs.h"):
        require(sha(build/name) == sha(ref/name), "Stimulus mismatch")
    table = symbols(build)
    require("ulWindowDeadlineCheckpoint" in table and "ulWindowCheckpoint" in table, "Missing policy entry")
    # Check the tightest research targets against all stored isolated returns.
    solo_max = {"har": 0, "asc": 0}
    for tag in previous_plan["solo_capture_hashes"]:
        for j in read(base/"runs/f4-recorded-v1"/tag/"verified.json")["jobs"]:
            key = j["model"]
            solo_max[key] = max(solo_max[key], j["end"]-j["due"])
    require(solo_max["har"] < min(MOTION_LIMITS) and solo_max["asc"] < AUDIO_LIMIT, "Individual feasibility")
    cases = [(g, h) for g in GAPS for h in MOTION_LIMITS]
    order = []
    for repeat in range(3):
        shuffled = list(enumerate(cases))
        random.Random(241207+repeat).shuffle(shuffled)
        for idx, (gap, limit) in shuffled:
            arms = list(ARMS)
            random.Random(610+idx).shuffle(arms)
            for arm in arms[repeat:]+arms[:repeat]:
                order.append(dict(reset=repeat+1, gap=gap, limit=limit, arm=arm,
                                  run_id=700000+(repeat+1)*10000+idx*10+arm-23,
                                  name=f"r{repeat+1}-gap{gap}-motion{limit}-arm{arm}"))
    plan = dict(image_sha256=sha(build/"workload.elf"), previous_protocol_sha256=sha(previous/"protocol.json"),
                stimulus_sha256=sha(build/"recorded-inputs.json"), isolated_max_us=solo_max,
                prior_source_sha256=previous_plan["frozen_training_sha256"], prior_us=previous_plan["priors_us"],
                original_flash=previous_plan["original_flash"], uid=previous_plan["uid"],
                arms={str(k):v for k,v in ARMS.items()}, gaps_us=GAPS, motion_limits_us=MOTION_LIMITS,
                audio_limit_us=AUDIO_LIMIT, uart_limit_us=20000, order=order,
                preset="Four midpoint offsets between grid points 0,8,16,24,32 ms; motion targets 1/4, 1/2 and one 20 ms report period, audio target one 32 ms feature hop. Sweep all combinations.",
                deadlines_only="Place already overdue jobs after live jobs; choose earlier absolute deadline within each group. No execution costs supplied.",
                costs="Same minimum predicted miss count then earliest deadline. Motion cost from the solo median. Audio remainder is either whole job less CPU time or prior at the completed operator. All work completes, including overdue jobs.",
                metrics="Count per-model, focal-pair and UART deadline misses. Compare action sequences and per-reset changes across paired identical inputs. Compare first contested remaining-CPU estimates with the switch trace on the whole-history arm.",
                unit="Three independent hardware resets per cell. Four phase offsets replay the same held-out recorded windows. Counts across resets do not represent independent recordings.")
    # Use JSON-native lists for comparison on restart.
    plan.update(gaps_us=list(GAPS), motion_limits_us=list(MOTION_LIMITS))
    freeze(root/"protocol.json", plan)
    return plan, inputs, gold


def request_words(cell, prior):
    arm = cell["arm"]
    if arm in (19,20):
        # The frozen stock binary never reads a cost or deadline to dispatch
        # a model in fixed-priority mode. Assess all limits on one capture.
        return (cell["gap"], 20000, AUDIO_LIMIT, prior[0], *prior[2:])
    return (cell["gap"], cell["limit"], AUDIO_LIMIT, prior[0] if arm != 23 else 0,
            *(prior[2:] if arm == 25 else [0]*7), prior[1] if arm == 24 else 0)


def native_plan(base, root, primary):
    ref=base/"runs/f4-scheduler-v1/protocol.json"
    original=read(ref)
    require(not set(GAPS).intersection(row["gap"] for row in original["order"]),
            "A stock phase already has a compatible measurement")
    order=[]
    for reset in (1,2,3):
        gaps=list(GAPS)
        random.Random(902+reset).shuffle(gaps)
        for gap in gaps:
            arms=(19,20) if (reset+GAPS.index(gap))%2 else (20,19)
            for arm in arms:
                order.append(dict(reset=reset,gap=gap,arm=arm,run_id=800000+10000*reset+gap//10+arm,
                                  name=f"r{reset}-gap{gap}-arm{arm}"))
    plan=dict(image_sha256=original["images"]["stock"], prior_us=primary["prior_us"], uid=primary["uid"],
              original_flash=primary["original_flash"], original_stock_protocol_sha256=sha(ref),
              primary_protocol_sha256=sha(root.parent/"protocol.json"), order=order,
              purpose="Secondary comparison on four previously unmeasured stock offsets using the archived image. "
                      "Two fixed priority orders are blind to deadlines. Report timings once and assess all "
                      "three target settings offline. These assessments share captures; they are not additional resets.")
    freeze(root/"protocol.json",plan)
    return plan


def collect(base, root, build, plan, inputs, gold, replay):
    results = []
    for c in plan["order"]:
        words = request_words(c, plan["prior_us"])
        decoder = partial(decode_trial, manifest=shifted(inputs, 1, c["gap"]), words=words, gold=gold)
        folder = root/c["name"]
        receipt = folder/"verified.json"
        if not replay and not receipt.exists():
            # A complete capture left by an interrupted decode is evidence.
            # Bind it to the exact request and RAM readbacks before resuming.
            captures = sorted(folder.glob("attempt-*/mailbox.bin"))
            if captures:
                capture = captures[-1]
                request = read(capture.parent/"request.json")
                require(request == dict(run_id=c["run_id"], mode=c["arm"], segment=1, reference_cycles=0,
                                         extra_request_words=list(words), firmware_sha256=plan["image_sha256"]),
                        "Interrupted capture has a different request")
                for n in ("workload.bin","ccm-init.bin"):
                    require(sha(capture.parent/n)==sha(build/n), "Interrupted capture image mismatch")
                verified = decoder(capture.read_bytes(), c["run_id"], c["arm"], 1, 0)
                saved(receipt, dict(run_id=c["run_id"], mode=c["arm"], segment=1, firmware_sha256=plan["image_sha256"],
                                    capture=str(capture.relative_to(folder)), capture_sha256=sha(capture), **verified))
            else:
                run_one(build, root, c["name"], c["run_id"], c["arm"], 1, 0, plan["image_sha256"],
                        decoder, "segment", words)
        rec = read(receipt)
        capture = folder/rec["capture"]
        require(rec["run_id"]==c["run_id"] and rec["mode"]==c["arm"] and rec["segment"]==1 and
                rec["firmware_sha256"]==plan["image_sha256"] and sha(capture)==rec["capture_sha256"],
                "Capture identity differs")
        for filename in ("workload.bin","ccm-init.bin"):
            require(sha(capture.parent/filename)==sha(build/filename), "SRAM readback differs from common image")
        checked = decoder(capture.read_bytes(), c["run_id"], c["arm"], 1, 0)
        require(all(checked[k]==rec[k] for k in checked), "Stored receipt disagrees with raw board evidence")
        results.append((c,checked))
    return results


def outcomes(cell, run):
    late = {}
    for j in run["jobs"]:
        limit = cell["limit"] if j["model"] == "har" else AUDIO_LIMIT
        late[j["model"], j["source_id"]] = j["end"]-j["due"] > limit
    return late


def compare_arms(pairs, before, after):
    changed, saved_windows, lost_windows, better, worse = [], Counter(), Counter(), 0, 0
    for key, arms in sorted(pairs.items()):
        c1, r1 = arms[before]
        c2, r2 = arms[after]
        old, new = outcomes(c1,r1), outcomes(c2,r2)
        require(old.keys()==new.keys(), "Unpaired windows")
        for job in old:
            if old[job] and not new[job]: saved_windows[job[0]] += 1
            if new[job] and not old[job]: lost_windows[job[0]] += 1
        delta = sum(old.values()) - sum(new.values())
        better += delta > 0
        worse += delta < 0
        def choices(r):
            return [(p["audio"],p["motion"],p["layer"],p["decision"]) for p in r["decisions"]]
        if choices(r1) != choices(r2):
            changed.append(key)
    return dict(before=ARMS[before], after=ARMS[after], paired=len(pairs), changed=len(changed),
                changed_settings=[list(k) for k in sorted({k[:2] for k in changed})],
                fewer_total_misses=better, more_total_misses=worse, equal_total_misses=len(pairs)-better-worse,
                windows_saved=dict(saved_windows), windows_lost=dict(lost_windows))


def report(root, plan, results):
    pairs, rows = {}, []
    for c,r in results:
        group = pairs.setdefault((c["gap"],c["limit"],c["reset"]),{})
        require(c["arm"] not in group, "Duplicate trial cell")
        group[c["arm"]] = (c,r)
    require(len(pairs)==len(GAPS)*len(MOTION_LIMITS)*3 and all(set(g)==set(ARMS) for g in pairs.values()),
            "Incomplete matched information arms")
    for arm, name in ARMS.items():
        sample = [g[arm] for g in pairs.values()]
        counted, late, period_late = Counter(), Counter(), Counter()
        worst_tardiness = {"har":0,"asc":0}
        for c,r in sample:
            missed=outcomes(c,r)
            for j in r["jobs"]:
                m=j["model"]
                counted[m]+=1
                late[m]+=missed[m,j["source_id"]]
                period_late[m]+=j["end"]-j["due"] > PERIODS[m]
                limit=c["limit"] if m=="har" else AUDIO_LIMIT
                worst_tardiness[m]=max(worst_tardiness[m],j["end"]-j["due"]-limit)
        rows.append(dict(arm=name, resets=len(sample), windows=dict(counted), late=dict(late),
                         period_late=dict(period_late), worst_tardiness_us=worst_tardiness,
                         uart_frames=sum(r["counts"]["board_uart_frames"] for c,r in sample),
                         uart_late=sum(r["tx_late"] for c,r in sample), uart_max_us=max(r["tx_latency"]["max"] for c,r in sample),
                         grants=sum(p["decision"]==2 for c,r in sample for p in r["decisions"]),
                         candidates=sum(len(r["decisions"]) for c,r in sample),
                         heap_min_free=min(r["heap_min_free"] for c,r in sample),
                         stack_min_free_words=[min(r["stack_free_words"][i] for c,r in sample) for i in (0,1)]))
    by_setting = []
    for gap in GAPS:
        for limit in MOTION_LIMITS:
            setting = {"gap_us":gap,"motion_limit_us":limit,"arms":{}}
            for arm,name in ARMS.items():
                miss = Counter()
                responses = {"har":[],"asc":[]}
                first = []
                for reset in (1,2,3):
                    c,r=pairs[gap,limit,reset][arm]
                    for j in r["jobs"]:
                        if (j["model"], j["source_id"]) in (("asc",24),("har",27)):
                            responses[j["model"]].append(j["end"]-j["due"])
                            miss[j["model"]] += outcomes(c,r)[j["model"],j["source_id"]]
                    require(r["decisions"], "Contended stimulus did not produce a checkpoint choice")
                    p=r["decisions"][0]
                    audio=next(j for j in r["jobs"] if (j["model"],j["source_id"])==("asc",24))
                    first.append(dict(layer=p["layer"], after_audio_release_us=p["at"]-audio["due"],
                                      decision=p["decision"], remaining_us=p["supplied_remaining_us"]))
                require(all(len(x)==3 for x in responses.values()), "Missing focal return")
                setting["arms"][name]=dict(focal_late=dict(miss),
                                           median_us={m:median(x) for m,x in responses.items()}, first=first)
            by_setting.append(setting)
    whole_error, stage_error, forecast_gap = [], [], []
    peer_only_matches = []
    for group in pairs.values():
        c, run=group[24]
        p=run["decisions"][0]
        whole=p["supplied_remaining_us"]
        stage=plan["prior_us"][2+p["layer"]-1]
        observed=p["observed_remaining_audio_us"]
        whole_error.append(abs(whole-observed))
        stage_error.append(abs(stage-observed))
        forecast_gap.append(abs(whole-stage))
        deadlines={(j["model"],j["source_id"]): j["due"]+(c["limit"] if j["model"]=="har" else AUDIO_LIMIT)
                   for j in run["jobs"]}
        for d in run["decisions"]:
            now=d["at"]
            md,ad=deadlines["har",d["motion"]],deadlines["asc",d["audio"]]
            allow_motion=(now>md,md)<(now>ad,ad)
            if now+plan["prior_us"][0]>md and now<=ad:
                allow_motion=False
            peer_only_matches.append(allow_motion==(d["decision"]==2))
    summary=dict(protocol_sha256=sha(root/"protocol.json"), firmware_sha256=plan["image_sha256"],
                 resets=len(results), settings=len(by_setting), rows=rows, by_setting=by_setting,
                 paired=[compare_arms(pairs,i,j) for i,j in ((23,24),(24,25),(23,25))],
                 first_choice_cpu_estimates=dict(n=len(pairs), whole_median_abs_error_us=median(whole_error),
                     operator_median_abs_error_us=median(stage_error), median_between_forecasts_us=median(forecast_gap),
                     max_between_forecasts_us=max(forecast_gap)),
                 posthoc_peer_service_only=dict(matches=sum(peer_only_matches), observed=len(peer_only_matches)),
                 original_flash_sha256=plan["original_flash"])
    saved(root/"summary.json",summary)
    lines=["# Inference scheduler information experiment on STM32F4", "",
           "One FreeRTOS V10.0.1 image and the same two X-CUBE-AI instances ran all three arms. "
           "Each reset replays two motion and two acoustic windows and transmits 100 board UART frames. "
           "The first acoustic and motion windows contend. The later two verify uncontested execution. "
           "The four offsets perturb the phase of prerecorded releases. No live sensors are counted.", "",
           "The motion stress targets are 5, 10 and 20 ms; the audio target is 32 ms. "
           "The motion and audio window periods are 912 and 1024 ms. The UART deadline is 20 ms. "
           "All targets use scheduled release to network return or physical board transmit completion.", "",
           "| Information available | Resets | Motion late / windows | Audio late / windows | "
           "UART late / frames | Late at model periods (motion, audio) |",
           "|---|---:|---:|---:|---:|---:|"]
    for r in rows:
        lines.append(f'| {r["arm"]} | {r["resets"]} | {r["late"]["har"]}/{r["windows"]["har"]} | '
                     f'{r["late"]["asc"]}/{r["windows"]["asc"]} | {r["uart_late"]}/{r["uart_frames"]} | '
                     f'{r["period_late"]["har"]}, {r["period_late"]["asc"]} |')
    lines += ["", "Each comparison below pairs the same inputs, stress targets and reset ordinal. "
              "A changed sequence contains a different decision at a contested operator boundary.", "",
              "| From | To | Different choices / pairs | Distinct settings with changed choices / 12 | "
              "Fewer, same, more misses after the change |", "|---|---|---:|---:|---:|"]
    for p in summary["paired"]:
        lines.append(f'| {p["before"]} | {p["after"]} | {p["changed"]}/{p["paired"]} | '
                     f'{len(p["changed_settings"])}/12 | {p["fewer_total_misses"]}, {p["equal_total_misses"]}, '
                     f'{p["more_total_misses"]} |')
    lines += ["", "Missed focal windows in each cell are shown as (motion, audio); each has three resets.", "",
              "| Motion offset after audio (ms) | Motion limit (ms) | Deadlines | Whole history | Operator history |",
              "|---:|---:|---:|---:|---:|"]
    for row in by_setting:
        columns=[]
        for name in ARMS.values():
            m=row["arms"][name]["focal_late"]
            columns.append(f'({m["har"]}, {m["asc"]})')
        lines.append(f'| {row["gap_us"]/1000:g} | {row["motion_limit_us"]/1000:g} | '+" | ".join(columns)+" |")
    different=summary["paired"][0]["changed_settings"]
    if different:
        lines += ["", "Median focal response times where deadline-only and whole history chose differently "
                  "(motion, audio in ms; three resets per cell).", "",
                  "| Motion offset (ms) | Motion limit (ms) | Deadlines | Whole history | Operator history |",
                  "|---:|---:|---:|---:|---:|"]
        for row in by_setting:
            if [row["gap_us"],row["motion_limit_us"]] in different:
                values=[row["arms"][name]["median_us"] for name in ARMS.values()]
                pairs_ms=[f'({m["har"]/1000:.3f}, {m["asc"]/1000:.3f})' for m in values]
                lines.append(f'| {row["gap_us"]/1000:g} | {row["motion_limit_us"]/1000:g} | '
                             +" | ".join(pairs_ms)+" |")
    e=summary["first_choice_cpu_estimates"]
    lines += ["", "The deadline-only arm serves a live job ahead of an already overdue one, then uses earliest deadline. "
              "The cost-aware arms use the same rule to minimize predicted misses for the two possible orders. "
              "Motion cost and audio priors come from six archived isolated calibration resets. "
              "The whole-history policy subtracts elapsed audio-thread service as reconstructed from thread switches. "
              "Brief IRQ service without a context switch is charged to the current thread.", "",
              f'At the first contested boundary in {e["n"]} matched whole-history runs, the median absolute '
              f'error against subsequently observed audio-thread service was {e["whole_median_abs_error_us"]:g} µs '
              f'for whole history and {e["operator_median_abs_error_us"]:g} µs for operator history. '
              f'The two forecasts differed by a median {e["median_between_forecasts_us"]:g} µs '
              f'and a maximum {e["max_between_forecasts_us"]:g} µs.', "",
              f'An exploratory offline check reproduced {sum(peer_only_matches)}/{len(peer_only_matches)} observed '
              "whole-history decisions with the deadline-only rule plus a single guard. It keeps a live audio job "
              "when even immediate motion service is predicted to finish past its deadline. The guard uses the "
              "historical motion cost and does not estimate any new response time.", "",
              "All 12 settings and the run order were fixed in protocol.json before capture. The report describes "
              "one board, one model pair and a controlled timing sweep with three resets per cell. "
              "summary.json contains per-setting response medians and first observed decisions. All outputs were "
              "checked against isolated recorded-window runs and the full original flash was verified after collection.",
              "", "From the experiment base on leon, run "
              '`python3 tools/f4-information-v1/information_trial.py "$PWD" --replay` for offline replay.']
    if (root/"native-reference/RESULTS.md").is_file():
        lines += ["", "The matched [stock FreeRTOS fixed-priority reference](native-reference/RESULTS.md) "
                  "reports the two original priority orders and accounts for repeated deadline assessments."]
    (root/"RESULTS.md").write_text("\n".join(lines)+"\n")


def report_native(root, plan, results):
    rows=[]
    for arm,name in ((19,"native motion first"),(20,"native audio first")):
        sample=[(c,r) for c,r in results if c["arm"]==arm]
        require(len(sample)==len(GAPS)*3, "Incomplete stock reference")
        late=Counter()
        windows=Counter()
        period_late=Counter()
        per_setting={}
        for c,r in sample:
            for j in r["jobs"]:
                windows[j["model"]]+=1
                period_late[j["model"]]+=j["end"]-j["due"]>PERIODS[j["model"]]
            for limit in MOTION_LIMITS:
                by_job=outcomes(dict(limit=limit),r)
                sub=per_setting.setdefault(f'{c["gap"]}-{limit}',Counter())
                for (model,ident),miss in by_job.items():
                    late[model]+=miss
                    sub[model]+=miss
        rows.append(dict(arm=name, resets=len(sample), actual_windows=dict(windows), late_assessments=dict(late),
                         assessments={k:len(MOTION_LIMITS)*v for k,v in windows.items()},
                         period_late=dict(period_late), uart_frames=sum(r["counts"]["board_uart_frames"] for c,r in sample),
                         uart_late=sum(r["tx_late"] for c,r in sample), per_setting=per_setting))
    saved(root/"summary.json",dict(protocol_sha256=sha(root/"protocol.json"), rows=rows))
    primary=read(root.parent/"summary.json")
    lines=["# Stock FreeRTOS reference on the four matched release offsets","",
           "The original stock ELF was reused with both fixed-priority orders and the same sensing tensors. "
           "These secondary acquisitions followed the common-image ablations. Each stock timing is assessed against "
           "all three motion targets, since the fixed scheduler does not read them. Counts in the late columns "
           "are window-target assessments. The UART column counts actual frames once.","",
           "| Scheduling | Actual resets | Motion late / assessments | Audio late / assessments | UART late / frames |",
           "|---|---:|---:|---:|---:|"]
    for r in rows:
        lines.append(f'| {r["arm"]} | {r["resets"]} | {r["late_assessments"]["har"]}/{r["assessments"]["har"]} | '
                     f'{r["late_assessments"]["asc"]}/{r["assessments"]["asc"]} | {r["uart_late"]}/{r["uart_frames"]} |')
    for r in primary["rows"]:
        lines.append(f'| {r["arm"]} | {r["resets"]} | {r["late"]["har"]}/{r["windows"]["har"]} | '
                     f'{r["late"]["asc"]}/{r["windows"]["asc"]} | {r["uart_late"]}/{r["uart_frames"]} |')
    lines.extend(["", "The two kernel images have separate code layouts. The three ablations in the primary study "
                  "share one binary, observer and checkpoint policy interface. All stock returns here match their isolated output oracle."])
    (root/"RESULTS.md").write_text("\n".join(lines)+"\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--native-reference", action="store_true")
    parser.add_argument("--freeze-only", action="store_true")
    args = parser.parse_args()
    base = args.base.resolve()
    root, build = base/"runs/f4-information-v1", base/"build/f4-information-v1"
    root.mkdir(exist_ok=True)
    plan, inputs, gold = freeze_experiment(base, root, build)
    if args.native_reference:
        root,build=root/"native-reference",base/"build/f4-scheduler-v1/stock"
        root.mkdir(exist_ok=True)
        plan=native_plan(base,root,plan)
    if args.freeze_only:
        print("Frozen",root/"protocol.json")
        return
    if args.replay:
        results = collect(base,root,build,plan,inputs,gold,True)
    else:
        with board_session(root,plan["original_flash"],plan["uid"]):
            results = collect(base,root,build,plan,inputs,gold,False)
    restored = sorted(root.glob("connection-*/restored.json"))
    require(restored and all(read(p)["flash_sha256"]==plan["original_flash"]==sha(p.parent/"after.bin")
                             for p in restored), "Missing original-flash recovery")
    print(f"Verified {len(results)} resets in {root}", flush=True)
    if args.replay:
        if args.native_reference:
            report_native(root,plan,results)
        else:
            report(root,plan,results)


if __name__ == "__main__":
    main()
