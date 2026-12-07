#!/usr/bin/env bash
set -euo pipefail
test "$(hostname -s)" = leon
base=$(realpath "$1")
root=$(realpath "$2")
prior=$(realpath "$3")
native=${5:-rtthread}
case "$native" in rtthread|threadx|freertos-f4) ;; *) exit 1 ;; esac
out="$root/build/stm32-$native"
vision=$root/source/tools/stm32_iot_workloads/vision
firmware=/home/leon/esp32-pilot/audit-workspace/firmware
rt=$base/vendor/rtthread-f407
port=$rt/libcpu/arm/cortex-m4
config=$firmware/bsp/stm32f407zg/rt_thread/rtconfig.h
generated=$base/build/tinyml-platform-expansion-v1/vision-gen
if [[ ${MELDRT_NNOM_ALIGNED_WEIGHTS:-0} == 1 ]]; then
    test -n "${MELDRT_NNOM_CMSIS_NN:-}"
    generated="$root/build/vision-gen"
fi
inputs=$(realpath "${6:-$prior/build/mixed/calibration}")
nnom=$base/vendor/nnom-v0.4.1
if [[ ${MELDRT_NNOM_CCM_DATA:-0} == 1 ]]; then
    test -n "${MELDRT_NNOM_CMSIS_NN:-}"
    nnom="$root/build/nnom-ccm"
    sha256sum --status -c "$nnom/SHA256SUMS"
fi
case "${4:-}" in
    ''|speed) ;;
    *) exit 1 ;;
esac
export PATH="$base/vendor/gcc-arm-none-eabi-7-2018-q2-update/bin:$PATH"
mkdir -p "$out/obj"
arch=(-mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard)
flags=("${arch[@]}" -std=gnu11 -Os -g -ffunction-sections -fdata-sections -fno-common -ffreestanding
       -I"$firmware/common" -I"$vision" -I"$nnom/inc" -I"$generated" -I"$inputs")
if [[ ${MELDRT_NNOM_CCM_DATA:-0} == 1 ]]; then
    flags+=(-DMELDRT_NNOM_CCM_DATA)
fi
models=("$vision/model.c" "$nnom"/src/*/*.c)
libs=(-lm)
if [[ -n ${MELDRT_NNOM_CMSIS_NN:-} ]]; then
    test -z "${MELDRT_TFLM_MATRIX_LINK:-}"
    test "$(realpath "$MELDRT_NNOM_CMSIS_NN")" = "$root/build/nnom-cmsis-nn"
    flags+=(-DNNOM_USING_CMSIS_NN -DARM_MATH_DSP -DARM_NN_TRUNCATE -I"$MELDRT_NNOM_CMSIS_NN/include")
    libs=("$MELDRT_NNOM_CMSIS_NN/libcmsis-nn.a" -lm)
fi
if [[ -n ${MELDRT_TFLM_MATRIX_LINK:-} ]]; then
    test "$(realpath "$MELDRT_TFLM_MATRIX_LINK")" = "$root/build/acoustic-runtime"
    models=("$MELDRT_TFLM_MATRIX_LINK/model_blobs.S")
    libs=("$MELDRT_TFLM_MATRIX_LINK/acoustic.o" "$MELDRT_TFLM_MATRIX_LINK/tflm.a" -lstdc++ -lm)
fi
sources=("$vision/zephyr/joint.c" "${models[@]}")
extra_link=()
if [[ "$native" == rtthread ]]; then
    test "$(cat "$rt/REVISION")" = dc3da6d87fa980b5e4fe2f73a828708e69182b90
    printf '#include "%s"\n#undef RT_DEBUGING_ASSERT\n' "$config" > "$out/rtconfig.h"
    flags+=(-DMELDRT_RTTHREAD -D__RT_KERNEL_SOURCE__ -I"$out" -I"$rt/include"
            -I"$rt/src" -I"$rt/src/klibc" -I"$rt/libcpu/arm/common" -I"$port")
    sources+=("$port/context_gcc.S" "$port/cpuport.c"
             "$rt"/src/klibc/{kerrno,kstdio,kstring,rt_vsnprintf_tiny}.c)
    for file in "$rt"/src/*.c; do
        case "${file##*/}" in cpu_mp.c|scheduler_mp.c) ;; *) sources+=("$file") ;; esac
    done
    port_inputs=("$out/rtconfig.h" "$config" "$rt/REVISION")
