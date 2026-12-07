# Record-wire experiment

The December 7, 2026 experiment exercises NNoM 0.4.1 on STM32F407ZG and ESP32-WROOM-32. Each board runs two fixed burst workloads with hardware UART transmission. The STM32 result uses 230400 bit/s and the ESP32 result uses 115200 bit/s. The new build sets `MELDRT_RECORD_WIRE=1` and keeps the preceding CPU schedule and per-result wire protocol. [Frozen protocol](protocol.md) · [Measured results](../../results/README.md)

## Firmware

Use the `v3.7.0` Zephyr source in a dedicated checkout. Apply the patches in this order from [the Zephyr integration directory](../../firmware/meldrt/zephyr).

1. `v3.7.0-native-scheduler.patch`
2. `v3.7.0-runtime-stage.patch`
3. `v3.7.0-protected-handoff.patch`
4. `v3.7.0-joint-sched.patch`

Copy `joint_sched.rs` and `meldrt_joint.inc` into the Zephyr `kernel/` directory and `meldrt_joint.h` into `include/zephyr/`. The existing `stage_joint_on_leon.sh` performs step 4 and installs those three files into a fresh tree. The record-wire builds use the STM32 DMA-completion patch or the ESP32 TX-done patch, respectively. The STM32 board and DMA overlays are included.

The lab builds use GNU Arm Embedded 7-2018-q2-update and Rust 1.85.1 for STM32, and Espressif's Xtensa 13.2.0 toolchain with Xtensa Rust for ESP32. The ESP32 Zephyr script expects a working compiler wrapper at `xtensa-rustc` inside the experiment root that resolves the Xtensa `core` and `compiler_builtins` artifacts. The earlier standalone ESP32 crate pins `esp-hal` 0.23.1 and targets the original ESP32.

The lab's `build_mixed_on_leon.sh` entry takes the base fixture directory, experiment root, board, policy, generated input directory, output directory and build preset. The v21 policies are `joint-f4-dma` and `joint-esp-noidle`, with the `speed-live` preset. The NNoM source, generated model weights, frozen inputs, prediction oracle, and board-specific library dependencies are required by this build. The TFLM sources use the archived CMSIS-NN or ESP-NN objects, as selected by the build scripts.

The historical RT-Thread migration in [ports/rt-thread](../../ports/rt-thread) uses upstream commit `dc3da6d87fa980b5e4fe2f73a828708e69182b90`. For the host equivalence check, place that checkout at `third_party/os/rt-thread`, apply `scheduler.patch`, and copy `scheduler_rust.rs` and `scheduler_rust.h` into its `src/` directory. [RT-Thread host equivalence test](../../tools/test_rtthread_rust_scheduler.py)

## Acquisition and replay on leon

The recorded campaign is `meldrt-record-wire-20261207-v21` in the lab reports directory. It uses the fixed input headers and original native records in `meldrt-joint-wire-20261207-v20/record-bursts`. The previous MeldRT arm is `meldrt-joint-wire-20261207-v20/prefix-gap`.

The campaign directory contains the frozen matrix, linked source and kernel trees, compiler inputs, and board-specific scratch locations expected by [run.sh](run.sh). Use this script from a prepared campaign directory. The separate [MPU entry](mpu/run.sh) has its own image and verifies the original STM32 Flash after the probe. Use a new capture tag in a fresh prepared campaign for each repeat.

From the archived v21 campaign on leon, run `python3 -B replay.py` to check the original Flash receipts, firmware and input identity, native reference binding, and the four workload summaries. [Replay source](replay.py)
