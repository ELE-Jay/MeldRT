#!/usr/bin/env bash
set -euo pipefail
base=$(cd "$1" && pwd)
out=$(cd "$2" && pwd)
here=$(cd "$(dirname "$0")" && pwd)
test "$(hostname -s)" = leon
pilot=/home/leon/esp32-pilot
nnom="$base/vendor/nnom-v0.4.1"
generated="$out/vision-gen"
(
    flock 9
    python3 "$here/prepare_nnom.py" "$nnom" "$generated"
    gcc -O2 -I"$generated" -I"$nnom/inc" "$here/"{model,oracle}.c \
        "$nnom"/src/*/*.c -lm -o "$out/vision-oracle"
    "$out/vision-oracle" > "$out/vision-oracle.txt"
) 9>"$out/vision-inputs.lock"

xtensa="$pilot/idf-tools/tools/xtensa-esp-elf/esp-13.2.0_20230928/xtensa-esp-elf"
zephyr="$pilot/zephyr-v3.7.0-work"
cmake="$pilot/idf-tools/tools/cmake/3.30.2/bin/cmake"
export PATH="$xtensa/bin:$pilot/idf-tools/tools/cmake/3.30.2/bin:$pilot/bin:$PATH"
export ESP_ROM_ELF_DIR="$pilot/idf-tools/tools/esp-rom-elfs/20230320/"
shared=(-DNNOM="$nnom" -DGENERATED="$generated")
kind=${3:-both}
if [[ $kind = both || $kind = zephyr ]]; then
    export ZEPHYR_BASE=${MELDRT_ZEPHYR_BASE:-$zephyr/zephyr}
    export ZEPHYR_TOOLCHAIN_VARIANT=espressif ESPRESSIF_TOOLCHAIN_PATH="$xtensa"
    export C_INCLUDE_PATH="$zephyr/modules/hal/espressif/components/xtensa/esp32/include${C_INCLUDE_PATH:+:$C_INCLUDE_PATH}"
    meldrt_args=()
    if [[ -n ${MELDRT_ZEPHYR_BASE:-} ]]; then
        meldrt_args=(-DZEPHYR_BASE="$ZEPHYR_BASE" -DCONFIG_MELDRT_RUST_SCHEDULER=y
                     -DMELDRT_RUSTC="${MELDRT_RUSTC:?Set the Xtensa Rust compiler}")
    fi
    "$cmake" -G Ninja -S "$here/zephyr" -B "$out/esp32-vision-zephyr" \
        -DBOARD=esp32_devkitc_wroom/esp32/procpu \
        -DZEPHYR_MODULES="$zephyr/modules/hal/espressif" \
        -DCMAKE_MAKE_PROGRAM="$zephyr/pyenv/bin/ninja" \
        -DPython3_EXECUTABLE="$zephyr/pyenv/bin/python" "${shared[@]}" "${meldrt_args[@]}"
    "$cmake" --build "$out/esp32-vision-zephyr" -j3
fi
if [[ $kind = both || $kind = freertos ]]; then
    export IDF_PATH="$pilot/esp-idf-v5.2.5" IDF_TOOLS_PATH="$pilot/idf-tools"
    export IDF_PYTHON_ENV_PATH="$pilot/idf-python-env"
    export PATH="$IDF_PYTHON_ENV_PATH/bin:$PATH"
    cfg="$out/sdkconfig.vision-freertos"
    if [[ ! -f "$cfg" ]]; then
        cp "$base/build/esp32-serial-expanded-v1/sdkconfig.one-reference" "$cfg"
    fi
    "$cmake" -G Ninja -S "$here/idf" -B "$out/esp32-vision-freertos" \
        -DSDKCONFIG="$cfg" -DPYTHON="$IDF_PYTHON_ENV_PATH/bin/python" \
        -DTRACE_HEADER="$base/build/esp32-serial-expanded-v1/esp32_mixed/main/switch_trace.h" \
        "${shared[@]}"
    "$cmake" --build "$out/esp32-vision-freertos" -j3
fi
