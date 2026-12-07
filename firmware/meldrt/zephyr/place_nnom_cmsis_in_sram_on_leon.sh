#!/usr/bin/env bash
# Keep the compiled Q7 implementation and move only its hot functions to SRAM.
set -euo pipefail
test "$(hostname -s)" = leon
base=$(realpath "$1")
reference=$(realpath "$2")
root=$(realpath "$3")
[[ $base == /home/leon/esp32-pilot/* && $reference == /home/leon/esp32-pilot/* &&
   $root == /home/leon/esp32-pilot/* ]]
tool="$base/vendor/gcc-arm-none-eabi-7-2018-q2-update/bin/arm-none-eabi"
out="$root/build/nnom-cmsis-nn"
scratch=$(mktemp -d /dev/shm/meldrt-cmsis-sram.XXXXXX)
trap 'rm -rf -- "$scratch"' EXIT
mkdir "$out"
cp -al "$reference/include" "$out/include"
(cd "$scratch" && "$tool-ar" x "$reference/libcmsis-nn.a")
check="$scratch/check"
mkdir "$check"
for object in "$scratch"/{arm_convolve_HWC_q7_*,arm_nn_mat_mult_kernel_q7_*,arm_q7_to_q15_*}.o; do
    sections=()
    while read -r section; do
        sections+=("$section")
    done < <("$tool-objdump" -h "$object" | awk '$2 ~ /^\.text\./ && $3 != "00000000" {print $2}')
    test "${#sections[@]}" = 1
    # Omitting replacement flags preserves the compiled instructions and relocations.
    section=${sections[0]}
    "$tool-objcopy" --dump-section "$section=$check/flash.text" "$object" "$check/original.o"
    "$tool-objcopy" --rename-section "$section=.ramfunc" "$object" "$check/relocated.o"
    "$tool-objcopy" --dump-section ".ramfunc=$check/sram.text" "$check/relocated.o" "$check/readback.o"
    test -s "$check/sram.text"
    cmp "$check/flash.text" "$check/sram.text"
    "$tool-objdump" -r "$object" | awk '$2 ~ /^R_ARM_/ {print $1, $2, $3}' > "$check/flash.relocations"
    "$tool-objdump" -r "$check/relocated.o" | awk '$2 ~ /^R_ARM_/ {print $1, $2, $3}' > "$check/sram.relocations"
    cmp "$check/flash.relocations" "$check/sram.relocations"
    mv "$check/relocated.o" "$object"
done
"$tool-ar" rcsD "$out/libcmsis-nn.a" "$scratch/"*.o
sha256sum "$reference/libcmsis-nn.a" "$out/libcmsis-nn.a" > "$out/SHA256SUMS"
