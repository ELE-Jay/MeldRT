#!/usr/bin/env bash
set -euo pipefail
test "$(hostname -s)" = leon
umask 027
root=$(cd "$(dirname "$0")" && pwd)
reports=$(dirname "$root")
old="$reports/meldrt-joint-wire-20261207-v20/record-bursts"
base="$reports/stm32-iot-workloads-20261202"
prior="$reports/meldrt-zephyr-20261204-v1"
tools=/home/leon/esp32-pilot/zephyr-v3.7.0-work
board=$1
action=$2
tag=${3:-v1}
case "$board" in stm32|esp32) ;; *) exit 2 ;; esac
[[ $tag =~ ^[a-zA-Z0-9]+$ ]]
scratch="$(cat "$root/scratch-path")/$board"
export TMPDIR="$scratch/tmp"
d="$root/timed-nnom-$board"
src="$root/source/firmware/meldrt/zephyr"
leaf="$board-joint"
out="$d/build/$leaf"
opts=(--workload-matrix --incremental-only --prefix-gap --record-wire --uart-bursts
      --uart-first-ready --uart-observed-ready --phase-admission --matrix-reference "$old/timed-nnom-$board")
if [[ $board == stm32 ]]; then
    transport=f4-dma
    export MELDRT_NNOM_CMSIS_NN="$d/build/nnom-cmsis-nn" MELDRT_NNOM_ALIGNED_WEIGHTS=1
    export PATH="$root:$PATH"
    opts+=(--stm32-dma --threadx --stm32-freertos)
else
    transport=esp-noidle
    export MELDRT_NNOM_PAIRED_Q7=1
    opts+=(--paired-q7 --matrix-reference-tag v2)
fi
if [[ $action == build ]]; then
    MELDRT_UART_RESERVE=1 MELDRT_UART_FIRST_READY=1 MELDRT_UART_OBSERVED_READY=1 \
    MELDRT_PHASE_ADMISSION=1 MELDRT_PEER_PREFIX_GAP=1 MELDRT_INCREMENTAL_ONLY=1 \
    MELDRT_UART_BURSTS=1 MELDRT_RELEASE_PREEMPT=1 MELDRT_RECORD_WIRE=1 \
      bash "$src/build_mixed_on_leon.sh" "$base" "$d" "$board" "joint-$transport" \
         "$d/build/matrix/$board" "$out" speed-live > "$d/build/$board-build.log" 2>&1
    sha256sum --status -c "$out/SHA256SUMS"
    items=("$leaf"/zephyr/zephyr.{elf,bin,map,dts} "$leaf/zephyr/.config" "$leaf"/{SHA256SUMS,symbols.txt})
    if [[ -f $out/wire-rate.overlay ]]; then items+=("$leaf/wire-rate.overlay"); fi
    images="$scratch/$board-images.tar.xz"
    tar -C "$d/build" -h -I "xz -3" -cf "$images" "${items[@]}"
    xz -dc "$images" | tar -C "$d/build" -df -
    cp "$images" "$d/build/$board-images.tar.xz"
    cmp "$images" "$d/build/$board-images.tar.xz"
    date -Is > "$d/build/$board-compiled"
    echo "$board candidate cross-built and hash-checked"
    exit
fi
[[ $action == run && -s "$d/build/$board-compiled" && ! -e "$d/runs/$board-$tag" ]]
opts+=(--tag "$tag")
rc=0
"$tools/pyenv/bin/python" -B "$src/run_joint_on_leon.py" "$base" "$prior" "$d" "$board" run "${opts[@]}" \
    >"$d/build/$board-$tag-acquisition.log" 2>&1 || rc=$?
if [[ $rc == 0 ]]; then
    "$tools/pyenv/bin/python" -B "$src/run_joint_on_leon.py" "$base" "$prior" "$d" "$board" replay "${opts[@]}" \
        >"$d/build/$board-$tag-replay.log" 2>&1 || rc=$?
fi
if [[ -d "$scratch/runs/$board-$tag" ]]; then
    history="$board-$tag-runs.tar.gz"
    tar -C "$scratch" -czf "$scratch/$history" "runs/$board-$tag"
    gzip -dc "$scratch/$history" | tar -C "$scratch" -df -
    cp "$scratch/$history" "$d/build/$history"
    cmp "$scratch/$history" "$d/build/$history"
fi
if [[ $rc == 0 ]]; then
    date -Is > "$d/build/$board-$tag-verified"
    echo "$board candidate replayed and archived"
fi
exit "$rc"
