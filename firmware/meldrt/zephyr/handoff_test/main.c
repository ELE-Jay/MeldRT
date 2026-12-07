/* Compare protected hint dispatch through a native syscall, native IPC, or MeldRT. */
#include <errno.h>
#include <string.h>
#include <zephyr/app_memory/mem_domain.h>
#include <zephyr/device.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/sys/sys_io.h>
#include "handoff_probe.h"
#ifdef CONFIG_MELDRT_RUNTIME_STAGE
#include <zephyr/meldrt.h>
#endif

enum { NATIVE_CALL, NATIVE_IPC, MELDRT_CALL, SAMPLES = 96, FRAMES = 30 };
enum { REPORT = 3, PEER = 4, DEFERRED = 5 };
enum { TRANSFER, INVALID, EXPIRED, READ_PRIORITY, WRITE_PRIORITY };
#define MAGIC UINT32_C(0x484e4431)

struct window {
	uint32_t job, start, report_due, peer_release, peer_due, short_us, long_us, peer_us;
};
struct hint { uint32_t job, branch; };
struct user_state {
	uint32_t job, action, mode, began, returned, checks;
	int32_t result;
};
struct trial { uint32_t begin, dispatched, returned; int32_t result; };
struct witness {
	uint32_t magic, boot, mode, mpu, count, uart, uart_late, checks, baud;
	uint32_t acl_read, acl_write, acl_faults, revoked_read, revoked_write, revoked_faults;
	uint32_t service_after, unexpected, complete;
	struct trial samples[SAMPLES];
};

volatile uint32_t request[5] __attribute__((section(".noinit"), used));
static volatile struct witness evidence __attribute__((section(".noinit"), used));
static volatile union {
	struct user_state state;
	uint8_t page[128];
} report_page __aligned(128);
#define reporter report_page.state
static volatile uint32_t observed[32] __aligned(128);
K_MEM_PARTITION_DEFINE(report_partition, (void *)&report_page, sizeof(report_page), K_MEM_PARTITION_P_RW_U_RW);
K_MEM_PARTITION_DEFINE(peer_partition, (void *)observed, sizeof(observed), K_MEM_PARTITION_P_RW_U_RW);
static struct k_mem_domain report_domain, peer_domain;
static struct k_thread report, peer, sender, probe;
K_THREAD_STACK_DEFINE(report_stack, 1024);
K_THREAD_STACK_DEFINE(peer_stack, 1024);
K_THREAD_STACK_DEFINE(sender_stack, 768);
K_THREAD_STACK_DEFINE(probe_stack, 1024);
K_SEM_DEFINE(report_ready, 0, 1);
K_SEM_DEFINE(peer_ready, 0, 1);
K_SEM_DEFINE(completed, 0, 2);
static const struct device *const uart = DEVICE_DT_GET(DT_NODELABEL(usart2));
static uint32_t probe_faults;

uint32_t z_impl_probe_cycles(void) { return k_cycle_get_32(); }
static inline uint32_t z_vrfy_probe_cycles(void) { return z_impl_probe_cycles(); }
#include <zephyr/syscalls/probe_cycles_mrsh.c>

#ifndef CONFIG_MELDRT_RUNTIME_STAGE
K_MSGQ_DEFINE(hints, sizeof(struct hint), 1, 4);
K_SEM_DEFINE(acknowledged, 0, 1);
static struct k_thread broker;
K_THREAD_STACK_DEFINE(broker_stack, 1024);
static struct window active;
static bool published;

/* Setup occurs between completed rounds. The protected IPC endpoint is private to report. */
static int apply_native_hint(k_tid_t caller, uint32_t job, uint32_t branch)
{
	if (caller != &report) return -EPERM;
	if (job != active.job || branch > 1) return -EINVAL;
	if (published) return -EALREADY;
	uint32_t now = k_cyc_to_us_floor32(k_cycle_get_32() - active.start);
	if (now >= active.report_due) return -ETIMEDOUT;
	published = true;
	uint32_t tail = branch ? active.long_us : active.short_us;
	uint32_t both = now + tail + active.peer_us;
	unsigned report_first = (now + tail > active.report_due) + (both > active.peer_due);
	unsigned peer_first = (now + active.peer_us > active.peer_due) + (both > active.report_due);
	if (now >= active.peer_release && peer_first < report_first) {
		k_thread_priority_set(caller, DEFERRED);
		return 1;
	}
	return 0;
}

int z_impl_probe_native_hint(uint32_t job, uint32_t branch)
{
	return apply_native_hint(k_current_get(), job, branch);
}
static inline int z_vrfy_probe_native_hint(uint32_t job, uint32_t branch)
{
	return z_impl_probe_native_hint(job, branch);
}
#include <zephyr/syscalls/probe_native_hint_mrsh.c>

/* A dedicated endpoint identifies its sender without trusting any payload identity. */
static void run_broker(void *a, void *b, void *c)
{
	ARG_UNUSED(a); ARG_UNUSED(b); ARG_UNUSED(c);
	for (;;) {
		struct hint input;
		k_msgq_get(&hints, &input, K_FOREVER);
		/* The reporter reads only its own receipt. */
		reporter.result = apply_native_hint(&report, input.job, input.branch);
		k_sem_give(&acknowledged);
	}
}
#endif

