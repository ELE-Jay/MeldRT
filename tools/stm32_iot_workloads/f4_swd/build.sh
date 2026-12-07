#!/usr/bin/env bash
set -euo pipefail
# Usage: build.sh <verified SENSING1 pack> <existing F407 firmware tree> <output>
here=$(cd "$(dirname "$0")" && pwd)
kernel=$1/Middlewares/Third_Party/FreeRTOS/Source
firmware=$2
out=$3
mkdir -p "$out"
flags=(-mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard -std=gnu11 -O2 -g
       -ffunction-sections -fdata-sections -ffreestanding -fno-common
       -DIOTOSBENCH_FREERTOS_HEAP_SIZE=20480 -include "$here/trace.h"
       -I"$firmware/common" -I"$firmware/bsp/stm32f407zg_user/freertos/src"
       -I"$kernel/include" -I"$kernel/portable/GCC/ARM_CM4F")
sources=("$here/workload.c" "$kernel/tasks.c" "$kernel/queue.c" "$kernel/list.c"
         "$kernel/portable/GCC/ARM_CM4F/port.c" "$kernel/portable/MemMang/heap_4.c")
libraries=()
ldscript="$here/ram.ld"
case "${4:-}" in
    ""|--model-replay|--recorded-windows|--layer-windows|--scheduler-stock|--scheduler-kernel|--scheduler-information|--scheduler-report|--scheduler-report-stock|--scheduler-gate|--scheduler-gate-stock) ;;
    *) echo "Unknown build variant: $4" >&2; exit 2 ;;
esac
if [[ ${F407_UART_TX_IRQ:-0} == 1 ]]; then
    [[ ${4:-} == --scheduler-gate-stock ]]
    flags+=(-DF4_UART_IRQ)
fi
if [[ -n "${4:-}" ]]; then
    app=$1/Projects/B-L475E-IOT01A/Applications/SENSING1
    runtime=$1/Middlewares/ST/STM32_AI_Library
    flags+=(-Os -UIOTOSBENCH_FREERTOS_HEAP_SIZE -DIOTOSBENCH_FREERTOS_HEAP_SIZE=12288
            -DF4_MODEL_REPLAY -I"$app/Inc" -I"$runtime/Inc")
    ldscript="$here/ram_models.ld"
    sources+=("$here/model_replay.c" "$app/Src/har_ign.c" "$app/Src/har_ign_data.c"
              "$app/Src/asc.c" "$app/Src/asc_data.c")
    libraries+=("$runtime/lib/NetworkRuntime410_CM4_GCC.a" "$1/Drivers/CMSIS/Lib/GCC/libarm_cortexM4lf_math.a" -lm)
fi
if [[ "${4:-}" = --recorded-windows || "${4:-}" = --layer-windows || "${4:-}" = --scheduler-* ]]; then
    sources[0]="$here/window_jobs.c"
    flags+=(-DF4_WINDOW_REPLAY -I"$out")
fi
if [[ "${4:-}" = --scheduler-* ]]; then
    python3 "$here/scheduler_build_inputs.py" "$kernel" "$firmware/bsp/stm32f407zg_user/freertos/src/FreeRTOSConfig.h" "$out" "$4"
    if [[ "$4" = --scheduler-gate* ]]; then flags+=(-DF4_CONFIDENCE_GATE -flto); fi
    flags=(-I"$out" -I"$here" "${flags[@]}" -DF4_SCHED_TRIAL)
    if [[ "$4" != --scheduler-stock && "$4" != --scheduler-report-stock && "$4" != --scheduler-gate-stock ]]; then
        sources[1]="$out/tasks.c"
        flags+=(-DF4_KERNEL_TRIAL)
    fi
    if [[ "$4" = --scheduler-information || "$4" = --scheduler-report || "$4" = --scheduler-gate ]]; then flags+=(-DF4_INFO_TRIAL); fi
    if [[ "$4" = --scheduler-report* || "$4" = --scheduler-gate* ]]; then flags+=(-DF4_REPORT_TRIAL); fi
