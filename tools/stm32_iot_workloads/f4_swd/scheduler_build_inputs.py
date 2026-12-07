"""Stage a matched FreeRTOS configuration and an optional ready-selection extension."""
import hashlib
from pathlib import Path
import sys


def replace_once(text, before, after):
    if text.count(before) != 1:
        raise ValueError("Unexpected pinned FreeRTOS source at " + before)
    return text.replace(before, after)


def main():
    kernel, config, out = map(Path, sys.argv[1:4])
    original = (kernel / "tasks.c").read_bytes()
    if hashlib.sha256(original).hexdigest() != "6569eaf967141e1a4bedb9ced3d5ae07ebc795865930918ce60d176b6c511f84":
        raise ValueError("Expected SENSING1 FreeRTOS V10.0.1")
    cfg = config.read_text()
    cfg = replace_once(cfg, "configMAX_PRIORITIES                     4", "configMAX_PRIORITIES                     5")
    cfg = replace_once(cfg, "#define INCLUDE_vTaskDelay ", "#define INCLUDE_xTaskGetCurrentTaskHandle 1\n#define INCLUDE_vTaskDelay ")
    if sys.argv[4] == "--scheduler-gate-stock":
        cfg = replace_once(cfg, "#define INCLUDE_vTaskDelay ", "#define INCLUDE_vTaskPrioritySet 1\n#define INCLUDE_vTaskDelay ")
    (out / "FreeRTOSConfig.h").write_text(cfg)
    if sys.argv[4] in ("--scheduler-kernel", "--scheduler-information", "--scheduler-report", "--scheduler-gate"):
        src = original.decode("ascii").replace("\r\n", "\n")
        src = replace_once(src, "void vTaskSwitchContext( void )\n{",
                           '#include "window_scheduler_kernel.inc"\nvoid vTaskSwitchContext( void )\n{')
        src = replace_once(src, "taskSELECT_HIGHEST_PRIORITY_TASK();\n\t\ttraceTASK_SWITCHED_IN();",
                           "taskSELECT_HIGHEST_PRIORITY_TASK();\n\t\tprvWindowSelectReady();\n\t\ttraceTASK_SWITCHED_IN();")
        (out / "tasks.c").write_text(src)


if __name__ == "__main__":
    main()
