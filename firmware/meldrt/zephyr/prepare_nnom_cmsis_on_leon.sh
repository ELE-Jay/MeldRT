#!/usr/bin/env bash
# Build the CMSIS 5.9 Q7 backend also used by the native comparison arms.
set -euo pipefail
test "$(hostname -s)" = leon
base=$(realpath "$1")
root=$(realpath "$2")
[[ $base == /home/leon/esp32-pilot/* && $root == /home/leon/esp32-pilot/* ]]
out="$root/build/nnom-cmsis-nn"
archive="$base/vendor/cmsis-5.9.0-rtos2.tar.gz"
toolchain="$base/vendor/gcc-arm-none-eabi-7-2018-q2-update/bin"
scratch=$(mktemp -d /dev/shm/meldrt-nnom-cmsis.XXXXXX)
trap 'rm -rf -- "$scratch"' EXIT
mkdir "$out" "$scratch/objects"
prefix=CMSIS_5-5.9.0/CMSIS
tar -xzf "$archive" -C "$scratch" "$prefix/NN" "$prefix/Core/Include" "$prefix/DSP/Include"
src="$scratch/$prefix"
mkdir "$out/include"
for headers in NN Core DSP; do
    cp -a "$src/$headers/Include/." "$out/include/"
done
# Match NNOM_TRUNCATE in the frozen model port.
flags=(-mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard -DARM_MATH_DSP -DARM_NN_TRUNCATE
       -O3 -ffunction-sections -fdata-sections -I"$out/include")
case "${3:-}" in
    '') ;;
    flash-line) flags+=(-falign-functions=16 -falign-loops=16) ;;
    *) exit 2 ;;
esac
printf '%s\n' "${flags[@]}" > "$out/compiler-options.txt"
find "$src/NN/Source" -type f -name 'arm_*.c' -print0 |
    xargs -0 -P4 -I {} bash -c '
        compiler=$1 destination=$2 source=$3
        shift 3
        "$compiler" "$@" -c "$source" -o "$destination/$(basename "${source%.c}").o"
    ' _ "$toolchain/arm-none-eabi-gcc" "$scratch/objects" {} "${flags[@]}"
"$toolchain/arm-none-eabi-ar" rcsD "$out/libcmsis-nn.a" "$scratch/objects/"*.o
"$toolchain/arm-none-eabi-nm" --defined-only "$out/libcmsis-nn.a" > "$out/symbols.txt"
grep -q ' T arm_convolve_HWC_q7_fast$' "$out/symbols.txt"
sha256sum "$archive" "$toolchain/arm-none-eabi-gcc" "$out/libcmsis-nn.a" > "$out/SHA256SUMS"
