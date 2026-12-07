#!/usr/bin/env bash
# Pinned upstream interpreter and its bundled CMSIS-NN port. No Arduino board runtime.
set -euo pipefail
b=$1
job=${2:-all}
here=$(cd "$(dirname "$0")" && pwd)
rev=7948b85e020470a30a83bf00e10fc43b486bfcba
t="$b/vendor/cross-v1/tflite-micro-arduino-examples-$rev/src"
out="$b/build/f4-cross-v1/tflm-runtime"
mkdir -p "$out/objects"
export PATH="$b/vendor/gcc-arm-none-eabi-7-2018-q2-update/bin:$PATH"
cd "$t"
cflags=(-mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard -Os -g1
        -ffunction-sections -fdata-sections -DNDEBUG -DTF_LITE_STATIC_MEMORY -DARDUINO
        -DTF_LITE_STRIP_ERROR_STRINGS -I. -Ithird_party/flatbuffers/include
        -Ithird_party/gemmlowp -Ithird_party/ruy -Ithird_party/cmsis_nn/Include
        -Ithird_party/cmsis/CMSIS/Core/Include)
cxxflags=(-std=gnu++14 -fno-exceptions -fno-rtti -fno-threadsafe-statics -fno-use-cxa-atexit)
if [[ $job = all || $job = library ]]; then
    lite=tensorflow/lite
    m="$lite/micro"
    sources=("$lite"/core/api/*.cpp "$lite/core/c/common.cpp" "$lite/schema/schema_utils.cpp"
             "$lite/kernels/kernel_util.cpp" "$lite/kernels/internal/quantization_util.cpp"
             "$lite/kernels/internal/portable_tensor_utils.cpp" "$lite/kernels/internal/reference/portable_tensor_utils.cpp"
             "$m"/{flatbuffer_utils,memory_helpers,micro_allocation_info,micro_allocator,micro_context,micro_graph,micro_interpreter,micro_log,micro_profiler,micro_resource_variable,micro_string,micro_utils}.cpp
             "$m"/arena_allocator/*.cpp "$m"/memory_planner/*.cpp "$m"/tflite_bridge/*.cpp
             "$m"/kernels/{conv_common,depthwise_conv_common,fully_connected_common,kernel_util,pooling_common,softmax_common}.cpp
             "$m"/kernels/cmsis_nn/{conv,depthwise_conv,fully_connected,pooling,softmax}.cpp)
    csrc=(third_party/cmsis_nn/Source/*/*.c)
    compile='s=$1; out=$2; cc=$3; shift 3; obj="$out/objects/${s//\//_}.o"; "$cc" "$@" -c "$s" -o "$obj"'
    printf '%s\n' "${sources[@]}" | xargs -P4 -I{} bash -c "$compile" _ {} "$out" arm-none-eabi-g++ "${cflags[@]}" "${cxxflags[@]}"
    printf '%s\n' "${csrc[@]}" | xargs -P4 -I{} bash -c "$compile" _ {} "$out" arm-none-eabi-gcc "${cflags[@]}" -std=gnu11
    arm-none-eabi-ar rcs "$out/tflm.a" "$out"/objects/*.o
    sha256sum "${sources[@]}" "${csrc[@]}" "$out/tflm.a" > "$out/library.sha256"
fi
if [[ $job = all || $job = adapter ]]; then
    arm-none-eabi-g++ "${cflags[@]}" "${cxxflags[@]}" -DF4_WINDOW_REPLAY -I"$here" \
        -c "$here/model_tflm.cpp" -o "$out/model_tflm.o"
fi
if [[ $job = layers ]]; then
    arm-none-eabi-g++ "${cflags[@]}" "${cxxflags[@]}" -DF4_WINDOW_REPLAY -DF4_LAYER_TRACE -I"$here" \
        -c "$here/model_tflm.cpp" -o "$out/model_tflm_layers.o"
fi
