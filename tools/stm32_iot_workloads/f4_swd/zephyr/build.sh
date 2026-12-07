#!/usr/bin/env bash
# Reuse the archived TFLM object, model blobs, input tensors and board overlay.
set -euo pipefail
base=$(cd "$1" && pwd)
out=$2
here=$(cd "$(dirname "$0")" && pwd)
pilot=/home/leon/esp32-pilot
workspace=$pilot/zephyr-v3.7.0-work
arm=$base/vendor/gcc-arm-none-eabi-7-2018-q2-update
modules=$base/vendor/zephyr-arm-modules
tflm=$base/build/f4-cross-v1/tflm-runtime
export ZEPHYR_BASE=${MELDRT_ZEPHYR_BASE:-$workspace/zephyr}
export ZEPHYR_TOOLCHAIN_VARIANT=gnuarmemb
export GNUARMEMB_TOOLCHAIN_PATH=$arm
export PATH="$pilot/idf-tools/tools/cmake/3.30.2/bin:$workspace/pyenv/bin:$arm/bin:$PATH"
meldrt_args=()
expect_meldrt=0
if [[ -n ${MELDRT_ZEPHYR_BASE:-} ]]; then
    expect_meldrt=1
    meldrt_args=(-DZEPHYR_BASE="$ZEPHYR_BASE" -DCONFIG_MELDRT_RUST_SCHEDULER=y)
    if [[ -n ${MELDRT_RUSTC:-} ]]; then
        meldrt_args+=(-DMELDRT_RUSTC="$MELDRT_RUSTC")
    fi
fi
mkdir -p "$out"
arm-none-eabi-objcopy --rename-section .model_workspace=.ccm_noinit.tflm \
    --rename-section .har_arena=.noinit.har_arena \
    "$tflm/model_tflm.o" "$out/model_tflm.o"
cmake -GNinja -S "$here" -B "$out" \
    -DBOARD=black_f407zg_pro \
    -DZEPHYR_MODULES="$modules/cmsis;$modules/hal_stm32" \
    -DPYTHON_EXECUTABLE="$workspace/pyenv/bin/python" \
    -DDTC_OVERLAY_FILE="$here/black_f407zg_pro.overlay" \
    -DF407_COMMON="$pilot/audit-workspace/firmware/common" \
    -DINPUTS="$base/build/f4-recorded-v1" -DTFLM="$tflm" \
    -DTFLM_OBJECT="$out/model_tflm.o" "${meldrt_args[@]}"
cmake --build "$out" -j4
arm-none-eabi-nm -S -n "$out/zephyr/zephyr.elf" > "$out/symbols.txt"
awk -v expected="$expect_meldrt" '
    $NF == "meldrt_zephyr_prio_cmp" && $(NF-1) == "T" { comparison = 1 }
    $NF == "meldrt_zephyr_should_preempt" && $(NF-1) == "T" { preemption = 1 }
    END { exit !(expected ? (comparison && preemption) : !(comparison || preemption)) }
' "$out/symbols.txt" || { echo "Unexpected scheduler symbols for selected Zephyr variant" >&2; exit 1; }
