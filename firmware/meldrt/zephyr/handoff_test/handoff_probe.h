#ifndef HANDOFF_PROBE_H
#define HANDOFF_PROBE_H

#include <zephyr/kernel.h>

__syscall uint32_t probe_cycles(void);

#ifndef CONFIG_MELDRT_RUNTIME_STAGE
__syscall int probe_native_hint(uint32_t job, uint32_t branch);
#endif

#include <zephyr/syscalls/handoff_probe.h>
#endif
