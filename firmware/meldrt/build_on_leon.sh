#!/usr/bin/env bash
set -euo pipefail
test "$(hostname -s)" = leon
base=$(cd "$1" && pwd)
out=$(cd "$2" && pwd)
shift 2
if [[ $# -eq 0 ]]; then set -- vision st tflm; fi

here=$(cd "$(dirname "$0")" && pwd)
sources="$here/../../tools/stm32_iot_workloads/f4_swd"
toolchain=/home/leon/esp32-pilot/toolchains/meldrt-rust-1.85.1
export RUSTUP_HOME="$toolchain/rustup" CARGO_HOME="$toolchain/cargo"
export PATH="$CARGO_HOME/bin:$PATH"
export CARGO_TARGET_DIR="$out/rust-target"
export MELDRT_SOURCE="$here"
target=thumbv7em-none-eabihf
features=cortex-m4
if [[ ${F407_UART_TX_IRQ:-0} == 1 || " $* " == *" st-gate "* ]]; then
    features+=,task-notify
fi
export MELDRT_STATICLIB="$CARGO_TARGET_DIR/$target/release/libmeldrt.a"

rustc +1.85.1 --version --verbose > "$out/rustc.txt"
cargo +1.85.1 test --offline --locked --features "$features" --manifest-path "$here/Cargo.toml"
cargo +1.85.1 rustc --offline --locked --release --lib --crate-type staticlib \
    --target "$target" --features "$features" --manifest-path "$here/Cargo.toml"
test -s "$MELDRT_STATICLIB"
for engine in "$@"; do
    bash "$sources/cross_build.sh" "$base" meldrt "$engine" "$out/$engine"
    symbols="$out/$engine/symbols.txt"
    for symbol in meldrt_service meldrt_switch SysTick_Handler PendSV_Handler SVC_Handler; do
        grep -Eq "[[:space:]]$symbol$" "$symbols"
    done
    if grep -Eq '[[:space:]](rt_schedule|vTaskStartScheduler|osKernelStart|_tx_thread_schedule)$' "$symbols"; then
        echo "A C scheduler was linked into $engine" >&2
        exit 1
    fi
done
