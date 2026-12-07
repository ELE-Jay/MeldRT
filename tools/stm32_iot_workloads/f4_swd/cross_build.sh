#!/usr/bin/env bash
# Build only on leon. Inputs are the existing authenticated pack and frozen tensors.
set -euo pipefail
base=$1
os=$2
engine=$3
out=$4
here=$(cd "$(dirname "$0")" && pwd)
firmware=/home/leon/esp32-pilot/audit-workspace/firmware
pack="$base/vendor/pack-verified"
tx=/home/leon/esp32-pilot/threadx-6.2.1_rel
port="$tx/ports/cortex_m4/gnu"
fr="$pack/Middlewares/Third_Party/FreeRTOS/Source"
app="$pack/Projects/B-L475E-IOT01A/Applications/SENSING1"
st="$pack/Middlewares/ST/STM32_AI_Library"
export PATH="$base/vendor/gcc-arm-none-eabi-7-2018-q2-update/bin:$PATH"
mkdir -p "$out/obj"
if [[ $engine != vision ]]; then
    cp "$base"/build/f4-recorded-v1/{recorded-inputs.bin,recorded-inputs.json,window_inputs.h} "$out/"
fi
arch=(-mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard)
flags=("${arch[@]}" -Os -g -ffunction-sections -fdata-sections -fno-common -ffreestanding
       -DF4_WINDOW_REPLAY -I"$here" -I"$out" -I"$firmware/common")
