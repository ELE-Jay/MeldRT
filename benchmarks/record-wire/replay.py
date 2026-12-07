"""Verify candidate effects against the archived matched runs on leon."""
import json
from pathlib import Path
from statistics import mean, median
import sys

ROOT = Path(__file__).resolve().parent
OLD = ROOT.parent / "meldrt-joint-wire-20261207-v20"
sys.path.insert(0, str(OLD))
from audit_bursts import NATIVE_POLICIES, same_measurement
from audit_paired_q7 import NAMES, WORK, digest, group, key, read_trial, score
from trace_capacity import campaign


def compare(board, tag):
    native_tag = "v2" if board == "esp32" else "v1"
    reference = campaign(OLD / "record-bursts", board, native_tag)
    previous = campaign(OLD / "prefix-gap", board)
    changed = campaign(ROOT, board, tag)
    same_measurement(reference, changed)
    same_measurement(previous, changed)
    pro, matrix, rows = changed
    old_meta, _, _ = previous
    assert pro["record_wire"] and pro["prefix_gap"] and old_meta["prefix_gap"]
    assert pro["images"]["joint"] != old_meta["images"]["joint"]
    assert pro["plan"]["joint"] == old_meta["plan"]["joint"]
    for k in ("uart_first_ready", "uart_observed_ready", "phase_admission", "uart_burst_frames", "feasible_wire"):
        assert pro[k] == old_meta[k]
    label = f"{board}-{native_tag}"
    source = OLD / "record-bursts" / f"timed-nnom-{board}" / "build"
    _, _, _, proof = read_trial(source / f"{label}-runs.tar.gz", label)
    assert pro["reused_matrix"] == old_meta["reused_matrix"] == dict(zip(("protocol","records"),map(digest,proof)))

    inputs = set(matrix["evaluation"])
    expected = {(reset,i) for reset in matrix["resets"] for i in inputs}
    result = []
    for i,p in enumerate(matrix["profiles"]):
        native = {
            (arm,mode): group(reference[2],i,arm,mode,inputs,expected)
            for arm in reference[0]["images"] if arm in NAMES for mode in NATIVE_POLICIES
        }
        best = max(native, key=lambda a:(score(native[a]),a))
        controls = {"native": native[best], "previous": group(previous[2],i,"joint",14,inputs,expected),
                    "current": group(rows,i,"joint",14,inputs,expected)}
        before = {key(r): tuple(r[k] for k in WORK) for r in controls["previous"]}
        assert all({key(r):tuple(r[k] for k in WORK) for r in case} == before for case in controls.values())
        stats = {}
        for name, trial in controls.items():
            waits = [r["tx_report"] - r["queue_report"] for r in trial]
            assert min(waits) >= 0
            stats[name] = dict(joint=score(trial)[0], both_us=-score(trial)[1], report_wait_mean_us=mean(waits),
                               report_wait_p50_us=median(waits))
        result.append(dict(board=board, scale=p["scale"], baud=pro.get("wire_baud",115200), windows=len(expected),
                           strongest=f"{NAMES[best[0]]}, {NATIVE_POLICIES[best[1]]}", stats=stats))
    return result


if __name__ == "__main__":
    result = [r for b in ("stm32","esp32") for r in compare(b, "v2")]
    (ROOT / "results.json").write_text(json.dumps(result, indent=2) + "\n")
    for r in result:
        native, before, after = (r["stats"][a] for a in ("native","previous","current"))
        to_ms = lambda a,k: round(a[k]/1000,3)
        print(r["board"],r["scale"],r["baud"],r["strongest"],
              "joint", [a["joint"] for a in (native,before,after)], "/",r["windows"],
              "joint P50 ms", [to_ms(a,"both_us") for a in (native,before,after)],
              "wait mean ms", [to_ms(a,"report_wait_mean_us") for a in (native,before,after)],
              "wait p50 ms", [to_ms(a,"report_wait_p50_us") for a in (native,before,after)],
              "vs prev %",round(100*(1-after["both_us"]/before["both_us"]),3),
              "vs native %",round(100*(1-after["both_us"]/native["both_us"]),3))