static int submit(uint32_t mode, uint32_t job, uint32_t branch, bool timed)
{
#ifdef CONFIG_MELDRT_RUNTIME_STAGE
	ARG_UNUSED(mode);
	if (timed) reporter.began = probe_cycles();
	return k_meldrt_publish(job, branch);
#else
	if (mode == NATIVE_CALL) {
		if (timed) reporter.began = probe_cycles();
		return probe_native_hint(job, branch);
	}
	struct hint input = {job, branch};
	if (timed) reporter.began = probe_cycles();
	if (k_msgq_put(&hints, &input, K_NO_WAIT)) return -EIO;
	if (k_sem_take(&acknowledged, K_FOREVER)) return -EIO;
	return reporter.result;
#endif
}

static void run_report(void *a, void *b, void *c)
{
	ARG_UNUSED(a); ARG_UNUSED(b); ARG_UNUSED(c);
	for (;;) {
		k_sem_take(&report_ready, K_FOREVER);
		uint32_t job = reporter.job, mode = reporter.mode;
		if (reporter.action == INVALID) {
			reporter.checks = k_is_user_context() ? BIT(0) : 0;
			if (submit(mode, job + 1, 1, false) == -EINVAL) reporter.checks |= BIT(1);
			if (submit(mode, job, 2, false) == -EINVAL) reporter.checks |= BIT(2);
			if (submit(mode, job, 0, false) == 0) reporter.checks |= BIT(3);
			if (submit(mode, job, 0, false) == -EALREADY) reporter.checks |= BIT(4);
		} else if (reporter.action == EXPIRED) {
			k_msleep(25);
			reporter.result = submit(mode, job, 1, false);
		} else {
			int result = submit(mode, job, 1, true);
			reporter.returned = probe_cycles();
			reporter.result = result;
		}
		k_sem_give(&completed);
	}
}

static void run_peer(void *a, void *b, void *c)
{
	ARG_UNUSED(a); ARG_UNUSED(b); ARG_UNUSED(c);
	for (;;) {
		k_sem_take(&peer_ready, K_FOREVER);
		observed[0] = probe_cycles();
		k_sem_give(&completed);
	}
}

static bool send_frame(void)
{
	const char frame[] = "MELDRT-TEST-01\r\n";
	uint32_t start = k_cycle_get_32();
	for (unsigned i = 0; i < sizeof(frame) - 1; ++i) uart_poll_out(uart, frame[i]);
	int done;
	while ((done = uart_irq_tx_complete(uart)) == 0 &&
	       k_cyc_to_us_floor32(k_cycle_get_32() - start) < 20000) {
	}
	return done == 1 && k_cyc_to_us_floor32(k_cycle_get_32() - start) <= 20000;
}

static void run_uart(void *a, void *b, void *c)
{
	ARG_UNUSED(a); ARG_UNUSED(b); ARG_UNUSED(c);
	int64_t next = k_uptime_get();
	for (unsigned i = 0; i < FRAMES; ++i) {
		next += 20;
		k_sleep(K_TIMEOUT_ABS_MS(next));
		bool ok = send_frame();
		evidence.uart += ok;
		evidence.uart_late += !ok || k_uptime_get() > next + 20;
	}
}

static void use_priority(void *action, void *target, void *c)
{
	ARG_UNUSED(c);
	k_tid_t self = target;
	if ((uintptr_t)action == READ_PRIORITY) {
		reporter.result = k_thread_priority_get(self);
	} else {
		/* Exercise a documented self-operation on this dedicated test task. */
		k_thread_priority_set(self, 6);
		reporter.result = k_thread_priority_get(self);
	}
}

void k_sys_fatal_error_handler(unsigned int reason, const struct arch_esf *esf)
{
	if (k_current_get() == &probe && reason == K_ERR_KERNEL_OOPS) {
		++probe_faults;
	} else {
		evidence.unexpected = reason + 1;
		evidence.complete = esf == NULL ? 0 : esf->basic.pc;
		k_fatal_halt(reason);
	}
}

static int prepare(k_tid_t owner, uint32_t job)
{
	/* Force the long-path handoff even if one UART frame delays the publisher. */
	const struct window plan = {job, k_cycle_get_32(), 20000, 0, 8000, 10, 9000, 800};
#ifdef CONFIG_MELDRT_RUNTIME_STAGE
	const struct meldrt_window admitted = {plan.job, plan.start, plan.report_due, plan.peer_release,
					      plan.peer_due, plan.short_us, plan.long_us, plan.peer_us};
	return meldrt_prepare_window(owner, &peer, &admitted);
#else
	ARG_UNUSED(owner);
	active = plan;
	published = false;
	return 0;
#endif
}

