#!/usr/bin/env bash
# Change only NNoM's model workspace allocator in an isolated source tree.
set -euo pipefail
test "$(hostname -s)" = leon
base=$(realpath "$1")
root=$(realpath "$2")
[[ $base == /home/leon/esp32-pilot/* && $root == /home/leon/esp32-pilot/* ]]
original="$base/vendor/nnom-v0.4.1"
out="$root/build/nnom-ccm"
mkdir "$out"
cp -al "$original/"{src,inc,port} "$out/"
unlink "$out/src/core/nnom.c"
python3 -B - "$original" "$out" <<'PY'
from pathlib import Path
import sys

original, modified = (Path(s)/"src/core/nnom.c" for s in sys.argv[1:])
code = original.read_bytes()
replacements = (
    (b'#include "nnom.h"',
     b'#include "nnom.h"\n\nextern void *meldrt_nnom_workspace(nnom_model_t *, size_t);\n'
     b'extern void meldrt_nnom_workspace_free(void *);'),
    (b'buf = nnom_mem(buf_size);', b'buf = meldrt_nnom_workspace(m, buf_size);'),
    (b'nnom_free(m->blocks->blk);', b'meldrt_nnom_workspace_free(m->blocks->blk);'),
)
for before, after in replacements:
    if code.count(before) != 1:
        raise ValueError("Pinned NNoM allocator source differs")
    code = code.replace(before, after, 1)
modified.write_bytes(code)
PY
sha256sum "$original/src/core/nnom.c" "$out/src/core/nnom.c" > "$out/SHA256SUMS"