link_flags=()
sources=("$here/window_jobs.c")
objects=()
libs=()
script="$here/ram_models.ld"
case "$os" in
    freertos)
        flags+=(-include "$here/trace.h" -DIOTOSBENCH_FREERTOS_HEAP_SIZE=12288
                -I"$firmware/bsp/stm32f407zg_user/freertos/src" -I"$fr/include" -I"$fr/portable/GCC/ARM_CM4F")
        sources+=("$fr/tasks.c" "$fr/queue.c" "$fr/list.c" "$fr/portable/GCC/ARM_CM4F/port.c" "$fr/portable/MemMang/heap_4.c")
        ;;
    meldrt)
        meldrt="${MELDRT_SOURCE:?MeldRT source directory}"
        rust_library="${MELDRT_STATICLIB:?MeldRT Cortex-M4 archive}"
        flags+=(-DF4_MELDRT)
        if [[ ${F407_UART_TX_IRQ:-0} == 1 || $engine == st-gate ]]; then
            [[ $engine != vision ]]
            flags+=(-DF4_UART_IRQ)
        fi
        sources+=("$meldrt/vision_adapter.c")
        libs+=("$rust_library")
        ;;
    threadx)
        flags+=(-DF4_THREADX -DTX_ENABLE_EXECUTION_CHANGE_NOTIFY -DTX_TIMER_TICKS_PER_SECOND=1000
                -DTX_TIMER_PROCESS_IN_ISR -I"$tx/common/inc" -I"$port/inc")
        # TIM2 (0x60) precedes the tick. ThreadX waits inside PendSV when idle,
        # so the 1-kHz tick must still preempt PendSV on this Cortex-M port.
        sed -e 's/SYSTEM_CLOCK      =   6000000/SYSTEM_CLOCK      =   168000000/' \
            -e 's@SYSTEM_CLOCK / 100)@SYSTEM_CLOCK / 1000)@' -e 's/0x40FF0000/0xE0FF0000/' \
            "$port/example_build/tx_initialize_low_level.S" > "$out/low_level.S"
        sources+=("$here/window_threadx.c" "$out/low_level.S")
        lib="$out/obj/threadx.a"
        mkdir -p "$out/obj/threadx"
        printf '%s\n' "$tx"/common/src/*.c "$port"/src/*.S |
            xargs -P4 -I{} sh -c 's=$1; d=$2; shift 2; arm-none-eabi-gcc "$@" -c "$s" -o "$d/$(basename "${s%.*}").o"' _ {} "$out/obj/threadx" "${flags[@]}"
        arm-none-eabi-ar rcs "$lib" "$out"/obj/threadx/*.o
        libs+=("$lib" -Wl,--defsym,_vectors=0x20000000,--defsym,__RAM_segment_used_end__=end)
        ;;
    rtx5)
        rtx="$base/vendor/cmsis-5.9.0-rtos2"
        core="$base/vendor/cmsis-5.9.0-core"
        flags+=(-DF4_RTX5 -DARMCM4_FP -DEVR_RTX_DISABLE -DOS_DYNAMIC_MEM_SIZE=10240
                -DOS_ROBIN_ENABLE=0 -I"$rtx/Include" -I"$rtx/RTX/Include" -I"$rtx/RTX/Config"
                -I"$core/CMSIS/Core/Include" -I"$core/Device/ARM/ARMCM4/Include")
        printf '#define CMSIS_device_header "ARMCM4_FP.h"\n' > "$out/RTE_Components.h"
        # Observe the incoming thread at the shared exception-return site.
        python3 - "$rtx/RTX/Source/GCC/irq_armv7m.S" "$out/rtx_irq.S" <<'PY'
from pathlib import Path
import sys

code = Path(sys.argv[1]).read_text()
anchor = "SVC_ContextRestore:\n"
if code.count(anchor) != 1:
    raise ValueError("Unexpected RTX5 Cortex-M context port")
Path(sys.argv[2]).write_text(code.replace(anchor, anchor +
    "        push {r0-r3, r12, lr}\n        mov r0,r2\n"
    "        bl sample_task_switch\n        pop {r0-r3, r12, lr}\n"))
PY
        sources+=("$here/window_rtx5.c" "$out/rtx_irq.S" "$rtx/RTX/Config/RTX_Config.c"
                  "$rtx/Source/os_systick.c" "$rtx"/RTX/Source/rtx_*.c)
        ;;
    rtthread|rtthread-rust)
        rt="$base/vendor/rtthread-f407"
        config="$firmware/bsp/stm32f407zg/rt_thread"
        port="$rt/libcpu/arm/cortex-m4"
        flags+=(-DF4_RTTHREAD -D__RT_KERNEL_SOURCE__ -I"$config" -I"$rt/include"
                -I"$rt/src" -I"$rt/src/klibc" -I"$rt/libcpu/arm/common" -I"$port")
        link_flags+=(-flto -Os)
        rust_scheduler_src=
        if [[ $os = rtthread-rust ]]; then
            test "$(cat "$rt/REVISION")" = dc3da6d87fa980b5e4fe2f73a828708e69182b90
            rust_scheduler_src="${RTTHREAD_RUST_SRC:-$here/../../../third_party/os/rt-thread/src}"
            rust_scheduler_src=$(cd "$rust_scheduler_src" && pwd)
            toolchain=/home/leon/esp32-pilot/toolchains/meldrt-rust-1.85.1
            export RUSTUP_HOME="$toolchain/rustup" CARGO_HOME="$toolchain/cargo"
            "$CARGO_HOME/bin/rustc" +1.85.1 -vV > "$out/rtthread-rustc.txt"
            "$CARGO_HOME/bin/rustc" +1.85.1 --edition=2021 --crate-name meldrt_rtthread_scheduler \
                --crate-type staticlib --target thumbv7em-none-eabihf -C opt-level=z -C panic=abort \
                -C codegen-units=1 -C lto=fat "$rust_scheduler_src/scheduler_rust.rs" \
                -o "$out/obj/meldrt_rtthread_scheduler.a"
            flags+=(-DRT_USING_MELDRT_SCHED)
            libs+=("$out/obj/meldrt_rtthread_scheduler.a")
        fi
        # The SRAM image omits the formatted assertion/backtrace path. Stack overflow checks stay enabled.
        printf '#include "%s"\n#undef RT_DEBUGING_ASSERT\n' "$config/rtconfig.h" > "$out/rtconfig.h"
        # Instrument the actual exception-return path. Leave ready-list selection and IPC intact.
        python3 - "$port/context_gcc.S" "$out/context_gcc.S" <<'PY'
from pathlib import Path
import sys

code = Path(sys.argv[1]).read_text()
anchor = "switch_to_thread:\n"
if code.count(anchor) != 1:
    raise ValueError("Unexpected RT-Thread Cortex-M context port")
Path(sys.argv[2]).write_text(code.replace(anchor, anchor +
    "    PUSH {r0-r3, r12, lr}\n    BL sample_rtthread_switch\n    POP {r0-r3, r12, lr}\n"))
PY
        sources+=("$here/window_rtthread.c" "$out/context_gcc.S" "$port/cpuport.c")
        for source in "$rt"/src/*.c; do
            case "${source##*/}" in
                cpu_mp.c|scheduler_mp.c) continue ;;
                scheduler_comm.c|scheduler_up.c)
                    if [[ $os = rtthread-rust ]]; then source="$rust_scheduler_src/${source##*/}"; fi
                    ;;
            esac
            sources+=("$source")
        done
        sources+=("$rt"/src/klibc/{kerrno,kstdio,kstring,rt_vsnprintf_tiny}.c)
        ;;
    *) exit 2 ;;
