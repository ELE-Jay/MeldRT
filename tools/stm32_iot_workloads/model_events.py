"""Decode the L475 native task and model trace, including overwritten input opportunities."""

import csv
import math
import re


EVENTS = ("", "har_release", "har_service", "asc_release", "asc_service", "asc_column_done",
          "har_window_ready", "asc_window_ready", "har_call", "har_return", "asc_call", "asc_return",
          "task_ready", "switch_in", "io_begin", "io_last_release", "io_drained")


def parse_trace(data, out, expected):
    header = re.search(rb"(?m)^MT HEADER (\d+) (\d+) (\d+) (\d+) (\d+) (\d+)\r?$", data)
    if not header or b"MT DUMP COMPLETE" not in data:
        raise ValueError("Missing model trace header or trailer")
    count, dropped, har_releases, asc_releases, pcm_samples, dma_repeats = map(int, header.groups())
    events = [tuple(map(int, row)) for row in re.findall(rb"(?m)^MT E (\d+) (\d+) (\d+)\r?$", data)]
    tasks = {int(key): val.decode("ascii") for key, val in re.findall(rb"(?m)^MT TASK (\d+) ([ -~]+)\r?$", data)}
    if len(events) != count or any(a[0] > b[0] for a, b in zip(events, events[1:])):
        raise ValueError("Missing or unordered trace records")
    with (out / "model-events.csv").open("x", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["board_us", "event", "value", "task"])
        for tick, tag, value in events:
            if not 0 < tag < len(EVENTS):
                raise ValueError("Unknown model event code")
            writer.writerow((tick, EVENTS[tag], value, tasks.get(value, "") if tag in (12, 13) else ""))
    result = {"stored_events": count, "dropped_events": dropped, "observed_pcm_samples": pcm_samples,
              "repeated_dma_half": dma_repeats, "task_names": tasks}
    if dropped:
        result["status"] = "trace_overflow"
        return result
    edges = {EVENTS[k]: (t, v) for t, k, v in events if k in (14, 15, 16)}
    result["io_interval_edges_us_TIM5_and_TIM2"] = edges
    windows = []
    for model, width, due_total in (("har", 24, har_releases), ("asc", 32, asc_releases)):
        if ("har_ign" if model == "har" else "asc") not in expected:
            continue
        releases = []
        group = []
        ready = call = None
        intact = False
        first = last = 0
        overlap = False
        matched = set()
        latencies = []
        errors = 0
        completions_in_io_window = 0
        for time_us, tag, value in events:
            event = EVENTS[tag]
            if event == model + "_release":
                releases.append(value)
            elif event == model + "_service":
                group.append(value)
            elif model == "asc" and event == "asc_column_done":
                if not group or value != group[-1]:
                    overlap = True
            elif event == model + "_window_ready":
                if ready is not None:
                    raise ValueError("Model window replaced without a return")
                ready = time_us
                first, last = (group[0], group[-1]) if group else (0, 0)
                intact = (len(group) == width and first > 0 and (first - 1) % width == 0
                          and group == list(range(first, first + width)) and not overlap)
                group, overlap = [], False
            elif event == model + "_call":
                if ready is None or call is not None:
                    raise ValueError("Model call is not linked to its input")
                call = time_us
            elif event == model + "_return":
                if ready is None or call is None:
                    raise ValueError("Missing model call or input-ready event")
                windows.append((model, first, last, int(intact), ready, call, time_us, value))
                if value == 0:
                    latencies.append(time_us - ready)
                    if intact:
                        matched.add((first - 1) // width)
                    if "io_begin" in edges and "io_last_release" in edges:
                        completions_in_io_window += edges["io_begin"][0] <= time_us <= edges["io_last_release"][0]
                else:
                    errors += 1
                ready = call = None
        if releases != list(range(1, due_total + 1)):
            raise ValueError("Model release records do not match the board counters")
        ordered = sorted(latencies)
        info = {"observed_releases": due_total, "whole_source_groups": due_total // width,
                "verified_aligned_source_groups": len(matched),
                "unmatched_source_groups_at_cutoff": due_total // width - len(matched),
                "successful_returns": len(ordered), "failed_returns": errors,
                "incomplete_call_or_window_at_cutoff": ready is not None}
        if "io_begin" in edges and "io_last_release" in edges:
            info["successful_returns_during_io_window"] = completions_in_io_window
        if ordered:
            info["window_ready_to_successful_return_us"] = {
                "p50": ordered[math.ceil(len(ordered) * .50) - 1],
                "p95": ordered[math.ceil(len(ordered) * .95) - 1], "max": ordered[-1]}
        result[model] = info
    with (out / "model-windows.csv").open("x", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["model", "first_source_id", "last_source_id", "intact_aligned_group", "ready_us",
                         "call_us", "return_us", "return_code_u32"])
        writer.writerows(windows)
    result["status"] = "decoded"
    return result
