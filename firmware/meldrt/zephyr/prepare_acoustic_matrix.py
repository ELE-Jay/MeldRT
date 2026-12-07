"""Bind the acoustic TFLM matrix to verified solo runs and recorded input tensors."""

import argparse
import hashlib
import json
from pathlib import Path
import socket
import sys

from prepare_joint_matrix import sha, write_profiles


def digest(data):
    value = 2166136261
    for byte in data:
        value = ((value ^ byte) * 16777619) & 0xffffffff
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("prior", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("--board", choices=("stm32", "esp32"), default="stm32")
    parser.add_argument("--expanded", action="store_true", help="Freeze the stage, batch, and bulk workloads.")
    parser.add_argument("--timed", action="store_true", help="Freeze independent releases and paced workloads.")
    parser.add_argument("--pipelined", action="store_true", help="Include paired paced tasks and burst arrivals.")
    parser.add_argument("--early-release", action="store_true",
                        help="Measure an independently released alarm during the report's first inference.")
    parser.add_argument("--streaming", action="store_true",
                        help="Queue back-to-back inference output alongside bursty arrivals.")
    parser.add_argument("--checkpoint", action="store_true",
                        help="Evaluate cross-batch dispatch at complete inference invocations.")
    parser.add_argument("--incremental", action="store_true",
                        help="Measure independently published result records with a buffered control.")
    args = parser.parse_args()
    base, prior, root = (p.resolve() for p in (args.base, args.prior, args.root))
    if (socket.gethostname().split(".")[0] != "leon" or
            not all(Path("/home/leon/esp32-pilot") in p.parents for p in (base, prior, root))):
        raise ValueError("Use leon for the recorded audio corpus")
    sys.path.insert(0, str(prior / "source/tools/stm32_iot_workloads/f4_swd"))
    from window_analysis import decode_window

    recorded = base / "build/f4-recorded-v1"
    manifest = json.loads((recorded / "recorded-inputs.json").read_text())
    corpus = (recorded / "recorded-inputs.bin").read_bytes()
    runtime = base / "build/f4-cross-v1/tflm-runtime"
    original = base / "build/f4-cross-v1/freertos-tflm/workload.elf"
    original_id = sha(original)
    archive = base / "runs/f4-cross-v1/freertos-tflm"
    outputs, sources, tensors, timings, receipts = {}, [], [], [], []
    for segment, structure in enumerate(manifest["segments"]):
        for job in structure["jobs"]:
            if job["model"] == "asc":
                tensor = corpus[job["offset"]:job["offset"] + 960]
                if hashlib.sha256(tensor).hexdigest() != job["sha256"] or digest(tensor) != job["fnv"]:
                    raise ValueError("Recorded acoustic tensor differs")
                sources.append(job["source_id"])
                tensors.append(tensor)
        for reset in (1, 2, 3):
            path = archive / f"r{reset}-asc-window-{segment}" / "verified.json"
            receipt = json.loads(path.read_text())
            raw = path.parent / receipt["capture"]
            if sha(raw) != receipt["capture_sha256"] or receipt["firmware_sha256"] != original_id:
                raise ValueError("Acoustic gold reference mismatch")
            verified = decode_window(raw.read_bytes(), receipt["run_id"], 11, segment, 0, manifest)
            receipts.append(dict(receipt=sha(path), raw=sha(raw), segment=segment, reset=reset))
            for j in verified["jobs"]:
                values = bytes(j["outputs"])
                if outputs.setdefault(j["source_id"], values) != values:
                    raise ValueError("Nonrepeatable acoustic prediction")
                if segment == 0:
                    timings.append(j["end"] - j["start"])
    if len(sources) != 4 or len(set(sources)) != 4 or set(outputs) != set(sources) or len(timings) != 6:
        raise ValueError("Unexpected size of the recorded acoustic comparison")

    output = root / "build/matrix" / args.board
    output.mkdir(parents=True)
    # The maximum int8 score gap is required for a report without verification.
    config = dict(training=[0, 1], evaluation=[2, 3], tail=0, peer=1, margin=255, source_ids=sources)
    (output / "inputs.json").write_text(json.dumps(config, indent=2) + "\n")
    oracle = []
    for index, source in enumerate(sources):
        values = outputs[source]
        signed = [b - 256 if b >= 128 else b for b in values]
        ordered = sorted(signed)
        oracle.append(f"{index} {signed.index(max(signed))} 0 {digest(values)} {ordered[-1] - ordered[-2]}")
    (output / "oracle.txt").write_text("\n".join(oracle) + "\n")
    tensor_rows = ["    {" + ",".join(map(str, x)) + "}" for x in tensors]
    scale = f"{manifest['asc_input_scale']:.9g}"
    (output / "acoustic_inputs.h").write_text(
        "static const unsigned char acoustic_inputs[][960] = {\n" + ",\n".join(tensor_rows) + "\n};\n"
        f"static constexpr float acoustic_input_scale = {scale}f;\n"
        f"static constexpr int acoustic_input_zero = {manifest['asc_input_zero_point']};\n"
    )
    binding = dict(board=args.board, engine="TFLM + CMSIS-NN", model_sha256=sha(runtime / "asc.tflite"),
                   runtime_sha256=sha(runtime / "tflm.a"), original_elf_sha256=original_id, solo=receipts,
                   recorded_input_sha256=sha(recorded / "recorded-inputs.bin"),
                   input_sha256=sha(output / "inputs.json"), oracle_sha256=sha(output / "oracle.txt"), resets=[1, 2, 3])
    # Account for the move from the archived SRAM benchmark to the XIP image.
    unit = (max(timings) * 11 + 9999) // 10000 * 1000
    if args.board == "esp32":
        calibration = base / "runs/esp32-mixed-tinyml-espnn-v1/summary.json"
        response = json.loads(calibration.read_text())["one"]["0"]["jobs"]
        asc, = [j for j in response if j["model"] == "asc"]
        used = base / "build/esp32-serial-expanded-v1/one-espnn/esp-idf"
        binding.update(engine="TFLM + ESP-NN", calibration_sha256=sha(calibration),
                       runtime_sha256=sha(used / "espressif__esp-tflite-micro/libespressif__esp-tflite-micro.a"),
                       acceleration_sha256=sha(used / "espressif__esp-nn/libespressif__esp-nn.a"))
        unit = (asc["response_us"] * 11 + 9999) // 10000 * 1000
    write_profiles(output, binding, config, unit, args.expanded, args.timed, args.pipelined,
                   early_release=args.early_release, streaming=args.streaming, checkpoint=args.checkpoint,
                   incremental=args.incremental)


if __name__ == "__main__":
    main()
