#!/usr/bin/env bash
set -euo pipefail
test "$(hostname -s)" = leon
base=$(realpath "$1")
root=$(realpath "$2")
board=$3
policy=$4
inputs=$(realpath "$5")
out=$6
case "$out" in "$root"/build/*) ;; *) exit 1 ;; esac
pilot=/home/leon/esp32-pilot
workspace=$pilot/zephyr-v3.7.0-work
generated=$base/build/tinyml-platform-expansion-v1/vision-gen
nnom=$base/vendor/nnom-v0.4.1
arm=$base/vendor/gcc-arm-none-eabi-7-2018-q2-update
xtensa=$pilot/idf-tools/tools/xtensa-esp-elf/esp-13.2.0_20230928/xtensa-esp-elf
sources=$root/source/tools/stm32_iot_workloads
export PATH="$pilot/idf-tools/tools/cmake/3.30.2/bin:$workspace/pyenv/bin:$PATH"
export ZEPHYR_BASE="$workspace/zephyr"
if [[ ${MELDRT_NNOM_CCM_DATA:-0} == 1 ]]; then
    test "$board" = stm32
    test -n "${MELDRT_NNOM_CMSIS_NN:-}"
    nnom="$root/build/nnom-ccm"
    sha256sum --status -c "$nnom/SHA256SUMS"
fi
if [[ ${MELDRT_NNOM_ALIGNED_WEIGHTS:-0} == 1 ]]; then
    [[ $board == stm32 && -n ${MELDRT_NNOM_CMSIS_NN:-} ]]
    generated="$root/build/vision-gen"
fi
common=(-DMELDRT_MIXED=ON -DNNOM="$nnom" -DGENERATED="$generated"
        -DMIXED_CONFIG_DIR="$inputs" -DCONFIG_SIZE_OPTIMIZATIONS=y
        -DMELDRT_NNOM_CCM_DATA="${MELDRT_NNOM_CCM_DATA:-0}")
extra_overlays=()
if [[ -n ${MELDRT_NNOM_CMSIS_NN:-} ]]; then
    [[ $board == stm32 && -z ${MELDRT_TFLM_MATRIX_LINK:-} ]]
    test "$(realpath "$MELDRT_NNOM_CMSIS_NN")" = "$root/build/nnom-cmsis-nn"
    common+=(-DMELDRT_NNOM_CMSIS_NN="$MELDRT_NNOM_CMSIS_NN")
fi
if [[ -n ${MELDRT_TFLM_MATRIX_LINK:-} ]]; then
    test "$(realpath "$MELDRT_TFLM_MATRIX_LINK")" = "$root/build/acoustic-runtime"
    common+=(-DMELDRT_TFLM_MATRIX_LINK="$MELDRT_TFLM_MATRIX_LINK" -DCONFIG_STATIC_INIT_GNU=y
            -DCONFIG_COMMON_LIBC_MALLOC_ARENA_SIZE=4096)
    if [[ $board == esp32 ]]; then
        common+=(-DCONFIG_MINIMAL_LIBC=y -DCONFIG_NEWLIB_LIBC=n -DCONFIG_NEWLIB_LIBC_NANO=n)
    fi
fi
case "${7:-}" in
    '') ;;
    speed|speed-live) common+=(-DMELDRT_NNOM_OPTIMIZE_SPEED=ON) ;;
    *) exit 1 ;;
esac
if [[ ${MELDRT_NNOM_PAIRED_Q7:-0} == 1 ]]; then
    [[ $board == esp32 && -z ${MELDRT_TFLM_MATRIX_LINK:-} && ${7:-} == speed-live ]]
    common+=(-DMELDRT_NNOM_PAIRED_Q7=ON)
fi
if [[ ${7:-} == speed-live ]]; then
    common+=(-DMELDRT_JOINT_LIVE_COST=ON)
fi
if [[ -n ${8:-} ]]; then
    [[ ${7:-} == speed-live && ${8:-} =~ ^[1-9][0-9]{2,5}$ && $policy == joint* ]]
    common+=(-DMELDRT_UART_PREFIX_US="$8")
fi
if [[ -n ${9:-} ]]; then
    [[ ${9:-} == fit-background && -n ${8:-} ]]
    common+=(-DMELDRT_UART_FIT_FRAMES=ON)
fi
if [[ ${MELDRT_UART_RESERVE:-0} == 1 ]]; then
    [[ ${7:-} == speed-live && -z ${8:-} && ( $policy == joint-f4-dma || $policy == joint-esp-noidle ) ]]
    common+=(-DMELDRT_UART_RESERVE=ON)
fi
if [[ ${MELDRT_UART_LATENCY_GUARD:-0} == 1 ]]; then
    [[ ${MELDRT_UART_RESERVE:-0} == 1 ]]
    common+=(-DMELDRT_UART_LATENCY_GUARD=ON)
fi
if [[ ${MELDRT_RELEASE_PREEMPT:-0} == 1 ]]; then
    grep -Fxq '#define MELDRT_RUNTIME_PROGRESS 1' "$inputs/mixed_inputs.h"
    [[ ${MELDRT_UART_RESERVE:-0} == 1 ]]
    common+=(-DMELDRT_RELEASE_PREEMPT=ON)
fi
if [[ ${MELDRT_UART_BURSTS:-0} == 1 ]]; then
    grep -Fxq '#define MELDRT_INCREMENTAL_RESULTS 1' "$inputs/mixed_inputs.h"
    [[ ${MELDRT_UART_RESERVE:-0} == 1 ]]
    common+=(-DMELDRT_UART_BURSTS=ON)
fi
if [[ ${MELDRT_RECORD_WIRE:-0} == 1 ]]; then
    [[ ${MELDRT_UART_BURSTS:-0} == 1 && ${MELDRT_INCREMENTAL_ONLY:-0} == 1 && $policy != joint-stock* ]]
    grep -Fxq '#define MELDRT_FEASIBLE_WIRE 1' "$inputs/mixed_inputs.h"
    common+=(-DMELDRT_RECORD_WIRE=ON)
fi
if [[ ${MELDRT_UART_START_GUARD:-0} == 1 ]]; then
    grep -Fxq '#define MELDRT_PHASE_SWEEP 1' "$inputs/mixed_inputs.h"
    [[ ${MELDRT_UART_BURSTS:-0} == 1 ]]
    common+=(-DMELDRT_UART_START_GUARD=ON)
fi
if [[ ${MELDRT_UART_FIRST_READY:-0} == 1 ]]; then
    grep -Fxq '#define MELDRT_PHASE_SWEEP 1' "$inputs/mixed_inputs.h"
    [[ ${MELDRT_UART_BURSTS:-0} == 1 && ${MELDRT_UART_START_GUARD:-0} == 0 ]]
    common+=(-DMELDRT_UART_FIRST_READY=ON)
fi
if [[ ${MELDRT_UART_OBSERVED_READY:-0} == 1 ]]; then
    [[ ${MELDRT_UART_FIRST_READY:-0} == 1 ]]
    common+=(-DMELDRT_UART_OBSERVED_READY=ON)
fi
if [[ ${MELDRT_PHASE_ADMISSION:-0} == 1 ]]; then
    grep -Fxq '#define MELDRT_PHASE_SWEEP 1' "$inputs/mixed_inputs.h"
    [[ ${MELDRT_UART_RESERVE:-0} == 1 ]]
    common+=(-DMELDRT_PHASE_ADMISSION=ON)
fi
if [[ ${MELDRT_PEER_PREFIX_GAP:-0} == 1 ]]; then
    [[ ${MELDRT_PHASE_ADMISSION:-0} == 1 && ${MELDRT_UART_RESERVE:-0} == 1 ]]
    common+=(-DMELDRT_PEER_PREFIX_GAP=ON)
fi
if [[ ${MELDRT_FIT_ONLY:-0} == 1 ]]; then
    [[ ${MELDRT_UART_RESERVE:-0} == 1 ]]
    common+=(-DMELDRT_FIT_ONLY=ON)
fi
if [[ ${MELDRT_INCREMENTAL_ONLY:-0} == 1 ]]; then
    grep -Fxq '#define MELDRT_INCREMENTAL_RESULTS 1' "$inputs/mixed_inputs.h"
    common+=(-DMELDRT_INCREMENTAL_ONLY=ON)
fi
case "$board" in
    stm32)
        export ZEPHYR_TOOLCHAIN_VARIANT=gnuarmemb GNUARMEMB_TOOLCHAIN_PATH="$arm"
        mods=$base/vendor/zephyr-arm-modules
        board_overlay=$pilot/audit-workspace/firmware/bsp/stm32f407zg/zephyr/boards/black_f407zg_pro.overlay
        rustc=$pilot/toolchains/meldrt-rust-1.85.1/rustup/toolchains/1.85.1-x86_64-unknown-linux-gnu/bin/rustc
        nm=$arm/bin/arm-none-eabi-nm
        flags=(-DBOARD=black_f407zg_pro -DZEPHYR_MODULES="$mods/cmsis;$mods/hal_stm32"
               -DDTC_OVERLAY_FILE="$board_overlay"
               -DCONFIG_XIP=y -DCONFIG_ARM_MPU=n -DCONFIG_HW_STACK_PROTECTION=n
               -DCONFIG_FPU=y -DCONFIG_FPU_SHARING=y -DCONFIG_CONSOLE=n
               -DCONFIG_UART_CONSOLE=n -DCONFIG_STDOUT_CONSOLE=n -DCONFIG_PRINTK=n
               -DCONFIG_TRACING=n -DCONFIG_TRACING_USER=n)
        ;;
    esp32)
        export ZEPHYR_TOOLCHAIN_VARIANT=espressif ESPRESSIF_TOOLCHAIN_PATH="$xtensa"
        export ESP_ROM_ELF_DIR="$pilot/idf-tools/tools/esp-rom-elfs/20230320/"
        export C_INCLUDE_PATH="$workspace/modules/hal/espressif/components/xtensa/esp32/include${C_INCLUDE_PATH:+:$C_INCLUDE_PATH}"
        rustc=$root/xtensa-rustc
        nm=$xtensa/bin/xtensa-esp32-elf-nm
        flags=(-DBOARD=esp32_devkitc_wroom/esp32/procpu -DZEPHYR_MODULES="$workspace/modules/hal/espressif"
               -DCONFIG_TRACING=n -DCONFIG_TRACING_USER=n)
        ;;
    *) exit 1 ;;
esac
case "$policy" in
    stage)
        export ZEPHYR_BASE="$root/zephyr-v3.7.0-stage"
        flags+=(-DMELDRT_RUSTC="$rustc" -DCONFIG_MELDRT_RUST_SCHEDULER=y -DCONFIG_MELDRT_RUNTIME_STAGE=y)
        ;;
    stock) ;;
    joint-stock|joint-stock-esp-noidle|joint-stock-f4-txe|joint-stock-f4-dma|joint|joint-esp-irq|joint-esp-noidle|joint-f4-txe|joint-f4-dma)
        common+=(-DMELDRT_JOINT=ON)
        if [[ $policy != joint-stock ]]; then
            export ZEPHYR_BASE="$root/zephyr-v3.7.0-joint"
        fi
        if [[ $policy != joint-stock* ]]; then
            flags+=(-DMELDRT_RUSTC="$rustc" -DCONFIG_MELDRT_RUST_SCHEDULER=y
                    -DCONFIG_MELDRT_RUNTIME_STAGE=y -DCONFIG_MELDRT_JOINT_SCHED=y)
        fi
        if [[ $policy == *-esp-* ]]; then
            test "$board" = esp32
            common+=(-DMELDRT_ESP32_TX_DONE=ON)
        fi
        if [[ $policy == *-esp-noidle ]]; then
            common+=(-DMELDRT_ESP32_TX_IDLE_CLEAR=ON)
        fi
        if [[ $policy == *-f4-txe ]]; then
            test "$board" = stm32
            common+=(-DMELDRT_STM32_TXE=ON)
        fi
        if [[ $policy == *-f4-dma ]]; then
            test "$board" = stm32
            common+=(-DMELDRT_STM32_DMA=ON -DCONFIG_UART_ASYNC_API=y)
            extra_overlays+=("$sources/vision/zephyr/stm32_uart_dma.overlay")
        fi
        wire_baud=$(sed -n 's/^#define MELDRT_WIRE_BAUD \([0-9][0-9]*\)$/\1/p' "$inputs/mixed_inputs.h")
        if [[ -n $wire_baud ]]; then
            [[ $wire_baud == 230400 ]]
            uart_node=uart0
            if [[ $board == stm32 ]]; then uart_node=usart2; fi
            mkdir -p "$out"
            printf '&%s { current-speed = <%s>; };\n' "$uart_node" "$wire_baud" > "$out/wire-rate.overlay"
            extra_overlays+=("$out/wire-rate.overlay")
        fi
        if (( ${#extra_overlays[@]} )); then
            common+=(-DEXTRA_DTC_OVERLAY_FILE="$(IFS=';'; printf '%s' "${extra_overlays[*]}")")
        fi
        ;;
    *) exit 1 ;;
esac
cmake -GNinja -S "$sources/vision/zephyr" -B "$out" -DZEPHYR_BASE="$ZEPHYR_BASE" \
    -DCMAKE_MAKE_PROGRAM="$workspace/pyenv/bin/ninja" -DPython3_EXECUTABLE="$workspace/pyenv/bin/python" \
    "${common[@]}" "${flags[@]}"
cmake --build "$out" -j3
"$nm" -S -n "$out/zephyr/zephyr.elf" > "$out/symbols.txt"
if [[ ${MELDRT_NNOM_PAIRED_Q7:-0} == 1 ]]; then
    grep -q ' T __wrap_local_convolve_HWC_q7_nonsquare$' "$out/symbols.txt"
fi
if [[ $policy == joint || $policy == joint-esp-* || $policy == joint-f4-* ]]; then
    frame_picker=meldrt_joint_pick_frame
    if grep -Fxq '#define MELDRT_STREAM_MATRIX 1' "$inputs/mixed_inputs.h"; then
        frame_picker=meldrt_joint_pick_stream_frame
    fi
    for name in meldrt_joint_choose meldrt_joint_transition meldrt_joint_admit "$frame_picker" \
                z_impl_k_meldrt_joint_stage; do
        grep -Eq " T $name$" "$out/symbols.txt"
    done
    if grep -Fxq '#define MELDRT_INCREMENTAL_RESULTS 1' "$inputs/mixed_inputs.h"; then
        for name in meldrt_joint_choose_incremental meldrt_joint_incremental_branch_lookahead meldrt_joint_enable_incremental; do
            grep -Eq " T $name$" "$out/symbols.txt"
        done
    fi
    if grep -Fxq '#define MELDRT_CHECKPOINT_MATRIX 1' "$inputs/mixed_inputs.h"; then
        for name in meldrt_joint_checkpoint_pair meldrt_joint_grant_successor meldrt_joint_commit_successor; do
            grep -Eq " T $name$" "$out/symbols.txt"
        done
    fi
    grep -Eq ' T meldrt_joint_serial_(update|queue)$' "$out/symbols.txt"
elif [[ $policy == stage ]]; then
    for name in meldrt_zephyr_prio_cmp meldrt_zephyr_should_preempt meldrt_zephyr_peer_first z_impl_k_meldrt_publish; do
        grep -Eq " T $name$" "$out/symbols.txt"
    done
elif grep -Eq ' T meldrt_zephyr_' "$out/symbols.txt"; then
    exit 1
fi
if [[ $policy == *-esp-* ]]; then
    grep -Eq ' T meldrt_uart_tx_wait_irq$' "$out/symbols.txt"
    grep -Eq ' T meldrt_uart_tx_pending$' "$out/symbols.txt"
fi
if [[ $policy == *-esp-noidle ]]; then
    grep -Eq ' T meldrt_uart_tx_clear_idle_padding$' "$out/symbols.txt"
fi
if [[ $policy == *-f4-txe ]]; then
    grep -Eq ' T meldrt_uart_stm32_tx_mode$' "$out/symbols.txt"
fi
if [[ $policy == *-f4-dma ]]; then
    grep -Eq ' T meldrt_uart_stm32_dma_completions$' "$out/symbols.txt"
fi
if [[ ${MELDRT_UART_RESERVE:-0} == 1 ]]; then
    if [[ ${MELDRT_UART_LATENCY_GUARD:-0} == 1 ]]; then
        grep -Eq ' T meldrt_joint_latency_frame_delay$' "$out/symbols.txt"
    else
        grep -Eq ' T meldrt_joint_frame_delay$' "$out/symbols.txt"
    fi
fi
if [[ ${MELDRT_RECORD_WIRE:-0} == 1 ]]; then
    grep -Eq ' T meldrt_joint_pick_record_stream_frame$' "$out/symbols.txt"
fi
sha256sum "$out/zephyr/zephyr.elf" "$out/zephyr/zephyr.bin" "$out/zephyr/.config" "$inputs/mixed_inputs.h" \
    "$generated/mnist_weights.h" "$generated/mnist_images.h" > "$out/SHA256SUMS"
if [[ ${MELDRT_NNOM_CCM_DATA:-0} == 1 ]]; then
    grep -Eq '^100[0-9a-f]{5} .* nnom_tensor_arena$' "$out/symbols.txt"
    sha256sum "$nnom/src/core/nnom.c" >> "$out/SHA256SUMS"
fi
if [[ $board == stm32 ]]; then
    sha256sum "$board_overlay" >> "$out/SHA256SUMS"
fi
if [[ -n ${MELDRT_NNOM_CMSIS_NN:-} ]]; then
    grep -Eq ' [Tt] arm_convolve_HWC_q7_[a-z_]+$' "$out/symbols.txt"
    sha256sum "$MELDRT_NNOM_CMSIS_NN/libcmsis-nn.a" >> "$out/SHA256SUMS"
fi
if [[ $policy == joint* ]]; then
    sha256sum "$sources/vision/zephyr/joint.c" >> "$out/SHA256SUMS"
    if [[ -n $wire_baud ]]; then
        sha256sum "$out/wire-rate.overlay" "$out/zephyr/zephyr.dts" >> "$out/SHA256SUMS"
    fi
    if [[ ${MELDRT_NNOM_PAIRED_Q7:-0} == 1 ]]; then
        sha256sum "$sources/vision/nnom_paired_q7.c" >> "$out/SHA256SUMS"
    fi
    if [[ -n ${MELDRT_TFLM_MATRIX_LINK:-} ]]; then
        sha256sum "$MELDRT_TFLM_MATRIX_LINK/"{acoustic.o,zephyr_errno.c,tflm.a,model_blobs.S,asc.tflite} \
                  "$sources/vision/tflm_matrix.cpp" "$inputs/acoustic_inputs.h" >> "$out/SHA256SUMS"
        if [[ $board == esp32 ]]; then
            sha256sum "$MELDRT_TFLM_MATRIX_LINK/esp_nn.a" \
                      "$sources/vision/zephyr/tflm_esp_platform.c" >> "$out/SHA256SUMS"
        fi
    else
        sha256sum "$sources/vision/model.c" >> "$out/SHA256SUMS"
    fi
    if [[ $policy != joint-stock* ]]; then
        sha256sum "$ZEPHYR_BASE/kernel/"{sched.c,joint_sched.rs,meldrt_joint.inc} \
                  "$ZEPHYR_BASE/include/zephyr/meldrt_joint.h" >> "$out/SHA256SUMS"
    fi
    if [[ $policy == *-esp-* ]]; then
        sha256sum "$ZEPHYR_BASE/drivers/serial/uart_esp32.c" >> "$out/SHA256SUMS"
    fi
    if [[ $policy == *-f4-txe ]]; then
        sha256sum "$ZEPHYR_BASE/drivers/serial/uart_stm32.c" >> "$out/SHA256SUMS"
    fi
    if [[ $policy == *-f4-dma ]]; then
        sha256sum "$ZEPHYR_BASE/drivers/serial/"uart_stm32.{c,h} \
                  "$sources/vision/zephyr/stm32_uart_dma.overlay" >> "$out/SHA256SUMS"
    fi
fi