static bool permission_probe(uint32_t job, bool revoke, uint32_t action, volatile uint32_t *value,
			     volatile uint32_t *faults)
{
	reporter.result = -1;
	probe_faults = 0;
	k_thread_create(&probe, probe_stack, K_THREAD_STACK_SIZEOF(probe_stack), use_priority,
			(void *)(uintptr_t)action, &probe, NULL, REPORT, K_USER, K_FOREVER);
	if (k_mem_domain_add_thread(&report_domain, &probe) || prepare(&probe, job)) return false;
	if (revoke) k_object_access_revoke(&probe, &probe);
	k_thread_start(&probe);
	if (k_thread_join(&probe, K_MSEC(100))) return false;
	*value = action == READ_PRIORITY ? reporter.result : k_thread_priority_get(&probe);
	*faults += probe_faults;
	return true;
}

static int experiment(void)
{
	struct k_mem_partition *parts[] = { &report_partition };
	struct k_mem_partition *peer_parts[] = { &peer_partition };
	if (!device_is_ready(uart) || k_mem_domain_init(&report_domain, 1, parts) ||
	    k_mem_domain_init(&peer_domain, 1, peer_parts)) return 1;
	k_thread_create(&report, report_stack, K_THREAD_STACK_SIZEOF(report_stack), run_report,
			NULL, NULL, NULL, REPORT, K_USER, K_FOREVER);
	k_thread_create(&peer, peer_stack, K_THREAD_STACK_SIZEOF(peer_stack), run_peer,
			NULL, NULL, NULL, PEER, K_USER, K_FOREVER);
	if (k_mem_domain_add_thread(&report_domain, &report) || k_mem_domain_add_thread(&peer_domain, &peer)) return 2;
	k_object_access_grant(&report_ready, &report);
	k_object_access_grant(&peer_ready, &peer);
	k_object_access_grant(&completed, &report);
	k_object_access_grant(&completed, &peer);
	reporter.mode = evidence.mode;
#ifdef CONFIG_MELDRT_RUNTIME_STAGE
	if (evidence.mode != MELDRT_CALL) return 3;
#else
	if (evidence.mode > NATIVE_IPC) return 3;
	if (evidence.mode == NATIVE_IPC) {
		k_object_access_grant(&hints, &report);
		k_object_access_grant(&acknowledged, &report);
		k_thread_create(&broker, broker_stack, K_THREAD_STACK_SIZEOF(broker_stack), run_broker,
				NULL, NULL, NULL, 2, 0, K_NO_WAIT);
	}
#endif
	k_thread_start(&report);
	k_thread_start(&peer);
	uint32_t job = 1;
	reporter.action = INVALID;
	reporter.job = job;
	if (prepare(&report, job++)) return 4;
	k_sem_give(&report_ready);
	if (k_sem_take(&completed, K_MSEC(100))) return 4;
	evidence.checks = reporter.checks;
	reporter.action = EXPIRED;
	reporter.job = job;
	if (prepare(&report, job++)) return 5;
	k_sem_give(&report_ready);
	if (k_sem_take(&completed, K_MSEC(100))) return 5;
	if (reporter.result == -ETIMEDOUT && k_thread_priority_get(&report) == REPORT) evidence.checks |= BIT(5);
	reporter.action = TRANSFER;
	k_thread_create(&sender, sender_stack, K_THREAD_STACK_SIZEOF(sender_stack), run_uart,
			NULL, NULL, NULL, 1, 0, K_NO_WAIT);
	for (unsigned i = 0; i < SAMPLES; ++i) {
		k_thread_priority_set(&report, REPORT);
		reporter.job = job;
		observed[0] = 0;
		if (prepare(&report, job++)) return 6;
		k_sem_give(&peer_ready);
		k_sem_give(&report_ready);
		if (k_sem_take(&completed, K_MSEC(100)) || k_sem_take(&completed, K_MSEC(100))) return 7;
		evidence.samples[i] = (struct trial){ reporter.began, observed[0], reporter.returned, reporter.result };
		++evidence.count;
		k_msleep(5);
	}
	if (k_thread_join(&sender, K_SECONDS(1))) return 8;
	if (!permission_probe(job++, false, READ_PRIORITY, &evidence.acl_read, &evidence.acl_faults) ||
	    !permission_probe(job++, false, WRITE_PRIORITY, &evidence.acl_write, &evidence.acl_faults) ||
	    !permission_probe(job++, true, READ_PRIORITY, &evidence.revoked_read, &evidence.revoked_faults) ||
	    !permission_probe(job++, true, WRITE_PRIORITY, &evidence.revoked_write, &evidence.revoked_faults)) return 9;
	evidence.service_after = send_frame();
	return 0;
}

int main(void)
{
	memset((void *)&evidence, 0, sizeof(evidence));
	evidence.magic = MAGIC;
	evidence.boot = request[1];
	evidence.mode = request[2];
	evidence.mpu = sys_read32(0xe000ed94);
	evidence.baud = 115200;
	int result = experiment();
	evidence.complete = result ? result : MAGIC;
	__asm volatile("dsb; bkpt #0" ::: "memory");
	return result;
}
