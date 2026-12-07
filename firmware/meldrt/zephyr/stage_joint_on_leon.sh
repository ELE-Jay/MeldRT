#!/usr/bin/env bash
# The source tree must already include the native, stage and protected-handoff patches.
set -euo pipefail
test "$(hostname -s)" = leon
here=$(cd "$(dirname "$0")" && pwd)
base=$(realpath "$1")
dest=$(realpath -m "$2")
case "$dest" in
    /home/leon/esp32-pilot/*/zephyr-v3.7.0-joint|/dev/shm/meldrt-joint-*/zephyr-v3.7.0-joint) ;;
    *) exit 1 ;;
esac
test ! -e "$dest"
if [[ $(stat -c %d "$base") == "$(stat -c %d "$(dirname "$dest")")" ]]; then
    cp -al "$base" "$dest"
else
    cp -a "$base" "$dest"
fi
for name in kernel/CMakeLists.txt kernel/Kconfig kernel/sched.c; do
    cp --remove-destination "$base/$name" "$dest/$name"
done
install -m 644 "$here/meldrt_joint.h" "$dest/include/zephyr/meldrt_joint.h"
install -m 644 "$here/meldrt_joint.inc" "$dest/kernel/meldrt_joint.inc"
install -m 644 "$here/joint_sched.rs" "$dest/kernel/joint_sched.rs"
git -C "$dest" apply --check "$here/v3.7.0-joint-sched.patch"
git -C "$dest" apply "$here/v3.7.0-joint-sched.patch"
