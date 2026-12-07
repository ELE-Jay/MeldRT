#ifndef RT_SCHEDULER_RUST_H
#define RT_SCHEDULER_RUST_H

#include <rtdef.h>

#if defined(RT_USING_SMP) || RT_CPUS_NR != 1 || RT_THREAD_PRIORITY_MAX > 256
#error MeldRT scheduler requires one CPU and at most 256 priorities
#endif

#define RT_MELDRT_EMPTY    0x100u
#define RT_MELDRT_KEEP     0x200u
#define RT_MELDRT_REQUEUE  0x400u
#define RT_MELDRT_PRIORITY  0xffu

/* The caller holds the UP scheduler's interrupt lock. No thread pointers cross
 * this boundary. RT-Thread retains its intrusive ready and wait list nodes. */
void rt_meldrt_sched_init(void);
rt_uint32_t rt_meldrt_sched_enqueue(rt_uint32_t priority, rt_uint32_t yielded);
void rt_meldrt_sched_clear(rt_uint32_t priority);
rt_uint32_t rt_meldrt_sched_pick(rt_uint32_t current, rt_uint32_t running, rt_uint32_t yielded);
rt_uint32_t rt_meldrt_sched_remaining(rt_uint32_t remaining, rt_uint32_t elapsed);

#endif
