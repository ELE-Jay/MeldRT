# MeldRT

MeldRT coordinates TinyML inference and deadline-bound communication on embedded RTOSes. The current STM32F407 and ESP32 implementation extends Zephyr 3.7.0 with Rust scheduling decisions. The runtime submits model progress and result publication events. The kernel combines these with thread readiness, deadlines and UART progress to select CPU and transmission order.

The Rust policy receives value-only snapshots. Zephyr owns thread objects, locks, context switching, drivers and hardware protection. The current joint scheduler runs on one active core per board. The STM32F407 MPU test verifies isolation and access to the new scheduling entry points using a dedicated image.

| Directory | Contents |
| --- | --- |
| [firmware/meldrt/zephyr](firmware/meldrt/zephyr) | Scheduling policy, kernel integration, Zephyr patches, board build and acquisition scripts, and MPU and handoff tests |
| [firmware/meldrt/src](firmware/meldrt/src) and [firmware/meldrt/esp32](firmware/meldrt/esp32) | Earlier standalone Rust kernel and hardware ports |
| [tools/stm32_iot_workloads](tools/stm32_iot_workloads) | Workload adapters for NNoM and TFLM, native RTOS controls, board capture, and trace analysis |
| [ports/rt-thread](ports/rt-thread) | Earlier RT-Thread scheduler migration patch and Rust backend |
| [benchmarks/record-wire](benchmarks/record-wire) | The measured record-wire experiment and MPU validation entry points |

## Build and test

Run the Rust policy and kernel boundary tests with Rust 1.85.1, Python 3 and a C compiler.

```sh
python3 firmware/meldrt/zephyr/check_joint.py --rustc rustc
cargo test --locked --manifest-path firmware/meldrt/Cargo.toml
```

See the [board build and experiment notes](benchmarks/record-wire/README.md) for upstream revisions, Zephyr patch order, and the archived benchmark referenced by the replay. The original traces and device backups are retained on leon. The repository includes the [aggregate results](results/README.md).

## Third-party material

Zephyr and RT-Thread material retains its upstream notices and [Apache 2.0 license](third_party/Apache-2.0.txt). External runtimes, SDKs and toolchains are resolved from their own distributions. The original MeldRT implementation is maintained in this private research repository.
