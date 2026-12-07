#!/usr/bin/env bash
set -euo pipefail
base=$(cd "$1" && pwd)
app=$(cd "$2" && pwd)
test "$(hostname)" = leon
pilot=/home/leon/esp32-pilot
out="$base/build/esp32-serial-expanded-v1"
prior="$base/build/esp32-serial-peer-v1"
mkdir -p "$out"
export IDF_PATH="$pilot/esp-idf-v5.2.5" IDF_TOOLS_PATH="$pilot/idf-tools"
export IDF_PYTHON_ENV_PATH="$pilot/idf-python-env"
export ESP_ROM_ELF_DIR="$pilot/idf-tools/tools/esp-rom-elfs/20230320/"
export PATH="$pilot/idf-tools/tools/xtensa-esp-elf/esp-13.2.0_20230928/xtensa-esp-elf/bin:$pilot/idf-python-env/bin:$pilot/bin:$PATH"
cmake="$pilot/idf-tools/tools/cmake/3.30.2/bin/cmake"
for engine in reference espnn; do
    espnn=OFF
    if [[ $engine == espnn ]]; then espnn=ON; fi
    for core in one two; do
        name="$core-$engine"
        config="$out/sdkconfig.$name"
        if [[ ! -f $config ]]; then cp "$prior/sdkconfig.$core" "$config"; fi
        "$cmake" -G Ninja -S "$app" -B "$out/$name" \
            -DSDKCONFIG="$config" -DPYTHON="$IDF_PYTHON_ENV_PATH/bin/python" \
            -DTINYML_ESP_NN="$espnn" -DTINYML_SERIAL_PEER=ON -DTINYML_SERIAL_SCALE=ON \
            > "$out/configure-$name.log" 2>&1 || { tail -20 "$out/configure-$name.log"; exit 1; }
        "$cmake" --build "$out/$name" -j4 > "$out/build-$name.log" 2>&1 ||
            { grep -E 'Error|error:|FAILED|overflow' "$out/build-$name.log" | tail -20; exit 1; }
        echo "Built $name"
    done
done
