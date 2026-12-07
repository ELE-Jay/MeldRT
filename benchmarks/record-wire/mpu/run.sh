#!/usr/bin/env bash
set -euo pipefail
test "$(hostname -s)" = leon
root=$(cd "$(dirname "$0")" && pwd)
stage=$(dirname "$root")
reports=$(dirname "$stage")
base="$reports/stm32-iot-workloads-20261202"
prior="$reports/meldrt-zephyr-20261204-v1"
template="$reports/meldrt-cpu-uart-joint-20261205-v1"
helpers="$reports/meldrt-mixed-arrivals-20261206-v9/wire/mpu/source/tools"
scratch=$(cat "$root/scratch-path")
pilot="$HOME/esp32-pilot"
src="$root/source/firmware/meldrt/zephyr"
z="$pilot/zephyr-v3.7.0-work"
rustc="$pilot/toolchains/meldrt-rust-1.85.1/rustup/toolchains/1.85.1-x86_64-unknown-linux-gnu/bin/rustc"
gp="$prior/build/gperf/extract/usr/bin/gperf"
export PATH="$stage:$pilot/idf-tools/tools/cmake/3.30.2/bin:$z/pyenv/bin:$PATH"
export TMPDIR="$scratch/tmp" ZEPHYR_TOOLCHAIN_VARIANT=gnuarmemb
export GNUARMEMB_TOOLCHAIN_PATH="$base/vendor/gcc-arm-none-eabi-7-2018-q2-update"
export ZEPHYR_BASE="$stage/timed-nnom-stm32/zephyr-v3.7.0-joint"
export PYTHONPATH="$helpers/stm32_iot_workloads/f4_swd:$helpers"
if test "${1:-run}" = build; then
  source "$root/build-and-check.sh"
  exit 0
fi
test -s "$root/build/stm32-mpu-images.tar.gz"
test -s "$stage/timed-nnom-stm32/build/stm32-v2-verified"
py="$z/pyenv/bin/python"
rc=0
"$py" -B "$src/run_mixed_on_leon.py" "$base" "$root" stm32 mpu-joint > "$root/build/mpu-acquisition.log" 2>&1 || rc=$?
if (( rc == 0 )); then
    "$py" -B "$src/run_mixed_on_leon.py" "$base" "$root" stm32 mpu-joint --replay > "$root/build/mpu-replay.log" 2>&1 || rc=$?
fi
if [[ -d "$scratch/runs/stm32-mpu-joint-v1" ]]; then
    tar -C "$scratch" -czf "$root/build/stm32-mpu-runs.tar.gz" runs/stm32-mpu-joint-v1
    gzip -dc "$root/build/stm32-mpu-runs.tar.gz" | tar -C "$scratch" -df -
fi
if (( rc == 0 )); then date -Is > "$root/build/stm32-mpu-verified"; fi
exit "$rc"