fi
if [[ "${4:-}" = --layer-windows || "${4:-}" = --scheduler-* ]]; then
    if [[ "$4" = --layer-windows ]]; then flags+=(-DF4_LAYER_TRACE); fi
    sources+=("$here/layer_hooks.c")
    for op in forward_conv2d_nl_pool forward_dense forward_sm forward_conv2d_nl_pool_integer forward_dense_integer node_convert; do
        libraries+=("-Wl,--wrap=$op")
    done
fi
objects=()
for src in "${sources[@]}"; do
    obj="$out/$(basename "$src" .c).o"
    object_flags=()
    if [[ "${4:-}" = --scheduler-gate* && ( "${src##*/}" = port.c || "${src##*/}" = layer_hooks.c ) ]]; then
        # Keep inline assembly and linker --wrap references visible to the LTO plugin.
        object_flags+=(-fno-lto)
    fi
    arm-none-eabi-gcc "${flags[@]}" "${object_flags[@]}" -c "$src" -o "$obj"
    objects+=("$obj")
done
arm-none-eabi-gcc "${flags[@]}" -nostartfiles --specs=nano.specs --specs=nosys.specs \
    -Wl,--gc-sections,-Map="$out/workload.map" -T "$ldscript" "${objects[@]}" "${libraries[@]}" -o "$out/workload.elf"
if [[ -n "${4:-}" ]]; then
    arm-none-eabi-objcopy -j .vectors -j .text -O binary "$out/workload.elf" "$out/workload.bin"
    arm-none-eabi-objcopy -j .rodata -j .ARM.exidx -j .data -O binary "$out/workload.elf" "$out/ccm-init.bin"
else
    arm-none-eabi-objcopy -O binary "$out/workload.elf" "$out/workload.bin"
fi
arm-none-eabi-nm -S -n "$out/workload.elf" > "$out/symbols.txt"
arm-none-eabi-objdump -h "$out/workload.elf" > "$out/sections.txt"
arm-none-eabi-gcc --version | head -1
arm-none-eabi-size "$out/workload.elf"
sha256sum "${sources[@]}" "$here/build.sh" "$ldscript" "$here/trace.h" \
    "$firmware/common/stm32f407zg_platform.h" \
    "$firmware/bsp/stm32f407zg_user/freertos/src/FreeRTOSConfig.h" > "$out/source-sha256.txt"
(cd "$out"; sha256sum workload.elf workload.bin > SHA256SUMS)
if [[ -n "${4:-}" ]]; then
    sha256sum "$runtime/lib/NetworkRuntime410_CM4_GCC.a" "$1/Drivers/CMSIS/Lib/GCC/libarm_cortexM4lf_math.a" \
        "$here/model_replay.h" >> "$out/source-sha256.txt"
    (cd "$out"; sha256sum ccm-init.bin >> SHA256SUMS)
fi
if [[ "${4:-}" = --recorded-windows || "${4:-}" = --layer-windows || "${4:-}" = --scheduler-* ]]; then
    sha256sum "$here/window_kernel.h" >> "$out/source-sha256.txt"
    (cd "$out"; sha256sum window_inputs.h recorded-inputs.bin recorded-inputs.json >> SHA256SUMS)
fi
if [[ "${4:-}" = --scheduler-* ]]; then
    if [[ "$4" = --scheduler-gate* ]]; then sha256sum "$here/confidence_report.inc" >> "$out/source-sha256.txt"; fi
    sha256sum "$here"/{window_policy.h,window_trial.inc,scheduler_build_inputs.py} "$out/FreeRTOSConfig.h" "$kernel/tasks.c" >> "$out/source-sha256.txt"
    if [[ "$4" != --scheduler-stock && "$4" != --scheduler-report-stock && "$4" != --scheduler-gate-stock ]]; then sha256sum "$here/window_scheduler_kernel.inc" >> "$out/source-sha256.txt"; fi
fi
