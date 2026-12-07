"""Replay the RTX5 windows and reuse the same saved FreeRTOS cases."""

import argparse
from functools import partial
from pathlib import Path
from statistics import median
import subprocess

from report_cross import compare_output
from report_windows import replay, sha
from scheduler_trial import freeze, read, reference_data, require
from window_analysis import decode_window


def audit(base):
    data = base/"build/f4-recorded-v1"
    inputs = read(data/"recorded-inputs.json")
    decode = partial(decode_window,manifest=inputs)
    _,gold = reference_data(base,inputs)
    ref_root = base/"runs/f4-recorded-v1"
    ident = read(ref_root/"chip.json")
    flash = sha(ref_root/"original-flash.bin")
    result = {}
    for engine in ("st","tflm"):
        build = base/f"build/tinyml-platform-expansion-v1/f4-rtx5-{engine}"
        for manifest in ("SHA256SUMS","source-sha256.txt"):
            subprocess.run(["sha256sum","--status","-c",manifest],cwd=build,check=True)
        rtx_name = f"f4-rtx5-{engine}-v1"
        ref_name = "f4-recorded-v1" if engine == "st" else "f4-cross-v1/freertos-tflm"
        ref_build = data if engine == "st" else base/"build/f4-cross-v1/freertos-tflm"
        result[engine] = {}
        for kernel,run,compiled in (("rtx5",rtx_name,build),("freertos",ref_name,ref_build)):
            rows,h = replay(base,run,"windows",compiled/"workload.elf",decode,"segment",36)
            require(read(base/"runs"/run/"chip.json")==ident and h==flash, "Board identity differs")
            for rec,raw in rows:
                require(all(compare_output(j["model"],j["outputs"],gold[j["model"],j["source_id"]])[2]
                            for j in rec["jobs"]), "Model output differs from existing solo reference")
            uart_frames = sum(row["counts"]["board_uart_frames"] for row,_ in rows)
            focus = inputs["segments"][1]["focus_us"]
            selected = [row for row,_ in rows if (row["mode"],row["segment"])==(15,1)]
            timed = {}
            for model in ("asc","har"):
                nearest = [min((j for j in row["jobs"] if j["model"]==model),
                               key=lambda j:abs(j["due"]-focus)) for row in selected]
                timed[model] = median(j["end"]-j["due"] for j in nearest)
            result[engine][kernel] = dict(resets=len(rows),
                model_jobs=sum(row["counts"]["model_windows"] for row,_ in rows),
                uart_frames=uart_frames, uart_late=sum(row["tx_late"] for row,_ in rows),
                dual_history_uart_response_us=timed)
    freeze(base/"build/tinyml-platform-expansion-v1/rtx5-window-audit.json",result)
    print(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    args = parser.parse_args()
    require(Path("/home/leon/esp32-pilot") in args.base.resolve().parents, "Use the persistent leon archive")
    audit(args.base.resolve())