esac
case "$engine" in
    vision)
        vision="$here/../vision"
        nnom="$base/vendor/nnom-v0.4.1"
        generated="$out/vision-gen"
        python3 "$vision/prepare_nnom.py" "$nnom" "$generated"
        sources[0]="$vision/f4_app.c"
        sources+=("$vision/model.c" "$nnom"/src/*/*.c)
        flags+=(-DVISION_WORKERS=1 -I"$vision" -I"$generated" -I"$nnom/inc")
        script="$vision/ram_vision.ld"
        ;;
    st|st-gate)
        flags+=(-I"$app/Inc" -I"$st/Inc")
        sources+=("$here/model_replay.c" "$app"/Src/{har_ign,har_ign_data,asc,asc_data}.c)
        libs+=("$st/lib/NetworkRuntime410_CM4_GCC.a" "$pack/Drivers/CMSIS/Lib/GCC/libarm_cortexM4lf_math.a")
        if [[ $engine == st-gate ]]; then
            [[ $os == meldrt ]]
            flags+=(-DF4_SCHED_TRIAL -DF4_REPORT_TRIAL -DF4_CONFIDENCE_GATE)
            sources+=("$here/layer_hooks.c")
            for op in forward_conv2d_nl_pool forward_dense forward_sm forward_conv2d_nl_pool_integer forward_dense_integer node_convert; do
                link_flags+=("-Wl,--wrap=$op")
            done
        fi
        ;;
    tflm|tflm-layers)
        tflm="$base/build/f4-cross-v1/tflm-runtime"
        sources+=("$tflm/model_blobs.S")
        if [[ $engine = tflm-layers ]]; then
            flags+=(-DF4_LAYER_TRACE)
            objects+=("$tflm/model_tflm_layers.o")
        else
            objects+=("$tflm/model_tflm.o")
        fi
        libs+=("$tflm/tflm.a" -lstdc++)
        script="$here/ram_tflm.ld"
        ;;
    *) exit 2 ;;
esac
for s in "${sources[@]}"; do
    obj="$out/obj/$(basename "${s%.*}").o"
    compile_flags=()
    if [[ $os = rtthread* && ( "$s" = "$rt/src/"* || "$s" = "$rust_scheduler_src/"* ) ]]; then
        compile_flags+=(-flto)
    fi
    arm-none-eabi-gcc "${flags[@]}" "${compile_flags[@]}" -c "$s" -o "$obj"
    objects+=("$obj")
done
arm-none-eabi-gcc "${arch[@]}" "${link_flags[@]}" -nostartfiles --specs=nano.specs --specs=nosys.specs \
    -Wl,--gc-sections,-Map="$out/workload.map" -T "$script" "${objects[@]}" "${libs[@]}" -lm -o "$out/workload.elf"
arm-none-eabi-objcopy -j .vectors -j .text -O binary "$out/workload.elf" "$out/workload.bin"
arm-none-eabi-objcopy -j .rodata -j .ARM.exidx -j .data -O binary "$out/workload.elf" "$out/ccm-init.bin"
arm-none-eabi-nm -S -n "$out/workload.elf" > "$out/symbols.txt"
arm-none-eabi-objdump -h "$out/workload.elf" > "$out/sections.txt"
sha256sum "$here"/{cross_build.sh,window_kernel.h,model_replay.h,trace.h} "$script" "${sources[@]}" > "$out/source-sha256.txt"
if [[ $os = threadx ]]; then sha256sum "$tx"/common/src/*.c "$port"/src/*.S "$port"/inc/tx_port.h >> "$out/source-sha256.txt"; fi
if [[ $os = rtthread* ]]; then
    sha256sum "$rt/REVISION" "$config/rtconfig.h" "$out/rtconfig.h" "$port/context_gcc.S" "$rt"/include/*.h >> "$out/source-sha256.txt"
fi
if [[ $os = rtthread-rust ]]; then
    for symbol in init enqueue clear pick remaining; do
        grep -Eq "[[:space:]]rt_meldrt_sched_$symbol$" "$out/symbols.txt"
    done
    sha256sum "$rust_scheduler_src"/scheduler_rust.{h,rs} "$out"/rtthread-rustc.txt \
        "$out"/obj/meldrt_rtthread_scheduler.a >> "$out/source-sha256.txt"
fi
if [[ $engine = st || $engine = st-gate ]]; then
    sha256sum "$st/lib/NetworkRuntime410_CM4_GCC.a" >> "$out/source-sha256.txt"
fi
if [[ $engine = st-gate ]]; then
    sha256sum "$here"/{confidence_report.inc,window_trial.inc,window_policy.h} >> "$out/source-sha256.txt"
fi
if [[ $os = meldrt ]]; then
    sha256sum "$rust_library" "$meldrt"/Cargo.{toml,lock} "$meldrt"/src/* >> "$out/source-sha256.txt"
fi
if [[ $engine = tflm* ]]; then sha256sum "$tflm"/{tflm.a,har.tflite,asc.tflite} "${objects[0]}" >> "$out/source-sha256.txt"; fi
if [[ $engine = vision ]]; then
    sha256sum "$generated"/*.h "$vision"/{model.h,frame.h,prepare_nnom.py} >> "$out/source-sha256.txt"
    (cd "$out"; sha256sum workload.bin ccm-init.bin workload.elf > SHA256SUMS)
else
    (cd "$out"; sha256sum workload.bin ccm-init.bin workload.elf recorded-inputs.bin recorded-inputs.json window_inputs.h > SHA256SUMS)
fi
arm-none-eabi-size "$out/workload.elf"
