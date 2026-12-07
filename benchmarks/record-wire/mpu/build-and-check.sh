set -euo pipefail
out="$root/build/stm32-mpu-joint"
mods="$base/vendor/zephyr-arm-modules"
overlay="$template/source/tools/stm32_iot_workloads/f4_swd/zephyr/black_f407zg_pro.overlay"
{
  cmake -GNinja -S "$src/mpu_test" -B "$out" -DBOARD=black_f407zg_pro \
      -DZEPHYR_BASE="$ZEPHYR_BASE" -DZEPHYR_MODULES="$mods/cmsis;$mods/hal_stm32" \
      -DGPERF="$gp" -DCMAKE_MAKE_PROGRAM="$z/pyenv/bin/ninja" -DPython3_EXECUTABLE="$z/pyenv/bin/python" \
      -DDTC_OVERLAY_FILE="$overlay" -DCONFIG_MELDRT_JOINT_SCHED=y -DMELDRT_RUSTC="$rustc" \
      -DMELDRT_PROTECTED_MODEL=y -DMPU_INPUTS="$prior/build/mixed/mpu-model-inputs" \
      -DNNOM="$base/vendor/nnom-v0.4.1" -DVISION_SOURCE="$root/source/tools/stm32_iot_workloads/vision"
  cmake --build "$out" -j3
} >"$root/build/mpu-build.log" 2>&1
"$GNUARMEMB_TOOLCHAIN_PATH/bin/arm-none-eabi-nm" -S -n "$out/zephyr/zephyr.elf" >"$out/symbols.txt"
tar -C "$scratch" -czf "$root/build/stm32-mpu-images.tar.gz" stm32-mpu-joint/zephyr/zephyr.{bin,elf,map} \
    stm32-mpu-joint/zephyr/.config stm32-mpu-joint/symbols.txt

"$z/pyenv/bin/python" -B - "$out/symbols.txt" <<'CHECK'
import pathlib,sys
fields={p[-1]:[int(x,16) for x in p[:-2]] for p in
        (line.split() for line in pathlib.Path(sys.argv[1]).read_text().splitlines()) if len(p) in (3,4)}
addr,size=fields["context"]
lo,=fields["z_data_smem_vision_partition_part_start"]
hi,=fields["z_data_smem_vision_partition_part_end"]
if not lo <= addr < addr + size <= hi:
    raise ValueError("Model context falls outside the writable inference partition")
print("Model context storage verified in the inference memory domain")
CHECK
