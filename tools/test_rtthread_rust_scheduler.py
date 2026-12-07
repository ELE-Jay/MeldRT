"""Compare RT-Thread's native scheduling entry points with the Rust backend."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


KERNEL = Path(__file__).resolve().parents[1] / "third_party/os/rt-thread"
PLATFORM = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <rthw.h>
#include <rtthread.h>

static rt_base_t masked;
static unsigned switches, interrupt_switches;

rt_base_t rt_hw_interrupt_disable(void)
{
    rt_base_t previous = masked;
    masked = 1;
    return previous;
}

void rt_hw_interrupt_enable(rt_base_t previous) { masked = previous; }

rt_uint8_t *rt_hw_stack_init(void *entry, void *arg, rt_uint8_t *top, void *exit)
{
    (void)entry;
    (void)arg;
    (void)exit;
    return top;
}

void rt_hw_context_switch_to(rt_ubase_t to)
{
    assert(to == (rt_ubase_t)&rt_thread_self()->sp);
    ++switches;
}

void rt_hw_context_switch(rt_ubase_t from, rt_ubase_t to)
{
    assert(masked && from != to);
    rt_hw_context_switch_to(to);
}

void rt_hw_context_switch_interrupt(rt_ubase_t from, rt_ubase_t to,
                                    rt_thread_t previous, rt_thread_t next)
{
    assert(previous != next && next == rt_thread_self());
    assert(rt_interrupt_get_nest() != 0);
    rt_hw_context_switch(from, to);
    ++interrupt_switches;
}

void rt_hw_cpu_shutdown(void) { abort(); }

static void unused_entry(void *arg) { (void)arg; abort(); }

static void spawn(struct rt_thread *thread, const char *name, void *stack, rt_uint8_t priority)
{
    assert(rt_thread_init(thread, name, unused_entry, RT_NULL, stack, 256, priority, 2) == RT_EOK);
    assert(rt_thread_startup(thread) == RT_EOK);
}

int main(void)
{
    static struct rt_thread idle, a, b, urgent;
    static _Alignas(8) unsigned char stacks[4][256];
    const rt_uint8_t equal = RT_THREAD_PRIORITY_MAX > 32 ? 64 : 4;

    rt_system_timer_init();
    rt_system_scheduler_init();
    spawn(&idle, "idle", stacks[0], RT_THREAD_PRIORITY_MAX - 1);
    spawn(&a, "a", stacks[1], equal);
    spawn(&b, "b", stacks[2], equal);
    rt_system_scheduler_start();
    assert(rt_thread_self() == &b && switches == 1);

    rt_schedule();
    assert(rt_thread_self() == &b && switches == 1);
    rt_enter_critical();
    assert(rt_thread_yield() == RT_EOK);
    assert(rt_thread_self() == &b);
    rt_exit_critical();
    assert(rt_thread_self() == &a && switches == 2);

    rt_tick_increase();
    assert(rt_thread_self() == &a && RT_SCHED_PRIV(&a).remaining_tick == 1);
    rt_tick_increase();
    assert(rt_thread_self() == &b && RT_SCHED_PRIV(&a).remaining_tick == 2 && switches == 3);

    spawn(&urgent, "urgent", stacks[3], 0);
    assert(rt_thread_self() == &urgent && switches == 4);
    assert(rt_thread_suspend(&urgent) == RT_EOK);
    rt_schedule();
    assert(rt_thread_self() == &b && switches == 5);
    rt_interrupt_enter();
    assert(rt_thread_resume(&urgent) == RT_EOK);
    rt_interrupt_leave();
    assert(rt_thread_self() == &urgent && interrupt_switches == 1);

    struct rt_semaphore signal;
    assert(rt_sem_init(&signal, "signal", 0, RT_IPC_FLAG_PRIO) == RT_EOK);
    assert(rt_thread_suspend_to_list(&urgent, &signal.parent.suspend_thread,
                                     RT_IPC_FLAG_PRIO, RT_UNINTERRUPTIBLE) == RT_EOK);
    rt_schedule();
    assert(rt_thread_self() == &b);
    assert(rt_sem_release(&signal) == RT_EOK);
    assert(rt_thread_self() == &urgent && rt_list_isempty(&signal.parent.suspend_thread));

    rt_uint8_t priority = 1;
    assert(rt_thread_control(&a, RT_THREAD_CTRL_CHANGE_PRIORITY, &priority) == RT_EOK);
    assert(rt_thread_self() == &urgent);
    assert(rt_thread_suspend(&urgent) == RT_EOK);
    rt_schedule();
    assert(rt_thread_self() == &a && !masked && switches == 9);
    printf("%u priorities, %u switches, %u ISR switch, semaphore wakeup verified\n",
           RT_THREAD_PRIORITY_MAX, switches, interrupt_switches);
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rustc", default=os.environ.get("RUSTC", "rustc"))
    parser.add_argument("--cc", default=os.environ.get("CC", "cc"))
    args = parser.parse_args()
    src = KERNEL / "src"
    sources = [src / (name + ".c") for name in (
        "scheduler_up", "scheduler_comm", "thread", "timer", "irq", "clock",
        "cpu_up", "object", "kservice", "ipc", "idle", "defunct",
        "klibc/kerrno", "klibc/kstdio", "klibc/kstring", "klibc/rt_vsnprintf_tiny",
    )]
    with TemporaryDirectory(prefix="rtthread-meldrt-tests-") as folder:
        tmp = Path(folder)
        harness = tmp / "test.c"
        harness.write_text(PLATFORM)
        library = tmp / "libmeldrt_scheduler.a"
        subprocess.run([args.rustc, "--edition=2021", "--crate-type=staticlib", "-Cpanic=abort",
                        "-Copt-level=2", str(src / "scheduler_rust.rs"), "-o", str(library)], check=True)
        link = "-Wl,-dead_strip" if sys.platform == "darwin" else "-Wl,--gc-sections"
        for priorities in (8, 32, 256):
            (tmp / "rtconfig.h").write_text(
                "#define RT_CPUS_NR 1\n#define RT_NAME_MAX 12\n#define RT_ALIGN_SIZE 8\n"
                "#define RT_USING_SEMAPHORE\n#define RT_USING_LIBC\n"
                "#if __SIZEOF_POINTER__ == 8\n#define ARCH_CPU_64BIT\n#endif\n"
                "#define RT_BACKTRACE_LEVEL_MAX_NR 16\n"
                f"#define RT_THREAD_PRIORITY_MAX {priorities}\n#define RT_TICK_PER_SECOND 1000\n"
            )
            results = []
            for flag, extra in (("stock", []), ("rust", ["-DRT_USING_MELDRT_SCHED", str(library)])):
                binary = tmp / flag
                cmd = [args.cc, "-std=gnu11", "-O1", "-ffunction-sections", "-fdata-sections", link,
                       "-D__RT_KERNEL_SOURCE__", "-I" + str(tmp), "-I" + str(KERNEL / "include"),
                       "-I" + str(src), str(harness), *map(str, sources), *extra, "-o", str(binary)]
                subprocess.run(cmd, check=True)
                results.append(subprocess.check_output([str(binary)], text=True))
            if results[0] != results[1]:
                raise AssertionError(f"Native scheduling differed for {priorities} priorities")
            print(results[1].strip())


if __name__ == "__main__":
    main()
