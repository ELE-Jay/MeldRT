/* Two native inference workers, a confidence-dependent continuation, and 50 Hz UART. */
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <zephyr/device.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>
#ifdef CONFIG_MELDRT_RUNTIME_STAGE
#include <zephyr/meldrt.h>
#endif
#include "frame.h"
#include "mixed_inputs.h"
#include "model.h"

enum { REPORT_FIRST, PEER_FIRST, ADAPTIVE, POLICIES, CALIBRATE = 10, PERIOD = 20000 };
enum { REPORT_HIGH = 3, PEER_PRIO = 4, REPORT_LOW = 5 };
#define MAGIC UINT32_C(0x4d495831)

struct mixed_record {
	uint32_t magic, job, mode, image, unit, margin, branch;
	uint32_t report_start, stage, report_end, peer_release, peer_start, peer_end;
	uint32_t initial_hash, tail_hash, peer_hash, decision;
	uint32_t frames, uart_late, uart_max_us, errors;
};
BUILD_ASSERT(sizeof(struct mixed_record) == 21 * sizeof(uint32_t));

#ifdef CONFIG_ARM
volatile uint32_t request[5] __attribute__((section(".noinit"), used));
static volatile struct mixed_record mixed_rows[60] __attribute__((section(".noinit"), used));
static const struct device *const uart = DEVICE_DT_GET(DT_NODELABEL(usart2));
#else
static const struct device *const uart = DEVICE_DT_GET(DT_CHOSEN(zephyr_console));
#endif
static volatile struct mixed_record evidence;
static struct k_thread report, peer, sender;
K_THREAD_STACK_DEFINE(report_stack, 4096);
K_THREAD_STACK_DEFINE(peer_stack, 4096);
K_THREAD_STACK_DEFINE(sender_stack, 1536);
K_SEM_DEFINE(report_ready, 0, 1);
K_SEM_DEFINE(peer_ready, 0, 1);
K_SEM_DEFINE(uart_ready, 0, 1);
K_SEM_DEFINE(done, 0, 3);

static uint32_t origin, report_due, peer_due, peer_post_at;
static atomic_t peer_posted;
static uint32_t errors[3];

static uint32_t elapsed(void)
{
	return k_cyc_to_us_floor32(k_cycle_get_32() - origin);
}

static void until(uint32_t time)
{
	uint32_t now;
	while ((now = elapsed()) < time) {
		k_usleep(time - now);
	}
}

static int publish(unsigned branch)
{
#ifdef CONFIG_MELDRT_RUNTIME_STAGE
	return k_meldrt_publish(evidence.job, branch);
#else
	/* Strong native control with the same information and cost estimates. */
	if (!atomic_get(&peer_posted)) {
		return 0;
	}
	uint32_t now = elapsed();
	uint32_t tail = branch ? evidence.unit : 1000;
	uint32_t both = now + tail + evidence.unit;
	unsigned report_misses = (now + tail > report_due) + (both > peer_due);
	unsigned peer_misses = (now + evidence.unit > peer_due) + (both > report_due);
	if (peer_misses < report_misses) {
		k_thread_priority_set(k_current_get(), REPORT_LOW);
		return 1;
	}
	return 0;
#endif
}

static void run_report(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	for (;;) {
		k_sem_take(&report_ready, K_FOREVER);
		struct vision_result initial = {0}, tail = {0};
		evidence.report_start = elapsed();
		errors[0] = vision_run(0, evidence.image, &initial) != 0;
		evidence.initial_hash = initial.digest;
		evidence.margin = initial.margin;
		evidence.stage = elapsed();
		if (evidence.mode != CALIBRATE) {
			evidence.branch = initial.margin < MIXED_MARGIN;
			if (evidence.mode % POLICIES == ADAPTIVE) {
				int decision = publish(evidence.branch);
				evidence.decision = decision;
				errors[0] |= decision < 0;
			}
			if (evidence.branch) {
				errors[0] |= vision_run(0, MIXED_TAIL_IMAGE, &tail) != 0;
				evidence.tail_hash = tail.digest;
			}
		}
		evidence.report_end = elapsed();
		k_sem_give(&done);
	}
}

static void run_peer(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	for (;;) {
		k_sem_take(&peer_ready, K_FOREVER);
		struct vision_result result = {0};
		evidence.peer_start = elapsed();
		errors[1] = vision_run(1, MIXED_PEER_IMAGE, &result) != 0;
		evidence.peer_hash = result.digest;
		evidence.peer_end = elapsed();
		k_sem_give(&done);
	}
}

static void run_uart(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	for (;;) {
		k_sem_take(&uart_ready, K_FOREVER);
		unsigned frames = (evidence.unit * 7 / 2) / PERIOD;
		for (unsigned seq = 0; seq < frames; ++seq) {
			uint32_t due = (seq + 1) * PERIOD;
			until(due);
			char bytes[REPORT_BYTES];
			vision_frame(bytes, evidence.job & 15, seq);
			for (unsigned j = 0; j < sizeof(bytes); ++j) {
				uart_poll_out(uart, bytes[j]);
			}
			int completed;
			while ((completed = uart_irq_tx_complete(uart)) == 0 && elapsed() < due + 2 * PERIOD) {
			}
			uint32_t response = elapsed() - due;
			errors[2] |= completed != 1;
			++evidence.frames;
			evidence.uart_late += response > PERIOD;
			evidence.uart_max_us = MAX(evidence.uart_max_us, response);
		}
		k_sem_give(&done);
	}
}