elif [[ "$native" == threadx ]]; then
    tx=/home/leon/esp32-pilot/threadx-6.2.1_rel
    port="$tx/ports/cortex_m4/gnu"
    flags+=(-DMELDRT_THREADX -DTX_TIMER_TICKS_PER_SECOND=1000 -DTX_TIMER_PROCESS_IN_ISR
            -I"$tx/common/inc" -I"$port/inc")
    sed -e 's/SYSTEM_CLOCK      =   6000000/SYSTEM_CLOCK      =   168000000/' \
        -e 's@SYSTEM_CLOCK / 100)@SYSTEM_CLOCK / 1000)@' -e 's/0x40FF0000/0xE0FF0000/' \
        "$port/example_build/tx_initialize_low_level.S" > "$out/low_level.S"
    grep -Fq 'SYSTEM_CLOCK      =   168000000' "$out/low_level.S"
    grep -Fq 'SYSTEM_CLOCK / 1000' "$out/low_level.S"
    mkdir -p "$out/obj/threadx"
    printf '%s\0' "$tx"/common/src/*.c "$port"/src/*.S |
        xargs -0 -P4 -I{} sh -c 'input=$1; dest=$2; shift 2
            arm-none-eabi-gcc "$@" -c "$input" -o "$dest/$(basename "${input%.*}").o"
        ' _ {} "$out/obj/threadx" "${flags[@]}"
    arm-none-eabi-ar rcsD "$out/threadx.a" "$out/obj/threadx/"*.o
    sources+=("$out/low_level.S")
    extra_link=("$out/threadx.a" -Wl,--defsym,_vectors=0x08000000,--defsym,__RAM_segment_used_end__=end)
    port_inputs=("$out/threadx.a" "$port/inc/tx_port.h" "$port/example_build/tx_initialize_low_level.S"
                 "$tx"/common/src/*.c "$port"/src/*.S)
else
    fr="$base/vendor/pack-verified/Middlewares/Third_Party/FreeRTOS/Source"
    port="$fr/portable/GCC/ARM_CM4F"
    config="$firmware/bsp/stm32f407zg_user/freertos/src/FreeRTOSConfig.h"
    sed -E -e 's/^(#define configMAX_PRIORITIES +)4$/\18/' \
        -e 's/^(#define configUSE_TIME_SLICING +)1$/\10/' \
        -e 's/^(#define configSUPPORT_DYNAMIC_ALLOCATION +)1$/\10/' \
        -e 's/^(#define configSUPPORT_STATIC_ALLOCATION +)0$/\11/' \
        -e '/^#define INCLUDE_vTaskDelay +1$/a #define INCLUDE_vTaskPrioritySet 1' \
        "$config" > "$out/FreeRTOSConfig.h"
    flags+=(-DMELDRT_FREERTOS_F4 -I"$out" -I"$fr/include" -I"$port")
    sources+=("$fr"/{tasks,queue,list}.c "$port/port.c")
    port_inputs=("$config" "$out/FreeRTOSConfig.h" "$fr"/include/*.h "$port/portmacro.h")
fi
objects=()
for file in "${sources[@]}"; do
    obj="$out/obj/$(basename "${file%.*}").o"
    optimization=()
    if [[ ${4:-} == speed && $file == "$nnom"/src/* ]]; then
        optimization=(-O3)
    fi
    arm-none-eabi-gcc "${flags[@]}" "${optimization[@]}" -c "$file" -o "$obj"
    objects+=("$obj")
done
arm-none-eabi-gcc "${arch[@]}" -Os -nostartfiles --specs=nano.specs --specs=nosys.specs \
    -Wl,--gc-sections,-Map="$out/workload.map" -T "$vision/flash_joint.ld" "${objects[@]}" \
    "${extra_link[@]}" "${libs[@]}" -o "$out/workload.elf"
arm-none-eabi-objcopy -O binary "$out/workload.elf" "$out/workload.bin"
arm-none-eabi-nm -S -n "$out/workload.elf" > "$out/symbols.txt"
arm-none-eabi-size "$out/workload.elf"
adapter=${native//-/_}
sha256sum "$out/workload.elf" "$out/workload.bin" "$vision/flash_joint.ld" "${port_inputs[@]}" \
    "$vision/zephyr/joint_$adapter.h" "$vision/zephyr/joint_${adapter}_boot.inc" \
    "$vision/zephyr/"joint_f407_{uart.h,boot.inc} "${sources[@]}" \
    "$generated/"mnist_{weights,images}.h "$inputs/mixed_inputs.h" > "$out/SHA256SUMS"
if [[ -n ${MELDRT_NNOM_CMSIS_NN:-} ]]; then
    grep -Eq ' [Tt] arm_convolve_HWC_q7_[a-z_]+$' "$out/symbols.txt"
    sha256sum "$MELDRT_NNOM_CMSIS_NN/libcmsis-nn.a" >> "$out/SHA256SUMS"
fi
if [[ ${MELDRT_NNOM_CCM_DATA:-0} == 1 ]]; then
    grep -Eq '^100[0-9a-f]{5} .* nnom_tensor_arena$' "$out/symbols.txt"
fi
if [[ -n ${MELDRT_TFLM_MATRIX_LINK:-} ]]; then
    sha256sum "$MELDRT_TFLM_MATRIX_LINK/"{acoustic.o,tflm.a,asc.tflite} \
              "$vision/tflm_matrix.cpp" "$inputs/acoustic_inputs.h" >> "$out/SHA256SUMS"
fi
