#!/usr/bin/env bash
set -euo pipefail
test "$(hostname -s)" = leon
base=$(realpath "$1")
root=$(realpath "$2")
prior=$(realpath "$3")
inputs=$(realpath "${5:-$prior/build/mixed/esp32}")
out=$root/build/esp32-freertos
pilot=/home/leon/esp32-pilot
vision=$root/source/tools/stm32_iot_workloads/vision
generated=$base/build/tinyml-platform-expansion-v1/vision-gen
options=()
if [[ -n ${MELDRT_TFLM_MATRIX_LINK:-} ]]; then
    test "$(realpath "$MELDRT_TFLM_MATRIX_LINK")" = "$root/build/acoustic-runtime"
    options+=(-DMELDRT_TFLM_MATRIX_LINK="$MELDRT_TFLM_MATRIX_LINK")
fi
case "${4:-}" in
    '') ;;
    speed) options+=(-DMELDRT_NNOM_OPTIMIZE_SPEED=ON) ;;
    *) exit 1 ;;
esac
if [[ ${MELDRT_NNOM_PAIRED_Q7:-0} == 1 ]]; then
    [[ -z ${MELDRT_TFLM_MATRIX_LINK:-} && ${4:-} == speed ]]
    options+=(-DMELDRT_NNOM_PAIRED_Q7=ON)
fi
export IDF_PATH="$pilot/esp-idf-v5.2.5" IDF_TOOLS_PATH="$pilot/idf-tools"
export IDF_PYTHON_ENV_PATH="$pilot/idf-python-env" IDF_COMPONENT_MANAGER=0
export ESP_ROM_ELF_DIR="$pilot/idf-tools/tools/esp-rom-elfs/20230320/"
export PATH="$IDF_PYTHON_ENV_PATH/bin:$pilot/idf-tools/tools/cmake/3.30.2/bin:$pilot/bin:$pilot/idf-tools/tools/xtensa-esp-elf/esp-13.2.0_20230928/xtensa-esp-elf/bin:$PATH"
mkdir -p "$out"
cp "$base/build/esp32-serial-expanded-v1/sdkconfig.one-reference" "$out/sdkconfig"
cmake -G Ninja -S "$vision/idf" -B "$out" -DSDKCONFIG="$out/sdkconfig" \
    -DPYTHON="$IDF_PYTHON_ENV_PATH/bin/python" -DMELDRT_JOINT=y \
    -DNNOM="$base/vendor/nnom-v0.4.1" -DGENERATED="$generated" \
    -DMIXED_CONFIG_DIR="$inputs" "${options[@]}"
cmake --build "$out" -j4
grep -Fxq CONFIG_FREERTOS_UNICORE=y "$out/sdkconfig"
grep -Fxq CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ=240 "$out/sdkconfig"
grep -Fxq CONFIG_FREERTOS_HZ=1000 "$out/sdkconfig"
mkdir -p "$out/images"
ln -sfnT ../tinyml_vision.bin "$out/images/application.bin"
ln -sfnT ../bootloader/bootloader.bin "$out/images/bootloader.bin"
ln -sfnT ../partition_table/partition-table.bin "$out/images/partitions.bin"
sha256sum "$out/tinyml_vision.elf" "$out/sdkconfig" "$out/images/"*.bin \
    "$vision/zephyr/joint.c" "$vision/zephyr/joint_freertos.h" "$vision/model.c" \
    "$generated/"mnist_{weights,images}.h "$inputs/mixed_inputs.h" > "$out/SHA256SUMS"
if [[ ${MELDRT_NNOM_PAIRED_Q7:-0} == 1 ]]; then
    xtensa-esp32-elf-nm -S -n "$out/tinyml_vision.elf" > "$out/symbols.txt"
    grep -q ' T __wrap_local_convolve_HWC_q7_nonsquare$' "$out/symbols.txt"
    sha256sum "$vision/nnom_paired_q7.c" >> "$out/SHA256SUMS"
fi
if [[ -n ${MELDRT_TFLM_MATRIX_LINK:-} ]]; then
    sha256sum "$MELDRT_TFLM_MATRIX_LINK/"{acoustic.o,tflm.a,esp_nn.a,model_blobs.S,asc.tflite} \
              "$vision/tflm_matrix.cpp" "$inputs/acoustic_inputs.h" >> "$out/SHA256SUMS"
fi