static void run(uint32_t job, unsigned mode, unsigned image, uint32_t unit)
{
	memset((void *)&evidence, 0, sizeof(evidence));
	memset(errors, 0, sizeof(errors));
	evidence.magic = MAGIC;
	evidence.job = job;
	evidence.mode = mode;
	evidence.image = image;
	evidence.unit = unit;
	if (mode == CALIBRATE) {
		origin = k_cycle_get_32();
		k_sem_give(&report_ready);
		k_sem_take(&done, K_SECONDS(4));
		evidence.errors = errors[0] || !evidence.report_end;
		return;
	}
	if (mode >= 2 * POLICIES || unit < 5000 || unit > 400000) {
		evidence.errors = 1;
		return;
	}
	atomic_clear(&peer_posted);
	peer_post_at = unit * 3 / 4;
	bool report_tight = mode / POLICIES == 1;
	uint32_t tight = unit * 9 / 4, loose = unit * 17 / 5;
	report_due = report_tight ? tight : loose;
	peer_due = report_tight ? loose : tight;
	k_thread_priority_set(&report, mode % POLICIES == PEER_FIRST ? REPORT_LOW : REPORT_HIGH);
	origin = k_cycle_get_32();
#ifdef CONFIG_MELDRT_RUNTIME_STAGE
	if (mode % POLICIES == ADAPTIVE) {
		struct meldrt_window plan = {job, origin, report_due, peer_post_at, peer_due, 1000, unit, unit};
		if (meldrt_prepare_window(&report, &peer, &plan)) {
			evidence.errors = 1;
			return;
		}
	}
#endif
	k_sem_give(&report_ready);
	k_sem_give(&uart_ready);
	until(peer_post_at);
	evidence.peer_release = elapsed();
	atomic_set(&peer_posted, 1);
	k_sem_give(&peer_ready);
	for (unsigned i = 0; i < 3; ++i) {
		if (k_sem_take(&done, K_SECONDS(4))) {
			evidence.errors = 1;
			return;
		}
	}
	evidence.errors = errors[0] | errors[1] | errors[2];
}

#ifndef CONFIG_ARM
static void emit(void)
{
	uint32_t words[sizeof(evidence) / sizeof(uint32_t)];
	memcpy(words, (const void *)&evidence, sizeof(evidence));
	printf("MX RESULT");
	for (unsigned i = 0; i < sizeof(evidence) / sizeof(*words); ++i) {
		printf(" %" PRIu32, words[i]);
	}
	puts("");
}
#endif

static int run_batch(uint32_t job, uint32_t unit)
{
	const unsigned calibration_images[] = MIXED_CAL_IMAGES;
	const unsigned comparison_images[] = MIXED_IMAGES;
	bool calibration = unit == 0;
	const unsigned *images = calibration ? calibration_images : comparison_images;
	unsigned count = calibration ? ARRAY_SIZE(calibration_images) : ARRAY_SIZE(comparison_images);
	unsigned modes = calibration ? 1 : 2 * POLICIES;
#ifdef CONFIG_ARM
	BUILD_ASSERT(ARRAY_SIZE(comparison_images) * 2 * POLICIES <= ARRAY_SIZE(mixed_rows));
	memset((void *)mixed_rows, 0, sizeof(mixed_rows));
#endif
	for (unsigned i = 0; i < count; ++i) {
		for (unsigned n = 0; n < modes; ++n) {
			unsigned mode = (i + n) % modes;
			run(job++, calibration ? CALIBRATE : mode, images[i], unit);
#ifdef CONFIG_ARM
			mixed_rows[i * modes + n] = evidence;
#else
			emit();
#endif
			if (evidence.errors) {
				return 1;
			}
		}
	}
	return 0;
}

int main(void)
{
	if (!device_is_ready(uart) || vision_init(2)) {
#ifdef CONFIG_ARM
		memset((void *)mixed_rows, 0, sizeof(mixed_rows));
		mixed_rows[0].errors = 1;
		__asm volatile("bkpt #0");
#else
		puts("MX INIT FAILED");
#endif
		return 1;
	}
	k_thread_create(&report, report_stack, K_THREAD_STACK_SIZEOF(report_stack), run_report,
			NULL, NULL, NULL, REPORT_HIGH, 0, K_NO_WAIT);
	k_thread_create(&peer, peer_stack, K_THREAD_STACK_SIZEOF(peer_stack), run_peer,
			NULL, NULL, NULL, PEER_PRIO, 0, K_NO_WAIT);
	k_thread_create(&sender, sender_stack, K_THREAD_STACK_SIZEOF(sender_stack), run_uart,
			NULL, NULL, NULL, 1, 0, K_NO_WAIT);
#ifdef CONFIG_ARM
	int status = run_batch(request[1], request[4]);
	__asm volatile("dsb; bkpt #0" ::: "memory");
#else
	k_msleep(100);
	int status = run_batch(1, MIXED_UNIT);
	if (!status) {
		puts("MX DONE");
	}
#endif
	return status;
}
