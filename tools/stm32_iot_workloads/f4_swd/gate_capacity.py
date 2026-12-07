"""Check the CPU demand in the frozen STM32 confidence experiment on leon."""

import argparse
from pathlib import Path
import socket

from confidence_trial import KINDS, MOTION, oracle, words_for
from plot_wait_timeline import cpu_spans, frame_times
from scheduler_trial import freeze, read, reference_data, require, sha


def overload(jobs):
    """Positive only when an interval has more measured demand than CPU time."""
    return max(
        sum(cost for release, due, cost in jobs if release >= start and due <= end)
        - (end - start)
        for start, _, _ in jobs
        for _, end, _ in jobs
        if start <= end
    )


def profile(raw, checked, limit):
    report, motion = checked["jobs"][:2]
    origin = report["due"]
    end_report = checked["reports"][0]["done"]
    bound = max(origin + limit, motion["due"] + MOTION)
    frames = [(due, first, done) for due, first, done in frame_times(raw)
              if due < bound and done > origin]
    right = max(bound, end_report, motion["end"], *(done for _, _, done in frames))
    require(right < origin + 46000, "CPU interval falls outside the archived observer")
    spans = list(cpu_spans(raw, origin, right))

    def measured(owner, start, end):
        return sum(max(0, min(end, b) - max(start, a))
                   for a, b, role in spans if role == owner)

    inference = [
        (origin, origin + limit, measured(1, report["chosen"], end_report)),
        (motion["due"], motion["due"] + MOTION, measured(4, motion["chosen"], motion["end"])),
    ]
    serial = [(max(origin, due), due + 20000, measured(2, first, done))
              for due, first, done in frames]
    require(all(cost > 0 for _, _, cost in inference + serial), "Missing thread residence")
    return dict(
        report_cpu_us=inference[0][2], motion_cpu_us=inference[1][2],
        uart_in_window_cpu_us=sum(cost for _, _, cost in serial),
        uart_frames_due_by_report=sum(due <= origin + limit for _, due, _ in serial),
        overload_us=max(0, overload(inference + serial)),
        overload_ignoring_uart_cpu_us=max(0, overload(inference)),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("base", type=Path)
    p.add_argument("output", type=Path)
    opts = p.parse_args()
    require(socket.gethostname().split(".")[0] == "leon" and
            Path("/home/leon/esp32-pilot") in opts.output.resolve().parents,
            "Replay belongs on the persistent experiment host")
    base = opts.base.resolve()
    campaign = base / "runs/f4-gate-expanded-v1"
    summary = read(campaign / "summary.json")
    plan = read(campaign / "protocol.json")
    require(summary["protocol_sha256"] == sha(campaign / "protocol.json"), "Changed plan")
    inputs_path = base / "build/f4-recorded-v1/recorded-inputs.json"
    require(sha(inputs_path) == plan["inputs"], "Changed model input")
    inputs = read(inputs_path)
    _, gold = reference_data(base, inputs)
    cases = []
    for row in summary["rows"]:
        phase = campaign / f'gap-{row["gap"]}'
        if row["policy"] != read(phase / "native-selection.json")["policy"]:
            continue
        path = phase / row["path"]
        receipt = read(path / "verified.json")
        capture = path / receipt["capture"]
        require(sha(capture) == row["capture"] == receipt["capture_sha256"], "Changed capture")
        kind, mode, _ = KINDS[row["policy"]]
        require(receipt["firmware_sha256"] == plan["images"][kind], "Changed image binding")
        raw = capture.read_bytes()
        checked = oracle(raw, row["id"], mode, 1, 0, words=words_for(row, plan["prior_us"]),
                         gold=gold, inputs=inputs)
        require(all(receipt[k] == value for k, value in checked.items()), "Capture replay differs")
        cases.append(dict(gap_us=row["gap"], input=row["source"], reset=row["reset"],
                          branch=row["branch"], capture=row["capture"], **profile(raw, checked, row["limit"])))
    require(len(cases) == 24, "Incomplete frozen cohort")
    counts = dict(
        cases=len(cases), overloaded=sum(row["overload_us"] > 0 for row in cases),
        overloaded_ignoring_uart_cpu=sum(row["overload_ignoring_uart_cpu_us"] > 0 for row in cases),
    )
    freeze(opts.output, dict(counts=counts, rows=cases, protocol_sha256=summary["protocol_sha256"],
                             model="Measured thread residence and nominal releases. Ignores interrupt costs "
                                   "and shared-model restrictions. Ignoring UART CPU is an optimistic reference."))
    print(counts)


if __name__ == "__main__":
    main()
