"""Verify and summarize a terminal STM32F4 SRAM read. Times are microseconds on TIM2."""
import math
import struct


def describe(values):
    values = sorted(values)
    if not values:
        return {"n": 0}
    return {"n": len(values), "min": values[0], "p50": values[math.ceil(.50*len(values))-1],
            "p95": values[math.ceil(.95*len(values))-1], "max": values[-1]}


def digest(seq, release):
    return fnv(struct.pack("<3I", 0x31465053, seq, release))


def fnv(data):
    h = 2166136261
    for byte in data:
        h = ((h ^ byte) * 16777619) & 0xffffffff
    return h


def decode_model_control(data, run_id, mode, ms, reference):
    """Same ELF as the model trials, with both networks disabled."""
    if mode not in (1,3) or ms != 0 or len(data) != 8568 or any(data[7288:]):
        raise ValueError("Unexpected model activity or layout in the same-image control")
    return decode(data[:7288],run_id,mode,ms,reference)


def model_records(raw, mode):
    har = mode in (4, 6, 8)
    asc = mode in (5, 6, 7, 9)
    expected = {"har": [], "asc": []}
    for k in range(4):
        floats = [((i*13+k*17)%73-36)/32.0 for i in range(72)]
        expected["har"].append(fnv(struct.pack("<72f", *floats)))
        expected["asc"].append(fnv(bytes((i*7+(i//32)*5+29*k+31)&255 for i in range(960))))
    result = {}
    rows = list(struct.iter_unpack("<16I", raw))
    for model, enabled in (("asc",asc), ("har",har)):
        latency, duration, calls, results = [], [], [], {}
        for i,row in enumerate(rows):
            part = row[9:] if model == "asc" else row[:9]
            start,end,n,src_hash = part[:4]
            if not enabled:
                if any(part): raise ValueError("Inactive model produced a result")
                continue
            if not any(part):
                continue
            if not (i+1)*250000 <= start < end or n != 1 or src_hash != expected[model][i%4]:
                raise ValueError("Network call, input binding, or timestamp mismatch for " + model)
            if model == "har":
                probs = struct.unpack("<5f",struct.pack("<5I",*part[4:]))
                if not all(math.isfinite(v) and 0 <= v <= 1 for v in probs) or abs(sum(probs)-1) > .002:
                    raise ValueError("Invalid HAR output")
            elif any(v>255 for v in part[4:]) or all(v==255 for v in part[4:]):
                raise ValueError("Invalid ASC output")
            if mode == 6 and row[9+1] > row[0]:
                raise ValueError("Shared worker did not complete ASC before HAR")
            values = list(part[4:])
            key = str(i%4)
            if key in results and results[key] != values:
                raise ValueError("Inconsistent output for repeated fixed input")
            results[key] = values
            calls.append(i)
            latency.append(end-(i+1)*250000)
            duration.append(end-start)
        if enabled:
            result[model] = {"completed":len(calls), "release_to_return":describe(latency),
                             "call_wall":describe(duration), "outputs_by_input_bits":results}
    return result


def decode(data, run_id, mode, ms, reference):
    if len(data) != 32*4 + 100*40 + 250*12 + 20*8 + (1280 if mode >= 4 else 0):
        raise ValueError("Incomplete terminal data")
    h = struct.unpack_from("<32I", data)
    if h[:5] != (0x53463431, 1, run_id, mode, ms) or h[19] != 1 or h[20] or h[21]:
        raise ValueError("Firmware/request mismatch or firmware error: status={}, CFSR={:x}, HFSR={:x}, id={}".format(
            h[19], h[20], h[21], h[2]))
    if (h[8] & 0xfff != 0x413 or h[10:12] != (168000000, 1000) or h[22] != 1024 or h[24] != 83
            or (h[26] & 0xfc0c) != 0x9408 or not 5000000 <= h[18] <= 8000000):
        raise ValueError("Hardware or timebase mismatch: device={:x}, RCC={:x}, end={}".format(h[8], h[26], h[18]))
    if h[12:15] != h[15:18]:
        raise ValueError("The measured workload did not drain")
    out = {"reference_cycles": h[6], "local_calibration_cycles": h[5], "calibration_trials_cycles": list(h[27:32]),
           "operations_per_long_job": h[7], "end_us": h[18], "device_id": hex(h[8]),
           "counts": {"frames_tx_complete": h[15], "long_completions": h[16], "sample_completions": h[17]}}
    samples = list(struct.iter_unpack("<10I", data[128:4128]))
    frames = list(struct.iter_unpack("<3I", data[4128:7128]))
    jobs = list(struct.iter_unpack("<2I", data[7128:7288]))
    if mode >= 4:
        out["models"] = model_records(data[7288:],mode)
        if any(m["completed"] != h[16] for m in out["models"].values()):
            raise ValueError("Network returns do not match drained jobs")
    if mode in (1,7):
        if h[15] or (mode == 1 and h[16]) or h[25] != ((1 << 23) | (1 << 16)):
            raise ValueError("Unexpected ADC condition")
        complete = []
        for i, row in enumerate(samples):
            irq, exit_, ready, switched, done = row[:5]
            release = (i+1)*50000
            if not done:
                continue
            if not release <= irq <= exit_ <= done or (ready and not irq <= ready <= done):
                raise ValueError("Sample chronology")
            if switched and not (ready and max(exit_, ready) <= switched <= done):
                raise ValueError("Native task transition chronology")
            if any(not 0 < v < 4095 for v in row[5:9]) or sum(row[5:9])//4 != row[9]:
                raise ValueError("ADC values or block mean invalid")
            complete.append((release, row))
        if len(complete) != h[17]:
            raise ValueError("Sample count disagrees with raw returns")
        out.update({"sample_slots": 100, "release_to_observed_irq": describe([s[0]-t for t,s in complete]),
                    "instrumented_isr_body": describe([s[1]-s[0] for _,s in complete]),
                    "ready_to_switch_in": describe([s[3]-s[2] for _,s in complete if s[2] and s[3]]),
                    "release_to_block_mean": describe([s[4]-t for t,s in complete]),
                    "adc_raw": describe([v for _,s in complete for v in s[5:9]])})
        if mode == 1: return out
    if mode >= 4 and mode not in (8,9):
        if h[15]: raise ValueError("Unexpected UART activity")
        return out
    if h[17] or h[23] != 365 or (mode <= 3 and (not h[5] or not h[6] or
            (reference and h[6] != reference) or sorted(h[27:32])[2] != h[5])):
        raise ValueError("UART/clock/calibration contract mismatch")
    if mode <= 3 and h[7] != (ms*168000*32768 + h[6]//2)//h[6]:
        raise ValueError("Long-job work differs from the frozen calibration")
    times = []
    for i,(start,done,check) in enumerate(frames):
        if not done:
            continue
        release = (i+1)*20000
        if not release <= start <= done or digest(i, release) != check:
            raise ValueError("Sequence, timing or frame payload mismatch")
        # A 16-byte 8N1 transmission at 115200 baud needs about 1.39 ms.
        if done - start < 1300:
            raise ValueError("Send timestamp precedes a complete 16-byte wire transmission")
        times.append(done-release)
    wall = []
    for i, (start, done) in enumerate(jobs):
        if done:
            if not (i+1)*250000 <= start <= done:
                raise ValueError("Long-job chronology")
            wall.append(done-start)
    if (len(times),len(wall)) != h[15:17]:
        raise ValueError("Frame/job completion counts do not reconcile")
    out.update({"frame_slots":250, "long_slots":20, "release_to_uart_tc": describe(times),
                "long_wall": describe(wall), "missed_20ms_including_unsent":250-sum(t <= 20000 for t in times),
                "host_rx_frames":None})
    return out
