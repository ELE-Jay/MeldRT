#!/usr/bin/env bash
# Use the archived TFLM and ESP-NN binaries with the same deferred diagnostics.
set -euo pipefail
test "$(hostname -s)" = leon
base=$(realpath "$1")
root=$(realpath "$2")
pilot=/home/leon/esp32-pilot
case "$base" in "$pilot"/*) ;; *) exit 1 ;; esac
case "$root" in "$pilot"/*) ;; *) exit 1 ;; esac
scratch=$(realpath "$(cat "$root/scratch-path")")
case "$scratch" in /dev/shm/meldrt-*) ;; *) exit 1 ;; esac
runtime="$root/build/acoustic-runtime"
archive="$base/build/esp32-serial-expanded-v1/one-espnn"
inputs="$root/build/matrix/esp32"
xtensa="$pilot/idf-tools/tools/xtensa-esp-elf/esp-13.2.0_20230928/xtensa-esp-elf/bin/xtensa-esp32-elf"
test -s "$inputs/acoustic_inputs.h"
mkdir "$runtime"

for component in esp-tflite-micro esp-nn; do
    provider="$archive/esp-idf/espressif__$component/libespressif__$component.a"
    name=tflm
    if [[ $component == esp-nn ]]; then name=esp_nn; fi
    # The direct printf calls in the engine bypass its DebugLog callback.
    "$xtensa-objcopy" -D --redefine-sym printf=vision_diagnostic_printf \
        "$provider" "$scratch/$name.a"
    ln -s "$scratch/$name.a" "$runtime/$name.a"
    sha256sum "$provider" "$runtime/$name.a" >> "$runtime/libraries.sha256"
done
"$xtensa-nm" -u "$runtime/tflm.a" "$runtime/esp_nn.a" | awk '
    $1 == "U" && $2 == "vision_diagnostic_printf" { found=1 }
    $1 == "U" && $2 == "printf" { direct=1 }
    END { exit !(found && !direct) }'

ln "$base/build/f4-cross-v1/tflm-runtime/asc.tflite" "$runtime/asc.tflite"
printf '.section .rodata.meldrt_asc,"a"\n.balign 16\n.global f4_asc_model\nf4_asc_model:\n.incbin "%s"\n' \
    "$runtime/asc.tflite" > "$runtime/model_blobs.S"
printf '#include <errno.h>\nint *__errno(void) { return &errno; }\n' > "$runtime/zephyr_errno.c"

python3 -B - "$archive" "$root" "$inputs" "$runtime" <<'PY'
import json
from pathlib import Path
import shlex
import subprocess
import sys

archive, root, inputs, runtime = map(Path, sys.argv[1:])
commands = json.loads((archive / "compile_commands.json").read_text())
source, = [entry for entry in commands if entry["file"].endswith("/model_tflm.cpp")]
command = shlex.split(source["command"])
command[command.index("-o") + 1] = str(runtime / "acoustic.o")
command[command.index("-c") + 1] = str(root / "source/tools/stm32_iot_workloads/vision/tflm_matrix.cpp")
command.insert(1, "-I" + str(inputs))
(runtime / "compiler-command.json").write_text(json.dumps(command, indent=2) + "\n")
subprocess.run(command, check=True, cwd=source["directory"])
PY
