#!/usr/bin/env bash
set -euo pipefail
test "$(hostname -s)" = leon
base=$(realpath "$1")
out=$(realpath "$2")
here=$(cd "$(dirname "$0")" && pwd)
vision="$here/../../../tools/stm32_iot_workloads/vision"
pilot=/home/leon/esp32-pilot
baseline="$base/build/tinyml-platform-expansion-v1"
nnom="$base/vendor/nnom-v0.4.1"
tmp=$(cat "$out/toolchain/temp-path.txt")
test -f "$out/toolchain/ready"
build="$out/build"
generated="$build/generated"
xtensa="$pilot/idf-tools/tools/xtensa-esp-elf/esp-13.2.0_20230928/xtensa-esp-elf/bin"
gcc="$xtensa/xtensa-esp32-elf-gcc"
mkdir -p "$generated" "$build/images" "$tmp/vision"

python3 "$vision/prepare_nnom.py" "$nnom" "$generated"
for input in mnist_images.h mnist_weights.h; do
    cmp "$generated/$input" "$baseline/vision-gen/$input"
done
python3 - "$generated/nnom_port.h" <<'PY'
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
for macro, replacement in (
    ("nnom_malloc", "(n) meldrt_model_alloc(n)"),
    ("nnom_free", "(p) meldrt_model_free(p)"),
):
    text, count = re.subn(r"(?m)^#define " + macro + r"\([^\n]+", "#define " + macro + replacement, text)
    if count != 1:
        raise ValueError("The pinned NNoM port header changed")
text = text.replace("// memory interfaces", "void *meldrt_model_alloc(size_t amount);\n"
                    "void meldrt_model_free(void *pointer);\n\n// memory interfaces")
path.write_text(text)
PY

set -x
objects=()
for c in "$here/model_heap.c" "$vision/esp_app.c" "$vision/model.c" "$nnom"/src/*/*.c; do
    name=$(basename "$c" .c)
    case "$name" in nnom_rnn|nnom_gru_cell|nnom_lstm_cell|nnom_simple_cell) continue ;; esac
    object="$tmp/vision/$name.o"
    # Match the archived FreeRTOS NNoM optimization and calling convention.
    "$gcc" -std=gnu17 -Og -mlongcalls -ffunction-sections -fdata-sections -fstrict-volatile-bitfields \
        -fno-shrink-wrap -fno-jump-tables -fno-tree-switch-conversion \
        -fno-builtin-memcpy -fno-builtin-memset -fno-builtin-bzero -fno-builtin-stpcpy -fno-builtin-strncpy \
        -DMELDRT_ESP32 \
        -I"$here" -I"$vision" -I"$generated" -I"$nnom/inc" -c "$c" -o "$object"
    objects+=("$object")
done
"$xtensa/xtensa-esp32-elf-ar" rcs "$tmp/vision/libvision.a" "${objects[@]}"
cp "$tmp/vision/libvision.a" "$build/"
export PATH="$tmp/bin:$xtensa:$PATH"
export CARGO_HOME="$tmp/cargo" CARGO_TARGET_DIR="$tmp/target" RUSTC="$tmp/bin/rustc"
export CARGO_RESOLVER_INCOMPATIBLE_RUST_VERSIONS=fallback CARGO_HTTP_TIMEOUT=75 CARGO_NET_RETRY=3
export CARGO_TARGET_XTENSA_ESP32_NONE_ELF_LINKER="$gcc"
export RUSTC_BOOTSTRAP=1 MELDRT_VISION_DIR="$build"
cd "$here"
lock=()
if [[ -f Cargo.lock ]]; then lock=(--locked); fi
cargo build -Z build-std=core -Z build-std-features=compiler-builtins-mem \
    "${lock[@]}" --release --target xtensa-esp32-none-elf
cp "$tmp/target/xtensa-esp32-none-elf/release/meldrt-esp32" "$build/meldrt.elf"
elf="$build/meldrt.elf"
"$xtensa/xtensa-esp32-elf-nm" -a "$elf" > "$build/symbols.txt"
"$xtensa/xtensa-esp32-elf-size" -Ax "$elf" > "$build/sections.txt"
for symbol in Software0 Timer0 meldrt_esp_prepare_app; do
    grep -Eq "[[:space:]]$symbol\$" "$build/symbols.txt"
done
if grep -Eq '[[:space:]](vTaskStartScheduler|xTaskCreate|z_swap|z_setup_new_thread)$' "$build/symbols.txt"; then
    echo "Unexpected external scheduler in the firmware" >&2
    exit 1
fi
export PYTHONPATH="$pilot/esptool-4.8.1:$pilot/python-nuttx/lib/python3.8/site-packages"
python="$pilot/idf-python-env/bin/python"
"$python" -m esptool --chip esp32 elf2image --flash_mode dio --flash_freq 40m --flash_size 4MB \
    --output "$build/images/application.bin" "$elf"
cp "$baseline/esp32-vision-freertos/bootloader/bootloader.bin" "$build/images/bootloader.bin"
cp "$baseline/esp32-vision-freertos/partition_table/partition-table.bin" "$build/images/partitions.bin"
"$python" -m esptool --chip esp32 image_info "$build/images/application.bin" > "$build/image-info.txt"
cd "$out"
sha256sum build/meldrt.elf build/libvision.a build/images/*.bin \
    build/generated/{mnist_images.h,mnist_weights.h,nnom_port.h} > build/SHA256SUMS
