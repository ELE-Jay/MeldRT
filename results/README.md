# Board results

December 7, 2026. MeldRT record-wire v21, NNoM 0.4.1. A window passes when both foreground outputs meet their deadlines and all results and payloads pass verification. Each board and workload has three independent resets and four held evaluation inputs, for 12 windows per arm. The median measures elapsed time from the planned batch release to the last of the two UART completions.

| Board | UART bit/s | Workload | Best native policy measured | Native P50 (ms) | Previous MeldRT P50 (ms) | Record-wire P50 (ms) | Joint on time |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: |
| STM32F407ZG | 230,400 | Light | Zephyr, fixed alarm | 125.106 | 125.832 | 125.830 | 12/12 in all three arms |
| STM32F407ZG | 230,400 | Heavy | Zephyr, fixed report | 444.098 | 602.798 | 415.729 | 12/12 in all three arms |
| ESP32 | 115,200 | Light | Zephyr, fixed alarm | 284.195 | 285.267 | 285.416 | 12/12 in all three arms |
| ESP32 | 115,200 | Heavy | Zephyr, fixed alarm | 1,214.603 | 1,199.138 | 823.938 | 12/12 in all three arms |

- **STM32F407ZG heavy workload.** Completion P50 was 6.39% lower than the best measured native policy. Mean wait between report publication and first transmission fell from 409.536 ms to 35.824 ms.
- **ESP32 heavy workload.** Completion P50 was 32.16% lower than the best measured native policy. Mean wait between report publication and first transmission fell from 613.261 ms to 32.278 ms.

Native controls were reused from the matched run. The same-input comparison covers the measured native policies and the preceding MeldRT arm. Attribution to running the arbitration inside the kernel requires a placement control with the same rule and inputs in the native application.

The new scheduling entry passed three independent STM32F407 MPU probe resets. The probe checked rejection of an unauthorized user-mode call, isolation of model outputs, and communication after a controlled fault. Original Flash restoration was verified on both boards.

The source package passed seven standalone Rust tests, 30 Rust joint-scheduler tests, and the C kernel-interface checks. The Zephyr policy-equivalence harness ran in four configurations. The v21 source files checked against the board archive were byte-identical.

[Aggregate data in microseconds](record-wire-v21.json) · [Experiment protocol and replay entry](../benchmarks/record-wire/README.md)
