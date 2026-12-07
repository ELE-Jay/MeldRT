"""Compare the actual v3.7.0 native policy bodies with their patched equivalents."""

import argparse
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory


KERNEL_FILES = ("sched.c", "include/kthread.h", "Kconfig", "CMakeLists.txt")
PATCH = Path(__file__).with_name("v3.7.0-native-scheduler.patch").resolve()

HARNESS = r"""
#include <assert.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdint.h>
#define ALWAYS_INLINE inline
#define __ASSERT(condition, message) assert(condition)
#define IS_ENABLED(option) (option)

struct k_thread {
    struct { int8_t prio; int32_t prio_deadline; } base;
    bool blocked, timeout, preemptible, metairq;
};
static struct k_thread *_current;
#define z_is_thread_prevented_from_running(thread) ((thread)->blocked)
#define z_is_thread_timeout_active(thread) ((thread)->timeout)
#define thread_is_preemptible(thread) ((thread)->preemptible)
#define thread_is_metairq(thread) ((thread)->metairq)

int32_t meldrt_zephyr_prio_cmp(int8_t, int8_t, uint32_t, uint32_t);
bool meldrt_zephyr_should_preempt(bool, bool, bool);
"""

CASES = r"""
int main(void)
{
    struct k_thread first = {0}, second = {0};
    _current = &first;
    const uint32_t deadlines[] = {0, 1, 0x7fffffff, 0x80000000, 0xfffffffe, UINT32_MAX};
    for (int a = INT8_MIN; a <= INT8_MAX; a++) {
        for (int b = INT8_MIN; b <= INT8_MAX; b++) {
            first.base.prio = a;
            second.base.prio = b;
            for (size_t i = 0; i < sizeof(deadlines) / sizeof(deadlines[0]); i++) {
                for (size_t j = 0; j < sizeof(deadlines) / sizeof(deadlines[0]); j++) {
                    first.base.prio_deadline = (int32_t)deadlines[i];
                    second.base.prio_deadline = (int32_t)deadlines[j];
                    assert(stock_compare(&first, &second) == rust_compare(&first, &second));
                }
            }
        }
    }
    for (unsigned flags = 0; flags < 32; flags++) {
        first.blocked = flags & 1;
        first.preemptible = flags & 2;
        second.metairq = flags & 4;
        second.timeout = flags & 8;
        int yielded = flags & 16;
        assert(stock_preempt(&second, yielded) == rust_preempt(&second, yielded));
    }
    _current = NULL;
    assert(stock_preempt(NULL, 1) && rust_preempt(NULL, 1));
}
"""


def function(path, signature, name, renamed):
    source = path.read_text()
    start = source.index(signature)
    end = source.index("\n}", start) + len("\n}")
    return source[start:end].replace(name, renamed, 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zephyr", type=Path, help="Unmodified Zephyr v3.7.0 source tree")
    parser.add_argument("--rustc", default="rustc")
    args = parser.parse_args()

    with TemporaryDirectory(prefix="meldrt-zephyr-unit-") as tmp:
        root = Path(tmp)
        patched = root / "kernel"
        for name in KERNEL_FILES:
            destination = patched / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            copyfile(args.zephyr / "kernel" / name, destination)
        run(["git", "apply", "--check", PATCH], cwd=root, check=True)
        run(["git", "apply", PATCH], cwd=root, check=True)
        rust_object = root / "policy.o"
        run([args.rustc, "--edition=2021", "--crate-type=lib", "--emit=obj",
             "-C", "panic=abort", "-C", "opt-level=2", "-D", "warnings", "-o", rust_object,
             patched / "meldrt_sched.rs"], check=True)

        stock = args.zephyr / "kernel"
        comparison = "int32_t z_sched_prio_cmp("
        preemption = "static ALWAYS_INLINE bool should_preempt("
        test = root / "check.c"
        test.write_text("\n".join((
            HARNESS,
            function(stock / "sched.c", comparison, "z_sched_prio_cmp", "stock_compare"),
            function(stock / "include/kthread.h", preemption, "should_preempt", "stock_preempt"),
            "#define CONFIG_MELDRT_RUST_SCHEDULER 1",
            function(patched / "sched.c", comparison, "z_sched_prio_cmp", "rust_compare"),
            function(patched / "include/kthread.h", preemption, "should_preempt", "rust_preempt"),
            CASES,
        )))
        binary = root / "check"
        for deadline in (False, True):
            for nonatomic in (0, 1):
                flags = ["-DCONFIG_SCHED_DEADLINE=1"] if deadline else []
                run(["cc", "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", *flags,
                     f"-DCONFIG_SWAP_NONATOMIC={nonatomic}", test, rust_object, "-o", binary],
                    check=True)
                run([binary], check=True)
                print(f"Native decisions match with deadline={int(deadline)}, nonatomic={nonatomic}")


if __name__ == "__main__":
    main()
