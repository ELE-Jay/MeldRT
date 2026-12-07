/* Two NNoM results share a framed, nonblocking UART with a telemetry producer. */
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#ifdef MELDRT_FREERTOS
#include "joint_freertos.h"
#elif defined(MELDRT_FREERTOS_F4)
#include "joint_freertos_f4.h"
#elif defined(MELDRT_RTTHREAD)
#include "joint_rtthread.h"
#elif defined(MELDRT_THREADX)
#include "joint_threadx.h"
#else
#include <zephyr/device.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#endif
#ifdef CONFIG_MELDRT_JOINT_SCHED
#include <zephyr/meldrt_joint.h>
#endif
#if defined(MELDRT_UART_PREFIX_US) || defined(MELDRT_UART_RESERVE)
#define MELDRT_UART_WAIT
#endif
#include "mixed_inputs.h"
#include "model.h"

#if defined(MELDRT_UART_BURSTS) && (!defined(MELDRT_INCREMENTAL_RESULTS) || \
	!defined(MELDRT_STREAM_MATRIX) || defined(MELDRT_ADAPTIVE_FRAMES) || defined(MELDRT_UART_FIT_FRAMES))
#error "UART bursts require incremental streams with fixed framing"
#endif
#if defined(MELDRT_RECORD_WIRE) && (!defined(CONFIG_MELDRT_JOINT_SCHED) || \
	!defined(MELDRT_UART_BURSTS) || !defined(MELDRT_FEASIBLE_WIRE) || defined(MELDRT_WIRE_SLACK))
#error "Record arbitration requires incremental MeldRT with feasible-wire ordering"
#endif

#ifdef MELDRT_TFLM_DIAGNOSTICS
extern void vision_flush_diagnostics(void);
#endif

enum { REPORT, PEER, BACKGROUND, ROLES };
enum { FIXED_REPORT, FIXED_PEER, NATIVE_FULL, NATIVE_FRAME, NATIVE_FULL_FRAME, JOINT };
#ifdef MELDRT_RELEASE_MATRIX
enum { JOINT_AFTER_BRANCH = JOINT + 1 };
#endif
#ifdef MELDRT_STREAM_MATRIX
enum { JOINT_DRAIN = JOINT + 2, STREAM_BANKS = 3, TX_SLOTS = STREAM_BANKS * ROLES };
#ifdef MELDRT_CHECKPOINT_MATRIX
enum { JOINT_NO_CHECKPOINT = JOINT + 3 };
#ifdef MELDRT_RESERVE_CHECKPOINT_MATRIX
enum { JOINT_RESERVE_CHECKPOINT = JOINT + 4 };
#ifdef MELDRT_RELEASE_HANDOFF_MATRIX
enum { JOINT_RELEASE_HANDOFF = JOINT + 11 };
#endif
#ifdef MELDRT_MIXED_ARRIVAL_MATRIX
enum { JOINT_BRANCH_CHECKPOINT = JOINT + 5 };
#endif
#ifdef MELDRT_CROSS_BATCH_UART
enum { JOINT_CROSS_BATCH_UART = JOINT + 6 };
#endif
#ifdef MELDRT_MIXED_DEADLINE_MATRIX
enum { JOINT_DEADLINE_LOOKAHEAD = JOINT + 7 };
#endif
#ifdef MELDRT_ADAPTIVE_FRAMES
enum { JOINT_FIT_FRAME = JOINT + 8 };
#endif
#endif
#endif
#else
enum { TX_SLOTS = ROLES };
#endif
#ifdef MELDRT_INCREMENTAL_RESULTS
enum { JOINT_INCREMENTAL = JOINT + 9, JOINT_RECORDS_ONLY = JOINT + 10 };
#ifdef MELDRT_PHASE_SWEEP
enum { RESULT_WINDOWS = 8, ROWS = 72 };
#else
enum { RESULT_WINDOWS = 6, ROWS = 72 };
#endif
#else
enum { ROWS = 120 };
#endif
#ifndef MELDRT_WIRE_BAUD
#define MELDRT_WIRE_BAUD 115200
#endif
enum { HIGH = 3, PEER_PRIORITY = 4, LOW = 5, BAUD = MELDRT_WIRE_BAUD, FRAME_BYTES = 192 };
#define MAGIC UINT32_C(0x4a4f4932)
#if !defined(MELDRT_FREERTOS) && !defined(MELDRT_FREERTOS_F4) && \
	!defined(MELDRT_RTTHREAD) && !defined(MELDRT_THREADX)
#ifdef CONFIG_ARM
#define UART_NODE DT_NODELABEL(usart2)
#else
#define UART_NODE DT_CHOSEN(zephyr_console)
#endif
BUILD_ASSERT(!IS_ENABLED(CONFIG_SMP));
BUILD_ASSERT(DT_PROP(UART_NODE, current_speed) == BAUD);
static const struct device *const uart = DEVICE_DT_GET(UART_NODE);
#endif

struct joint_row {
	uint32_t magic, job, mode, image, busy, profile, unit, margin, branch;
	uint32_t release[2], start[2], stage, cpu_end[2], due[2];
	uint32_t queued[ROLES], tx_start[ROLES], tx_end[ROLES], bytes[ROLES];
	uint32_t frames[ROLES];
	uint32_t initial_digest, tail_digest, peer_digest, wire_at_stage, irq_count, errors;
#ifdef MELDRT_TIMED_MATRIX
	uint32_t arrival_ms, dispatch_ms;
#endif
#ifdef MELDRT_PIPELINED_MATRIX
	uint32_t prefix_start_ms, prefix_us;
#endif
#ifdef MELDRT_INCREMENTAL_RESULTS
	uint32_t result_at[2][RESULT_WINDOWS];
#ifdef MELDRT_RUNTIME_PROGRESS
	uint32_t report_handoffs;
#endif
#endif
#ifdef MELDRT_CHECKPOINT_MATRIX
	uint32_t carried_from;
#ifdef MELDRT_RESERVE_CHECKPOINT_MATRIX
	uint32_t reserve_wait_us;
#endif
#ifdef MELDRT_RELEASE_HANDOFF_MATRIX
	uint32_t loan_at_release;
#endif
#ifdef MELDRT_CROSS_BATCH_UART
	uint32_t wire_reservations;
#endif
#ifdef MELDRT_ADAPTIVE_FRAMES
	uint32_t fitted_frames;
#endif
#endif
};
#ifdef MELDRT_PHASE_SWEEP
BUILD_ASSERT(sizeof(struct joint_row) == 58 * sizeof(uint32_t));
#elif defined(MELDRT_RUNTIME_PROGRESS)
BUILD_ASSERT(sizeof(struct joint_row) == 54 * sizeof(uint32_t));
#elif defined(MELDRT_INCREMENTAL_RESULTS)
BUILD_ASSERT(sizeof(struct joint_row) == 53 * sizeof(uint32_t));
#elif defined(MELDRT_ADAPTIVE_FRAMES)
BUILD_ASSERT(sizeof(struct joint_row) == 45 * sizeof(uint32_t));
#elif defined(MELDRT_CROSS_BATCH_UART)
BUILD_ASSERT(sizeof(struct joint_row) == 44 * sizeof(uint32_t));
#elif defined(MELDRT_RELEASE_HANDOFF_MATRIX)
BUILD_ASSERT(sizeof(struct joint_row) == 44 * sizeof(uint32_t));
#elif defined(MELDRT_RESERVE_CHECKPOINT_MATRIX)
BUILD_ASSERT(sizeof(struct joint_row) == 43 * sizeof(uint32_t));
#elif defined(MELDRT_CHECKPOINT_MATRIX)
BUILD_ASSERT(sizeof(struct joint_row) == 42 * sizeof(uint32_t));
#elif defined(MELDRT_PIPELINED_MATRIX)
BUILD_ASSERT(sizeof(struct joint_row) == 43 * sizeof(uint32_t));
#elif defined(MELDRT_TIMED_MATRIX)
BUILD_ASSERT(sizeof(struct joint_row) == 41 * sizeof(uint32_t));
#else
BUILD_ASSERT(sizeof(struct joint_row) == 39 * sizeof(uint32_t));
#endif
#ifdef MELDRT_STREAM_MATRIX
static volatile struct joint_row *current_row;
#define row (*current_row)
#else
static volatile struct joint_row row;
#endif
#ifdef CONFIG_ARM
volatile uint32_t request[5] __attribute__((section(".noinit"), used));
static volatile struct joint_row joint_rows[ROWS] __attribute__((section(".noinit"), used));
#endif
static struct k_thread report, peer;
K_THREAD_STACK_DEFINE(report_stack, 4096);
K_THREAD_STACK_DEFINE(peer_stack, 4096);
K_SEM_DEFINE(report_go, 0, 1);
K_SEM_DEFINE(peer_go, 0, 1);
K_SEM_DEFINE(produced, 0, 2);
#ifdef MELDRT_STREAM_MATRIX
K_SEM_DEFINE(sent, 0, 1);
#else
K_SEM_DEFINE(sent, 0, ROLES);
#endif
struct scheduled_image {
	uint32_t image, arrival_ms;
#ifdef MELDRT_CHECKPOINT_MATRIX
	volatile struct joint_row *trace;
	unsigned position, peer_due_us;
#endif
};
#ifdef MELDRT_CHECKPOINT_MATRIX
K_SEM_DEFINE(carry_done, 0, 1);
static const struct scheduled_image *next_image;
static const struct scheduled_image *carry_target;
#endif
#if defined(MELDRT_RELEASE_HANDOFF_MATRIX) && defined(CONFIG_MELDRT_JOINT_SCHED)
static atomic_t report_calls_left;
static uint32_t report_call_started_us;
static uint32_t report_call_observed_us;
#endif
#ifdef MELDRT_PIPELINED_MATRIX
K_SEM_DEFINE(prefix_accepted, 0, 1);
static struct {
	struct vision_result result;
	uint32_t job, image, arrival_ms, start_ms, service_us;
	int status;
	bool requested;
} prefix;
#endif

struct packet {
	uint32_t bytes, offset, digest, ticket;
#ifdef MELDRT_INCREMENTAL_RESULTS
	uint32_t available, record_bytes, records[RESULT_WINDOWS];
#endif
#ifdef MELDRT_ADAPTIVE_FRAMES
	bool resegmented;
#endif
};
static struct packet queue[TX_SLOTS];
static unsigned pending, active = TX_SLOTS, next_ticket;
static uint32_t frame_start, frame_end;
#ifdef MELDRT_UART_BURSTS
static unsigned transfer_frames;
static uint32_t next_admission_ms;
static uint8_t tx_dma_frame[FRAME_BYTES * MELDRT_JOINT_MAX_BURST_FRAMES] __aligned(4);
#endif
#if defined(MELDRT_ADAPTIVE_FRAMES) && defined(CONFIG_MELDRT_JOINT_SCHED)
static uint32_t partial_frame_started, partial_frame_budget;
#endif
static uint32_t origin;
static unsigned errors[ROLES];
static uint32_t report_bytes[2];
static uint32_t tail_invocations = 1, peer_invocations = 1;
#ifdef MELDRT_UART_OBSERVED_READY
static uint32_t first_record_us[BACKGROUND];
#endif

#ifdef MELDRT_STREAM_MATRIX
/* Bank ownership changes only after every packet associated with it drains. */
static struct {
	volatile struct joint_row *trace;
	uint32_t origin, offset_us;
	unsigned position;
} bank[STREAM_BANKS];
static unsigned current_bank;
static uint32_t stream_origin_ms;
static bool drain_waiting;
#ifdef CONFIG_MELDRT_JOINT_SCHED
static bool stream_admitted;
BUILD_ASSERT(TX_SLOTS == MELDRT_JOINT_FRAME_SLOTS);
#endif
#ifndef CONFIG_ARM
#ifdef MELDRT_PHASE_SWEEP
static uint16_t frame_order[768];
#else
static uint16_t frame_order[512];
#endif
static unsigned frame_order_size;
#endif
#endif

#ifdef MELDRT_WORKLOAD_MATRIX
struct workload_profile {
	uint32_t report_bytes[2], peer_bytes, telemetry_bytes;
	uint32_t report_due, peer_due;
	uint32_t tail_invocations, peer_invocations;
	uint32_t telemetry_at_stage;
#ifdef MELDRT_TIMED_MATRIX
	uint32_t telemetry_delay_ms, peer_delay_ms, period_ms;
#endif
#ifdef MELDRT_PIPELINED_MATRIX
	uint32_t burst_interval_ms;
#endif
#ifdef MELDRT_STREAM_MATRIX
	uint32_t short_interval_ms;
#endif
#ifdef MELDRT_PHASE_SWEEP
	uint32_t alternate_report_due, alternate_peer_due;
	uint32_t alternate_peer_delay_ms, alternate_telemetry_delay_ms;
#endif
#ifdef MELDRT_MIXED_ARRIVAL_MATRIX
	uint32_t interval_pattern_ms[4], telemetry_pattern_ms[4];
#endif
#ifdef MELDRT_MIXED_DEADLINE_MATRIX
	uint32_t tight_report_due, relaxed_peer_due;
#endif
};
static const struct workload_profile workload_profiles[] = MELDRT_WORKLOAD_MATRIX;
static uint32_t deferred_telemetry_bytes;
#endif
#ifdef MELDRT_TIMED_MATRIX
static uint32_t release_lag_us;
static bool timed_peer;
#endif

#if defined(MELDRT_CROSS_BATCH_UART) && defined(CONFIG_MELDRT_JOINT_SCHED)
static bool cross_batch_uart_enabled(void)
{
	return row.mode == JOINT_CROSS_BATCH_UART
#ifdef MELDRT_MIXED_DEADLINE_MATRIX
	       || row.mode == JOINT_DEADLINE_LOOKAHEAD
#endif
#ifdef MELDRT_ADAPTIVE_FRAMES
	       || row.mode == JOINT_FIT_FRAME
#endif
	       ;
}
#endif

#ifdef MELDRT_STM32_DMA
extern uint32_t meldrt_uart_stm32_dma_completions(const struct device *dev);
extern uint32_t meldrt_uart_stm32_dma_pending(const struct device *dev);
#ifndef MELDRT_UART_BURSTS
static uint8_t tx_dma_frame[FRAME_BYTES] __aligned(4);
#endif
#ifdef MELDRT_STREAM_MATRIX
static uint32_t dma_checkpoint;
#endif
static void start_tx_locked(void);
#elif !defined(MELDRT_FREERTOS)
static inline void start_tx_locked(void)
{
	uart_irq_tx_enable(uart);
}
#endif

#ifdef MELDRT_UART_WAIT
static bool waiting_for_foreground;
#ifndef CONFIG_MELDRT_JOINT_SCHED
static unsigned expected_role;
static uint32_t expected_at;
#endif

static void resume_tx_locked(void)
{
	if (waiting_for_foreground) {
		waiting_for_foreground = false;
		start_tx_locked();
	}
}

static void guard_timeout(struct k_timer *timer)
{
	ARG_UNUSED(timer);
	unsigned int key = irq_lock();
	resume_tx_locked();
	irq_unlock(key);
}
K_TIMER_DEFINE(tx_guard, guard_timeout, NULL);
#endif

static uint32_t stamp(void)
{
#ifdef MELDRT_FREERTOS
	return esp_timer_get_time();
#else
	return k_cycle_get_32();
#endif
}

static uint32_t elapsed_since(uint32_t start)
{
#ifdef MELDRT_FREERTOS
	return stamp() - start;
#else
	return k_cyc_to_us_floor32(stamp() - start);
#endif
}

static uint32_t elapsed(void)
{
	uint32_t since_dispatch = elapsed_since(origin);
#ifdef MELDRT_TIMED_MATRIX
	since_dispatch += release_lag_us;
#endif
	return since_dispatch;
}

static inline unsigned packet_role(unsigned slot)
{
	return slot % ROLES;
}

static inline volatile struct joint_row *packet_row(unsigned slot)
{
#ifdef MELDRT_STREAM_MATRIX
	return bank[slot / ROLES].trace;
#else
	ARG_UNUSED(slot);
	return &row;
#endif
}

static uint32_t packet_elapsed(unsigned slot)
{
#ifdef MELDRT_STREAM_MATRIX
	return elapsed_since(bank[slot / ROLES].origin) + bank[slot / ROLES].offset_us;
#else
	ARG_UNUSED(slot);
	return elapsed();
#endif
}

static void packet_error(unsigned slot)
{
#ifdef MELDRT_STREAM_MATRIX
	packet_row(slot)->errors |= BIT(packet_role(slot));
#else
	errors[slot] |= 1;
#endif
}

static void packet_start(unsigned slot, uint32_t at)
{
	packet_row(slot)->tx_start[packet_role(slot)] = at;
}

static inline uint32_t observed_report_us(void)
{
#ifdef MELDRT_RELEASE_MATRIX
	bool preempted = row.start[PEER] != 0 && row.start[PEER] < row.stage;
#ifdef MELDRT_CHECKPOINT_MATRIX
	preempted = preempted && !row.carried_from;
#endif
	if (row.stage == 0 || preempted) {
		/* The elapsed prefix includes time spent running the peer. */
		return row.unit;
	}
#endif
#ifdef MELDRT_PIPELINED_MATRIX
	if (row.prefix_us != 0) {
		return row.prefix_us;
	}
#endif
	return row.stage - row.release[REPORT];
}

#ifdef MELDRT_TIMED_MATRIX
static uint32_t clock_ms(void)
{
#ifdef MELDRT_FREERTOS
	return esp_timer_get_time() / 1000u;
#elif defined(MELDRT_FREERTOS_F4)
	return xTaskGetTickCount();
#elif defined(MELDRT_RTTHREAD)
	return rt_tick_get();
#elif defined(MELDRT_THREADX)
	return tx_time_get();
#else
	return k_uptime_get_32();
#endif
}

static void sleep_until_ms(uint32_t target)
{
	int32_t remaining;
	while ((remaining = (int32_t)(target - clock_ms())) > 0) {
#if defined(MELDRT_FREERTOS) || defined(MELDRT_FREERTOS_F4)
		vTaskDelay(pdMS_TO_TICKS(remaining));
#elif defined(MELDRT_RTTHREAD)
		rt_thread_mdelay(remaining);
#elif defined(MELDRT_THREADX)
		tx_thread_sleep(remaining);
#elif defined(MELDRT_ADAPTIVE_FRAMES)
		int64_t now = k_uptime_get();
		k_sleep(K_TIMEOUT_ABS_MS(now + (int32_t)(target - (uint32_t)now)));
#else
		k_msleep(remaining);
#endif
	}
}
#endif

static uint32_t wire_us(uint32_t bytes)
{
	/* The F407 TC-driven pilot measured about 95 us/byte. ESP32
	 * observes completion at tick resolution when each frame drains.
	 */
	uint32_t overhead = IS_ENABLED(CONFIG_ARM) ? bytes * 9 : DIV_ROUND_UP(bytes, FRAME_BYTES) * 2000;
#if defined(MELDRT_ESP32_TX_DONE) || defined(MELDRT_WORKLOAD_MATRIX)
	overhead = 0;
#endif
	return DIV_ROUND_UP(bytes * 10000000ULL, BAUD) + overhead;
}

#ifndef MELDRT_WORKLOAD_MATRIX
static uint32_t payload_size(uint32_t time_us)
{
	uint32_t bytes = time_us * (uint64_t)BAUD / 10000000u;
	return MAX(16u, bytes);
}
#endif

static bool deadline_frames(void)
{
#ifdef MELDRT_WORKLOAD_MATRIX
	return true; /* The fixed CPU priorities use the same deadline-ordered UART. */
#else
	return row.mode >= NATIVE_FRAME;
#endif
}

#ifdef MELDRT_STREAM_MATRIX
static uint32_t packet_deadline(unsigned slot)
{
	unsigned role = packet_role(slot);
	if (role == BACKGROUND) {
		return UINT32_MAX;
	}
	volatile struct joint_row *owner = packet_row(slot);
	return (owner->arrival_ms - stream_origin_ms) * 1000u + owner->due[role];
}
#endif

static bool link_blocks_urgent(unsigned slot)
{
	if (packet_role(slot) == BACKGROUND) {
		return !deadline_frames();
	}
#ifdef MELDRT_STREAM_MATRIX
	uint32_t urgent = MIN(row.due[REPORT], row.due[PEER]);
	return packet_deadline(slot) <= (row.arrival_ms - stream_origin_ms) * 1000u + urgent;
#else
	return true;
#endif
}

static uint32_t available_bytes(const struct packet *pkt)
{
#ifdef MELDRT_INCREMENTAL_RESULTS
	return pkt->available;
#else
	return pkt->bytes;
#endif
}

#ifdef MELDRT_ESP32_TX_DONE
extern uint32_t meldrt_uart_tx_pending(const struct device *dev);
#endif

static uint32_t remaining_locked(void)
{
	uint32_t bytes = 0;
	for (unsigned slot = 0; slot < TX_SLOTS; ++slot) {
		if (!(pending & BIT(slot))) {
			continue;
		}
		const struct packet *pkt = &queue[slot];
		if (link_blocks_urgent(slot)) {
			bytes += available_bytes(pkt) - pkt->offset;
		} else if (slot == active) {
			bytes += frame_end - pkt->offset;
		}
	}
	if (active != TX_SLOTS) {
#ifdef MELDRT_STM32_DMA
		/* DMA's count omits bytes already in the data and shift registers. */
		bytes += MIN(frame_end - frame_start, meldrt_uart_stm32_dma_pending(uart) + 2u);
#elif defined(MELDRT_ESP32_TX_DONE)
		bytes += MIN(queue[active].offset - frame_start, meldrt_uart_tx_pending(uart));
#else
		bytes += MIN(queue[active].offset - frame_start, IS_ENABLED(CONFIG_ARM) ? 1u : 128u);
#endif
	}
	return wire_us(bytes);
}

#if (defined(CONFIG_MELDRT_JOINT_SCHED) && defined(MELDRT_WORKLOAD_MATRIX)) || defined(MELDRT_TIMED_MATRIX)
static uint32_t background_locked(void)
{
#ifdef MELDRT_STREAM_MATRIX
	uint32_t bytes = 0;
	for (unsigned slot = 0; slot < TX_SLOTS; ++slot) {
		if ((pending & BIT(slot)) && !link_blocks_urgent(slot)) {
			uint32_t offset = active == slot ? frame_end : queue[slot].offset;
			bytes += available_bytes(&queue[slot]) - offset;
		}
	}
	return wire_us(bytes);
#else
	if (!(pending & BIT(BACKGROUND))) {
		return 0;
	}
	uint32_t offset = active == BACKGROUND ? frame_end : queue[BACKGROUND].offset;
	return wire_us(queue[BACKGROUND].bytes - offset);
#endif
}
#endif

static int notify_serial(k_tid_t worker, volatile uint32_t *witness)
{
#ifdef CONFIG_MELDRT_JOINT_SCHED
	unsigned int key = irq_lock();
#ifdef MELDRT_STREAM_MATRIX
	if (!stream_admitted) {
		irq_unlock(key);
		return worker == NULL ? 0 : -EINVAL;
	}
#if defined(MELDRT_INCREMENTAL_ONLY) || defined(MELDRT_RUNTIME_PROGRESS)
	if (worker == NULL && witness == NULL && !meldrt_joint_serial_needs_backlog(row.job)) {
		irq_unlock(key);
		return 0;
	}
#endif
#endif
	uint32_t backlog = remaining_locked();
	uint32_t background = 0;
#ifdef MELDRT_WORKLOAD_MATRIX
	background = background_locked();
#endif
	irq_unlock(key);
	if (witness != NULL) {
		*witness = backlog;
	}
	return meldrt_joint_serial_queue(row.job, backlog, background, worker);
#else
	ARG_UNUSED(worker);
	if (witness != NULL) {
		unsigned int key = irq_lock();
		*witness = remaining_locked();
		irq_unlock(key);
	}
	return 0;
#endif
}

static void wake_uart_after_enqueue(unsigned int key, unsigned role, bool kick)
{
#ifdef MELDRT_UART_WAIT
#ifndef CONFIG_MELDRT_JOINT_SCHED
	if (role == expected_role) {
		expected_at = 0;
	}
#endif
	if (role != BACKGROUND && waiting_for_foreground) {
		k_timer_stop(&tx_guard);
		resume_tx_locked();
	}
#else
	ARG_UNUSED(role);
#endif
#ifdef MELDRT_FREERTOS
	irq_unlock(key);
	if (kick) {
		xTaskNotifyGive(uart_worker);
	}
#else
	if (kick) {
		start_tx_locked();
	}
	irq_unlock(key);
#endif
}

static int queue_packet(unsigned slot, uint32_t bytes, uint32_t digest)
{
	unsigned int key = irq_lock();
	if (pending & BIT(slot)) {
		irq_unlock(key);
		return -EALREADY;
	}
	unsigned role = packet_role(slot);
	volatile struct joint_row *owner = packet_row(slot);
	bool kick = !pending;
#ifdef MELDRT_INCREMENTAL_RESULTS
	kick = active == TX_SLOTS;
#endif
	owner->bytes[role] = bytes;
	owner->queued[role] = packet_elapsed(slot);
	queue[slot] = (struct packet){.bytes = bytes, .digest = digest, .ticket = next_ticket++};
#ifdef MELDRT_INCREMENTAL_RESULTS
	queue[slot].available = bytes;
#endif
	pending |= BIT(slot);
	wake_uart_after_enqueue(key, role, kick);
	return 0;
}

static int enqueue(unsigned role, uint32_t bytes, uint32_t digest, k_tid_t worker)
{
	if (notify_serial(worker, NULL)) {
		return -EINVAL;
	}
	unsigned slot = role;
#ifdef MELDRT_STREAM_MATRIX
	slot += current_bank * ROLES;
#endif
	return queue_packet(slot, bytes, digest);
}

#ifdef MELDRT_STREAM_MATRIX
static unsigned next_stream_frame(bool *one_frame)
{
	*one_frame = false;
	unsigned ready = pending;
#ifdef MELDRT_INCREMENTAL_RESULTS
	for (unsigned slot = 0; slot < TX_SLOTS; ++slot) {
		if ((ready & BIT(slot)) && queue[slot].offset == queue[slot].available) {
			ready &= ~BIT(slot);
		}
	}
#endif
	if (!ready) {
		return TX_SLOTS;
	}
#ifdef CONFIG_MELDRT_JOINT_SCHED
#if defined(MELDRT_INCREMENTAL_ONLY) || defined(MELDRT_RUNTIME_PROGRESS)
	if ((ready & (ready - 1)) == 0) {
		return find_lsb_set(ready) - 1;
	}
#endif
	struct meldrt_joint_frame_set set = {.ready = ready};
	unsigned visible = ready;
#ifdef MELDRT_RECORD_WIRE
	if (row.mode == JOINT_INCREMENTAL) {
		visible = pending;
	}
#endif
	for (unsigned bits = visible; bits != 0; bits &= bits - 1) {
		unsigned slot = find_lsb_set(bits) - 1;
		set.due_us[slot] = packet_deadline(slot);
		set.ticket[slot] = queue[slot].ticket;
	}
	int selected;
#ifdef MELDRT_FEASIBLE_WIRE
#ifdef MELDRT_INCREMENTAL_RESULTS
	bool feasible_wire = row.mode == JOINT_INCREMENTAL;
#else
	bool feasible_wire = row.mode == JOINT_RELEASE_HANDOFF;
#endif
	if (feasible_wire && (ready & (ready - 1)) != 0) {
		unsigned first = find_lsb_set(ready) - 1;
		uint32_t since_origin = (packet_row(first)->arrival_ms - stream_origin_ms) * 1000u;
		struct meldrt_joint_wire_costs costs = {.now_us = since_origin + packet_elapsed(first)};
		for (unsigned bits = visible; bits != 0; bits &= bits - 1) {
			unsigned slot = find_lsb_set(bits) - 1;
			if (packet_role(slot) != BACKGROUND) {
				/* Count unpublished records in the lower bound for finishing this packet. */
				costs.remaining_us[slot] = wire_us(queue[slot].bytes - queue[slot].offset);
			}
		}
#ifdef MELDRT_RECORD_WIRE
		selected = meldrt_joint_pick_record_stream_frame(set, costs,
								wire_us(FRAME_BYTES) + k_ticks_to_us_ceil32(1));
		if (selected >= (int)TX_SLOTS) {
			selected -= TX_SLOTS;
			*one_frame = true;
		}
#elif defined(MELDRT_WIRE_SLACK)
		unsigned finishable = 0;
		for (unsigned bits = ready; bits != 0; bits &= bits - 1) {
			unsigned slot = find_lsb_set(bits) - 1;
			unsigned role = packet_role(slot);
			if (role != BACKGROUND &&
			    ((ready & BIT(slot - role + (role ^ 1u))) || packet_row(slot)->tx_end[role ^ 1u])) {
				finishable |= BIT(slot);
			}
		}
		selected = meldrt_joint_pick_slack_stream_frame(set, costs, finishable,
							       wire_us(FRAME_BYTES) + k_ticks_to_us_ceil32(1));
#else
		selected = meldrt_joint_pick_feasible_stream_frame(set, costs);
#endif
	} else
#endif
	{
		selected = meldrt_joint_pick_stream_frame(set);
	}
	if (selected < 0 || selected >= (int)TX_SLOTS) {
		row.errors |= BIT(BACKGROUND);
		return TX_SLOTS;
	}
	return selected;
#else
	unsigned next = TX_SLOTS;
	for (unsigned slot = 0; slot < TX_SLOTS; ++slot) {
		if (!(ready & BIT(slot))) {
			continue;
		}
		if (next == TX_SLOTS || packet_deadline(slot) < packet_deadline(next) ||
		    (packet_deadline(slot) == packet_deadline(next) && queue[slot].ticket < queue[next].ticket)) {
			next = slot;
		}
	}
	return next;
#endif
}
#else
static unsigned fifo_stream(void)
{
	unsigned next = ROLES, oldest = ROLES;
	for (unsigned i = 0; i < ROLES; ++i) {
		if ((pending & BIT(i)) && queue[i].ticket < oldest) {
			next = i;
			oldest = queue[i].ticket;
		}
	}
	return next;
}
#endif

#ifdef MELDRT_UART_FIT_FRAMES
static bool background_reframed;

/* A shorter frame spends capacity from the same packet's fixed frame budget. */
static uint32_t background_frame_size(const struct packet *pkt, uint32_t *retry_us)
{
	uint32_t bytes = pkt->bytes - pkt->offset;
	uint32_t following = DIV_ROUND_UP(pkt->bytes, FRAME_BYTES) - row.frames[BACKGROUND] - 1;
	uint32_t largest = MIN(FRAME_BYTES, bytes - following * 16u);
	if (retry_us == NULL || *retry_us == 0) {
		return largest;
	}
	uint32_t smallest = MAX(16u, bytes - MIN(bytes, following * FRAME_BYTES));
	uint32_t margin = k_ticks_to_us_ceil32(1);
	uint32_t available = *retry_us - MIN(*retry_us, margin);
	uint32_t fitting = MIN(largest, available * FRAME_BYTES / wire_us(FRAME_BYTES));
	if (fitting >= smallest && wire_us(fitting) <= available) {
		*retry_us = 0;
		return fitting;
	}
	return largest;
}
#endif

#if defined(MELDRT_UART_FIT_FRAMES) || defined(MELDRT_ADAPTIVE_FRAMES)
static bool resegmented_payload(const struct packet *pkt)
{
#ifdef MELDRT_UART_FIT_FRAMES
	if (active == BACKGROUND && background_reframed) {
		return true;
	}
#endif
#ifdef MELDRT_ADAPTIVE_FRAMES
	return pkt->resegmented;
#else
	ARG_UNUSED(pkt);
	return false;
#endif
}
#endif

#ifdef MELDRT_UART_BURSTS
static uint32_t wire_horizon_us(void)
{
	if (next_admission_ms == 0) {
		return UINT32_MAX;
	}
	int32_t remaining_ms = (int32_t)(next_admission_ms - clock_ms());
	return remaining_ms > 1 ? (uint32_t)(remaining_ms - 1) * 1000u : 0;
}

static unsigned serial_burst(unsigned slot, uint32_t left)
{
	if (left < 2 * FRAME_BYTES || left % FRAME_BYTES != 0) {
		return 1;
	}
	uint32_t unseen_due = UINT32_MAX;
	if (stream_admitted) {
		uint32_t batch_start = (row.arrival_ms - stream_origin_ms) * 1000u;
		for (unsigned role = REPORT; role <= PEER; ++role) {
			if ((slot / ROLES != current_bank || packet_role(slot) != role) && row.cpu_end[role] == 0) {
				unseen_due = MIN(unseen_due, batch_start + row.due[role]);
			}
		}
	}
	return meldrt_joint_uart_burst_count(left / FRAME_BYTES, wire_us(FRAME_BYTES), wire_horizon_us(),
					     packet_deadline(slot), unseen_due);
}

static void format_transfer(const struct packet *pkt, unsigned role, uint32_t length)
{
	static const char hex[] = "0123456789abcdef";
	for (unsigned frame = 0; frame < transfer_frames; ++frame) {
		uint32_t offset = frame_start + frame * length;
		uint32_t digest = pkt->record_bytes ? pkt->records[offset / pkt->record_bytes] : pkt->digest;
		uint32_t marker = digest ^ offset;
		uint8_t *out = tx_dma_frame + frame * length;
		out[0] = "RPB"[role];
		for (unsigned i = 0; i < 8; ++i) {
			out[i + 1] = hex[(marker >> (4 * i)) & 15];
		}
		for (uint32_t copied = 8; copied < length - 2;) {
			uint32_t count = MIN(copied, length - 2 - copied);
			memcpy(out + 1 + copied, out + 1, count);
			copied += count;
		}
		out[length - 1] = '\n';
	}
}
#endif

static bool select_frame(uint32_t *retry_us)
{
	if (retry_us != NULL) {
		*retry_us = 0;
	}
	if (!pending) {
		return false;
	}
	unsigned next;
#ifdef MELDRT_STREAM_MATRIX
	bool one_frame;
	next = next_stream_frame(&one_frame);
	if (next == TX_SLOTS) {
		return false;
	}
#elif defined(CONFIG_MELDRT_JOINT_SCHED)
	int selected = meldrt_joint_pick_frame(row.job, pending, retry_us);
	if (selected < 0) {
		errors[BACKGROUND] |= 1;
		next = fifo_stream();
	} else {
		next = (unsigned)selected;
	}
#else
	/* Native application control with the same ready frames and deadlines. */
#ifdef MELDRT_UART_PREFIX_US
	if (pending == BIT(BACKGROUND) && retry_us != NULL) {
		uint32_t now = elapsed();
		if (expected_at > now && expected_at - now < wire_us(FRAME_BYTES)) {
			*retry_us = expected_at - now;
		}
	}
#endif
	next = fifo_stream();
	if (deadline_frames() && (pending & BIT(REPORT))) {
		next = REPORT;
	}
	if (deadline_frames() && (pending & BIT(PEER)) &&
	    (next != REPORT || row.due[PEER] < row.due[REPORT])) {
		next = PEER;
	}
#endif
	struct packet *pkt = &queue[next];
	uint32_t left = available_bytes(pkt) - pkt->offset;
	uint32_t length = left <= FRAME_BYTES ? left :
			  left < FRAME_BYTES + 16 ? left - 16 : FRAME_BYTES;
#if defined(MELDRT_ADAPTIVE_FRAMES) && defined(CONFIG_MELDRT_JOINT_SCHED)
	volatile struct joint_row *owner = packet_row(next);
	uint32_t frames_left = DIV_ROUND_UP(pkt->bytes, FRAME_BYTES) - owner->frames[packet_role(next)];
	if (pkt->resegmented) {
		length = MIN(FRAME_BYTES, left - (frames_left - 1) * 16u);
	}
#endif
#ifdef MELDRT_UART_RESERVE
	if (retry_us != NULL) {
#ifdef MELDRT_STREAM_MATRIX
		if (stream_admitted && (next / ROLES == current_bank
#ifdef MELDRT_ADAPTIVE_FRAMES
		    || packet_role(next) == BACKGROUND
#endif
		)) {
#ifdef MELDRT_UART_LATENCY_GUARD
			*retry_us = meldrt_joint_latency_frame_delay(row.job, packet_role(next), wire_us(length));
#else
			*retry_us = meldrt_joint_frame_delay(row.job, packet_role(next), wire_us(length));
#endif
		}
#ifdef MELDRT_CROSS_BATCH_UART
		else if (stream_admitted && cross_batch_uart_enabled() && packet_role(next) != BACKGROUND) {
			uint32_t batch_time = (row.arrival_ms - stream_origin_ms) * 1000u;
			uint32_t deadline = packet_deadline(next);
			if (deadline > batch_time) {
				uint32_t queued = 0;
				for (unsigned slot = 0; slot < TX_SLOTS; ++slot) {
					if ((pending & BIT(slot)) && packet_role(slot) != BACKGROUND) {
						queued += queue[slot].bytes - queue[slot].offset;
					}
				}
				*retry_us = meldrt_joint_previous_frame_delay(row.job, wire_us(length),
								      deadline - batch_time, wire_us(queued));
				row.wire_reservations += *retry_us != 0;
			}
		}
#endif
#else
		*retry_us = meldrt_joint_frame_delay(row.job, next, wire_us(length));
#endif
	}
#endif
#if defined(MELDRT_UART_START_GUARD) || defined(MELDRT_UART_FIRST_READY)
	if (retry_us != NULL && *retry_us == 0 && stream_admitted && packet_role(next) == BACKGROUND &&
	    row.tx_start[REPORT] == 0 && row.tx_start[PEER] == 0) {
#ifdef MELDRT_UART_FIRST_READY
		uint32_t queued_bytes = 0;
		for (unsigned slot = BACKGROUND; slot < TX_SLOTS; slot += ROLES) {
			if (pending & BIT(slot)) {
				queued_bytes += queue[slot].bytes - queue[slot].offset;
			}
		}
		uint32_t until_next = next_admission_ms == 0 ? UINT32_MAX : wire_horizon_us();
		*retry_us = meldrt_joint_first_ready_delay(row.job, wire_us(length), until_next,
							 wire_us(queued_bytes));
#else
		*retry_us = meldrt_joint_first_result_delay(row.job, wire_us(length), wire_horizon_us());
#endif
	}
#endif
#ifdef MELDRT_UART_FIT_FRAMES
	if (next == BACKGROUND) {
		uint32_t fitting = background_frame_size(pkt, retry_us);
		background_reframed |= fitting != length && (retry_us == NULL || *retry_us == 0);
		length = fitting;
	}
#endif
#if defined(MELDRT_ADAPTIVE_FRAMES) && defined(CONFIG_MELDRT_JOINT_SCHED)
	if (row.mode == JOINT_FIT_FRAME && retry_us != NULL) {
		uint32_t opportunity = *retry_us;
		bool background = packet_role(next) == BACKGROUND;
		if (partial_frame_budget != 0) {
			uint32_t spent = elapsed_since(partial_frame_started);
			if (background && spent < partial_frame_budget) {
				*retry_us = MAX(*retry_us, partial_frame_budget - spent);
				return false;
			}
			partial_frame_budget = 0;
		}
		bool proactive = !opportunity && background;
		if (proactive) {
			opportunity = meldrt_joint_background_window(row.job, wire_us(length));
		}
		if (opportunity != 0) {
			uint32_t guard = k_ticks_to_us_ceil32(1);
			uint32_t available = opportunity - MIN(opportunity, guard);
			uint32_t fitted = meldrt_joint_fit_serial_frame(left, frames_left, available);
			if (fitted != 0) {
				if (proactive) {
					/* An early boundary does not open a second full background slot. */
					partial_frame_started = stamp();
					partial_frame_budget = wire_us(length);
				}
				pkt->resegmented = true;
				length = fitted;
				*retry_us = 0;
				++owner->fitted_frames;
			}
		}
	}
#endif
	if (retry_us != NULL && *retry_us != 0) {
		return false;
	}
	active = next;
	frame_start = pkt->offset;
	frame_end = frame_start + length;
#ifdef MELDRT_UART_BURSTS
	transfer_frames = one_frame ? 1 : serial_burst(next, left);
	frame_end = frame_start + length * transfer_frames;
	format_transfer(pkt, packet_role(next), length);
#endif
	return true;
}

#ifndef MELDRT_UART_BURSTS
static uint8_t payload_byte(const struct packet *pkt, unsigned offset)
{
	static const char hex[] = "0123456789abcdef";
	if (offset == frame_start) {
		return "RPB"[packet_role(active)];
	}
	if (offset + 1 == frame_end) {
		return '\n';
	}
	uint32_t source_frame = frame_start;
	uint32_t digit = offset - frame_start - 1;
#if defined(MELDRT_UART_FIT_FRAMES) || defined(MELDRT_ADAPTIVE_FRAMES)
	if (resegmented_payload(pkt)) {
		/* Read the original payload in order, independent of the new frame boundaries. */
		const uint32_t payload_bytes = FRAME_BYTES - 2;
		uint32_t index = offset - 2 * packet_row(active)->frames[packet_role(active)] - 1;
		uint32_t full_frames = pkt->bytes / FRAME_BYTES;
		uint32_t tail = pkt->bytes % FRAME_BYTES;
		source_frame = index / payload_bytes * FRAME_BYTES;
		digit = index % payload_bytes;
		if (tail > 0 && tail < 16 && source_frame >= (full_frames - 1) * FRAME_BYTES) {
			source_frame = (full_frames - 1) * FRAME_BYTES;
			digit = index - (full_frames - 1) * payload_bytes;
			uint32_t penultimate = FRAME_BYTES + tail - 16;
			if (digit >= penultimate - 2) {
				source_frame += penultimate;
				digit -= penultimate - 2;
			}
		}
	}
#endif
	uint32_t digest = pkt->digest;
#ifdef MELDRT_INCREMENTAL_RESULTS
	if (pkt->record_bytes != 0) {
		digest = pkt->records[source_frame / pkt->record_bytes];
	}
#endif
	uint32_t marker = digest ^ source_frame;
	return hex[(marker >> ((digit & 7) * 4)) & 15];
}
#endif

static void tx_complete(void)
{
	unsigned slot = active;
	unsigned role = packet_role(slot);
	volatile struct joint_row *owner = packet_row(slot);
	active = TX_SLOTS;
	unsigned sent_frames = 1;
#ifdef MELDRT_UART_BURSTS
	sent_frames = transfer_frames;
#endif
	owner->frames[role] += sent_frames;
#if defined(MELDRT_STREAM_MATRIX) && !defined(CONFIG_ARM)
	if (sent_frames > ARRAY_SIZE(frame_order) - frame_order_size) {
		packet_error(slot);
	} else {
		for (unsigned i = 0; i < sent_frames; ++i) {
			frame_order[frame_order_size++] = bank[slot / ROLES].position * ROLES + role;
		}
	}
#endif
	bool finished = queue[slot].offset == queue[slot].bytes;
	if (finished) {
		owner->tx_end[role] = packet_elapsed(slot);
		pending &= ~BIT(slot);
	}
	if (notify_serial(NULL, NULL) != 0) {
		packet_error(slot);
	}
	if (finished) {
#ifdef MELDRT_STREAM_MATRIX
		if (drain_waiting) {
			drain_waiting = false;
			k_sem_give(&sent);
		}
#else
		k_sem_give(&sent);
#endif
	}
}

#if defined(MELDRT_ESP32_TX_DONE)
extern bool meldrt_uart_tx_wait_irq(const struct device *dev);
#ifdef MELDRT_ESP32_TX_IDLE_CLEAR
extern unsigned int meldrt_uart_tx_clear_idle_padding(const struct device *dev, unsigned int *before);
#endif
#elif defined(MELDRT_STM32_TXE)
extern void meldrt_uart_stm32_tx_mode(const struct device *dev, bool drain);
#elif !defined(CONFIG_ARM) && !defined(MELDRT_FREERTOS)
/* ESP32's TX-empty interrupt is separate from the hardware idle status.
 * Check idle at tick resolution after handing the last bytes to the FIFO.
 */
static void poll_wire(struct k_timer *timer)
{
	if (uart_irq_tx_complete(uart) == 1) {
		k_timer_stop(timer);
		tx_complete();
		if (pending) {
			uart_irq_tx_enable(uart);
		}
	}
}
K_TIMER_DEFINE(tx_drain, poll_wire, NULL);
#endif

#ifdef MELDRT_FREERTOS
static void transmit_freertos(void *unused)
{
	ARG_UNUSED(unused);
	uint8_t frame[FRAME_BYTES];
	for (;;) {
		ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
		while (select_frame(NULL)) {
			struct packet *pkt = &queue[active];
			uint32_t size = frame_end - frame_start;
			for (unsigned i = 0; i < size; ++i) {
				frame[i] = payload_byte(pkt, frame_start + i);
			}
			if (!pkt->offset) {
				packet_start(active, packet_elapsed(active));
			}
			if (uart_write_bytes(UART_NUM_0, frame, size) != (int)size ||
			    uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(100)) != ESP_OK) {
				packet_error(active);
			}
			pkt->offset = frame_end;
			++packet_row(active)->irq_count; /* Native driver owns the callbacks. */
			tx_complete();
		}
	}
}
#elif defined(MELDRT_STM32_DMA)
#ifndef MELDRT_UART_BURSTS
static void prepare_dma_frame(const struct packet *pkt, uint32_t size)
{
#if defined(MELDRT_UART_FIT_FRAMES) || defined(MELDRT_ADAPTIVE_FRAMES)
	if (resegmented_payload(pkt)) {
		for (uint32_t i = 0; i < size; ++i) {
			tx_dma_frame[i] = payload_byte(pkt, frame_start + i);
		}
		return;
	}
#endif
	/* A tag followed by repetitions of the same eight hex digits and a newline. */
	uint32_t ready = MIN(size - 1, 9u);
	for (uint32_t i = 0; i < ready; ++i) {
		tx_dma_frame[i] = payload_byte(pkt, frame_start + i);
	}
	while (ready < size - 1) {
		uint32_t count = MIN(ready - 1, size - 1 - ready);
		memcpy(tx_dma_frame + ready, tx_dma_frame + 1, count);
		ready += count;
	}
	tx_dma_frame[ready] = '\n';
}
#endif

static void start_tx_locked(void)
{
	uint32_t retry_us = 0;
	if (active != TX_SLOTS || !select_frame(&retry_us)) {
#ifdef MELDRT_UART_WAIT
		if (active == TX_SLOTS && retry_us != 0) {
			waiting_for_foreground = true;
			k_timer_start(&tx_guard, K_USEC(retry_us), K_NO_WAIT);
		}
#endif
		return;
	}
	struct packet *pkt = &queue[active];
	uint32_t size = frame_end - frame_start;
#ifndef MELDRT_UART_BURSTS
	prepare_dma_frame(pkt, size);
#endif
	uint32_t at = packet_elapsed(active);
	if (uart_tx(uart, tx_dma_frame, size, SYS_FOREVER_US) != 0) {
		packet_error(active);
		active = TX_SLOTS;
		(void)uart_tx_abort(uart);
		return;
	}
	if (pkt->offset == 0) {
		packet_start(active, at);
	}
	pkt->offset = frame_end;
}

static void dma_frame_complete(const struct device *dev, struct uart_event *event, void *arg)
{
	ARG_UNUSED(dev);
	ARG_UNUSED(arg);
	if (event->type != UART_TX_DONE && event->type != UART_TX_ABORTED) {
		return;
	}
	unsigned int key = irq_lock();
	if (active == TX_SLOTS || event->type == UART_TX_ABORTED ||
	    event->data.tx.buf != tx_dma_frame || event->data.tx.len != frame_end - frame_start) {
		if (active == TX_SLOTS) {
			errors[BACKGROUND] |= 1;
		} else {
			packet_error(active);
		}
		active = TX_SLOTS;
	} else {
		/* The UART driver emits TX_DONE from its transmission-complete interrupt. */
#ifdef MELDRT_STREAM_MATRIX
		uint32_t completions = meldrt_uart_stm32_dma_completions(uart);
		if (completions - dma_checkpoint != 1) {
			packet_error(active);
		}
		dma_checkpoint = completions;
		packet_row(active)->irq_count += 2;
#else
		++row.irq_count;
#endif
		tx_complete();
		start_tx_locked();
	}
	irq_unlock(key);
}
#else
static void pause_tx(const struct device *dev, uint32_t retry_us)
{
#ifdef MELDRT_UART_WAIT
	unsigned int key = irq_lock();
	uart_irq_tx_disable(dev);
	if (retry_us != 0) {
#if defined(MELDRT_STM32_TXE) && defined(MELDRT_UART_FIT_FRAMES)
		/* A foreground enqueue ends the wait even when the forecast was one tick early. */
		retry_us += k_ticks_to_us_ceil32(1);
#endif
		waiting_for_foreground = true;
		k_timer_start(&tx_guard, K_USEC(retry_us), K_NO_WAIT);
	}
	irq_unlock(key);
#else
	ARG_UNUSED(retry_us);
	uart_irq_tx_disable(dev);
#endif
}

static void transmit(const struct device *dev, void *arg)
{
	ARG_UNUSED(arg);
	uint32_t retry_us = 0;
	uart_irq_update(dev);
	if (active == TX_SLOTS) {
		if (!select_frame(&retry_us)) {
			pause_tx(dev, retry_us);
			return;
		}
#ifdef MELDRT_STM32_TXE
		meldrt_uart_stm32_tx_mode(dev, false);
#endif
	}
	struct packet *pkt = &queue[active];
	++packet_row(active)->irq_count;
	if (pkt->offset == frame_end) {
#ifdef CONFIG_ARM
		if (uart_irq_tx_complete(dev) != 1) {
			return;
		}
		tx_complete();
		if (!select_frame(&retry_us)) {
			pause_tx(dev, retry_us);
			return;
		}
#ifdef MELDRT_STM32_TXE
		meldrt_uart_stm32_tx_mode(dev, false);
#endif
		pkt = &queue[active];
#elif defined(MELDRT_ESP32_TX_DONE)
		uart_irq_tx_disable(dev);
		if (meldrt_uart_tx_wait_irq(dev)) {
			return;
		}
		tx_complete();
		if (!select_frame(&retry_us)) {
			if (retry_us != 0) {
				pause_tx(dev, retry_us);
			}
			return;
		}
		uart_irq_tx_enable(dev);
		pkt = &queue[active];
#else
		uart_irq_tx_disable(dev);
		k_timer_start(&tx_drain, K_MSEC(1), K_MSEC(1));
		return;
#endif
	}
	if (uart_irq_tx_ready(dev)) {
#ifdef MELDRT_UART_BURSTS
		const uint8_t *data = tx_dma_frame + (pkt->offset - frame_start);
		unsigned count = MIN(128u, frame_end - pkt->offset);
#else
#ifdef MELDRT_ESP32_TX_DONE
		uint8_t data[128]; /* ESP32 UART FIFO capacity. */
#else
		uint8_t data[IS_ENABLED(CONFIG_ARM) ? 1 : 32];
#endif
		unsigned count = MIN(sizeof(data), frame_end - pkt->offset);
		for (unsigned i = 0; i < count; ++i) {
			data[i] = payload_byte(pkt, pkt->offset + i);
		}
#endif
		uint32_t at = !pkt->offset ? packet_elapsed(active) : 0;
		int written = uart_fifo_fill(dev, data, count);
		if (written > 0) {
			if (!pkt->offset) {
				packet_start(active, at);
			}
			pkt->offset += written;
#ifdef MELDRT_STM32_TXE
			if (pkt->offset == frame_end) {
				meldrt_uart_stm32_tx_mode(dev, true);
			}
#endif
		}
	}
}
#endif

#ifndef CONFIG_MELDRT_JOINT_SCHED
struct cost {
	uint32_t cpu, serial;
};

static uint32_t next_boundary(uint32_t ready, uint32_t link, uint32_t frame, uint32_t *background)
{
	if (frame && *background && ready > link) {
		uint32_t occupied = MIN(DIV_ROUND_UP(ready - link, frame) * frame, *background);
		*background -= occupied;
		link += occupied;
	}
	return MAX(ready, link);
}

/* Native control with the same inference, frame and queue observations. */
static void loss(uint32_t now, uint32_t link, uint32_t background, struct cost first, struct cost second,
		 uint32_t first_due, uint32_t second_due, uint32_t frame_us, uint32_t result[3])
{
	uint32_t first_wire = next_boundary(now + first.cpu, link, frame_us, &background);
	uint32_t second_cpu = now + first.cpu + second.cpu;
	uint32_t a = first_wire + first.serial;
	uint32_t b = next_boundary(second_cpu, a, frame_us, &background) + second.serial;
	if (frame_us && second_due < first_due && second_cpu < a) {
		uint32_t wait = MAX(second_cpu, first_wire) - first_wire;
		uint32_t boundary = first_wire + DIV_ROUND_UP(wait, frame_us) * frame_us;
		if (boundary < a) {
			a += second.serial;
			b = boundary + second.serial;
		}
	}
	result[0] = (a > first_due) + (b > second_due);
	result[1] = MAX(a, first_due) - first_due + MAX(b, second_due) - second_due;
	result[2] = MAX(a, b);
}

#ifdef MELDRT_INCREMENTAL_RESULTS
/* The tuned native policy also accounts for per-record compute and wire overlap. */
static void incremental_loss(uint32_t now, uint32_t link, uint32_t background,
			     struct cost first, struct cost second, unsigned first_count, unsigned second_count,
			     uint32_t first_due, uint32_t second_due, uint32_t frame, uint32_t result[3])
{
	uint32_t wire = next_boundary(now + DIV_ROUND_UP(first.cpu, first_count), link, frame, &background);
	uint32_t a = MAX(wire + first.serial, now + first.cpu + DIV_ROUND_UP(first.serial, first_count));
	uint32_t release = now + first.cpu + DIV_ROUND_UP(second.cpu, second_count);
	uint32_t start = next_boundary(release, a, frame, &background);
	if (second_due < first_due && release < a) {
		start = wire + DIV_ROUND_UP(MAX(release, wire) - wire, frame) * frame;
		if (start < a) {
			a += second.serial;
		}
	}
	uint32_t b = MAX(start + second.serial,
			 now + first.cpu + second.cpu + DIV_ROUND_UP(second.serial, second_count));
	result[0] = (a > first_due) + (b > second_due);
	result[1] = MAX(a, first_due) - first_due + MAX(b, second_due) - second_due;
	result[2] = MAX(a, b);
}
#endif

static bool stock_peer_first(void)
{
#ifdef MELDRT_CHECKPOINT_MATRIX
	if (row.carried_from) {
		return false;
	}
#endif
	if (row.mode != NATIVE_FULL && row.mode != NATIVE_FULL_FRAME) {
		return row.mode == FIXED_PEER;
	}
	bool branch = row.branch;
	uint32_t now = elapsed();
	uint32_t link = now + row.wire_at_stage;
	uint32_t background = 0;
#ifdef MELDRT_TIMED_MATRIX
	if (timed_peer && row.release[PEER] == 0) {
		return false;
	}
	unsigned int key = irq_lock();
	link = now + remaining_locked();
	background = background_locked();
	irq_unlock(key);
#endif
	uint32_t cpu_us = row.unit;
#ifdef MELDRT_WORKLOAD_MATRIX
	const bool observe_cost = true;
#else
	const bool observe_cost = IS_ENABLED(MELDRT_JOINT_LIVE_COST);
#endif
	if (observe_cost && observed_report_us() != 0) {
		cpu_us = MIN(cpu_us, observed_report_us());
	}
	struct cost r = {branch ? cpu_us * tail_invocations : 0, wire_us(report_bytes[branch])};
	struct cost p = {cpu_us * peer_invocations, wire_us(row.bytes[PEER])};
	uint32_t a[3], b[3];
	uint32_t frame_us = deadline_frames() ? wire_us(FRAME_BYTES) : 0;
#ifdef MELDRT_INCREMENTAL_RESULTS
	unsigned report_count = branch ? tail_invocations : 1;
	incremental_loss(now, link, background, r, p, report_count, peer_invocations,
			 row.due[REPORT], row.due[PEER], frame_us, a);
	incremental_loss(now, link, background, p, r, peer_invocations, report_count,
			 row.due[PEER], row.due[REPORT], frame_us, b);
#else
	loss(now, link, background, r, p, row.due[REPORT], row.due[PEER], frame_us, a);
	loss(now, link, background, p, r, row.due[PEER], row.due[REPORT], frame_us, b);
#endif
	for (unsigned i = 0; i < ARRAY_SIZE(a); ++i) {
		if (a[i] != b[i]) {
			return b[i] < a[i];
		}
	}
	return false;
}

#ifdef MELDRT_RELEASE_MATRIX
static bool stock_early_peer_first(void)
{
	if (row.stage != 0) {
		return false;
	}
	if (row.mode == FIXED_PEER) {
		return true;
	}
	uint32_t now = elapsed();
	uint32_t spent = now - release_lag_us;
	if (row.mode != NATIVE_FULL_FRAME || spent >= row.unit || row.due[PEER] >= row.due[REPORT]) {
		return false;
	}
	unsigned int key = irq_lock();
	uint32_t link = now + remaining_locked();
	uint32_t background = background_locked();
	irq_unlock(key);
	uint32_t frame = wire_us(FRAME_BYTES);
	struct cost peer_cost = {row.unit * peer_invocations, wire_us(row.bytes[PEER])};
	struct cost report_cost = {row.unit * (1 + tail_invocations) - spent,
				   wire_us(MAX(report_bytes[0], report_bytes[1]))};
	uint32_t remaining_prefix = row.unit - spent;
	uint32_t background_after_prefix = background;
	uint32_t peer_with_wait = next_boundary(now + remaining_prefix + peer_cost.cpu,
					       link, frame, &background_after_prefix) + peer_cost.serial;
	uint32_t result[3];
	loss(now, link, background, peer_cost, report_cost, row.due[PEER], row.due[REPORT], frame, result);
	return peer_with_wait > row.due[PEER] && result[0] == 0;
}
#endif
#endif

static void record_error(unsigned role, int status)
{
	if (status != 0) {
		unsigned int key = irq_lock();
		errors[role] |= 1;
		irq_unlock(key);
	}
}

#ifdef MELDRT_INCREMENTAL_RESULTS
/* One queue slot stays owned by the batch until its last result reaches the
 * wire. Only complete, frame-aligned records become visible to the driver.
 */
static int publish_result(unsigned role, unsigned index, unsigned count, uint32_t digest)
{
	if (role >= BACKGROUND || !count || count > RESULT_WINDOWS || index >= count) {
		return -EINVAL;
	}
	uint32_t bytes = role == REPORT ? report_bytes[row.branch] : row.bytes[PEER];
	if (bytes == 0 || bytes % (count * FRAME_BYTES) != 0) {
		return -EINVAL;
	}
	bool finished = index + 1 == count;
	bool visible = finished || row.mode != JOINT;
	uint32_t now = elapsed();
	unsigned slot = current_bank * ROLES + role;
	unsigned int key = irq_lock();
	struct packet *pkt = &queue[slot];
	if (index == 0 && (pending & BIT(slot))) {
		irq_unlock(key);
		return -EALREADY;
	}
	if (index != 0 && (!(pending & BIT(slot)) || pkt->bytes != bytes ||
			  pkt->record_bytes != bytes / count || row.result_at[role][index - 1] == 0 ||
			  row.result_at[role][index] != 0)) {
		irq_unlock(key);
		return -EINVAL;
	}
	if (finished) {
		int status = notify_serial(role == REPORT ? &report : &peer, NULL);
		if (status != 0) {
			irq_unlock(key);
			return status;
		}
		row.cpu_end[role] = now;
	}
	if (index == 0) {
		*pkt = (struct packet){.bytes = bytes, .record_bytes = bytes / count, .ticket = next_ticket++};
		pending |= BIT(slot);
		row.bytes[role] = bytes;
	}
	pkt->records[index] = digest;
	row.result_at[role][index] = now;
	if (!visible) {
		irq_unlock(key);
		return 0;
	}
	if (pkt->available == 0) {
		row.queued[role] = now;
	}
	pkt->available = (index + 1) * pkt->record_bytes;
	wake_uart_after_enqueue(key, role, active == TX_SLOTS);
	return 0;
}

#if defined(MELDRT_UART_RESERVE) && defined(CONFIG_MELDRT_JOINT_SCHED)
static void forecast_record(unsigned role, uint32_t ready_in_us, uint32_t bytes_left)
{
	record_error(role, meldrt_joint_serial_expect_record(row.job, ready_in_us, wire_us(bytes_left)));
	unsigned int key = irq_lock();
	if (waiting_for_foreground) {
		k_timer_stop(&tx_guard);
		resume_tx_locked();
	}
	irq_unlock(key);
}

static bool forecast_records(unsigned mode)
{
#ifdef MELDRT_RUNTIME_PROGRESS
	if (mode == JOINT_RECORDS_ONLY) {
		return true;
	}
#endif
	return mode == JOINT_INCREMENTAL;
}
#endif
#endif

#ifdef MELDRT_PIPELINED_MATRIX
/* One successor may start its first inference after both current workers have
 * queued their output. The existing UART descriptors remain owned by the
 * current job until all frames finish. The report thread owns the model.
 */
static void prepare_successor(uint32_t job, const struct scheduled_image *next)
{
	if (next == NULL) {
		return;
	}
#ifndef MELDRT_PREFETCH_AT_RELEASE
	if ((int32_t)(clock_ms() - next->arrival_ms) < 0) {
		return;
	}
#endif
	unsigned int key = irq_lock();
	bool wire_busy = pending != 0 || active != ROLES;
	irq_unlock(key);
	if (!wire_busy) {
		return;
	}
	prefix.image = next->image;
	prefix.arrival_ms = next->arrival_ms;
	prefix.job = job + 1;
	prefix.requested = true;
	k_thread_priority_set(&report, HIGH);
	k_sem_give(&report_go);
	record_error(REPORT, k_sem_take(&prefix_accepted, K_SECONDS(3)));
}
#endif

#if defined(MELDRT_RUNTIME_PROGRESS) && defined(CONFIG_MELDRT_JOINT_SCHED) && defined(MELDRT_UART_RESERVE)
static void report_progress(unsigned completed, uint32_t invocation_us)
{
	unsigned int key = irq_lock();
	uint32_t link = remaining_locked();
	uint32_t background = background_locked();
	irq_unlock(key);
	int status = meldrt_joint_report_progress(row.job, completed, invocation_us, link, background);
	record_error(REPORT, status < 0);
	row.report_handoffs += status > 0;
}
#endif

#ifdef MELDRT_CHECKPOINT_MATRIX
/* Loan the idle peer at a completed report invocation. The next packet can
 * enter the wire queue before the report resumes, but its epoch remains distinct.
 */
static void report_checkpoint(unsigned invocations_left, uint32_t sample_us, bool at_release)
{
	const struct scheduled_image *next = next_image;
	if (next == NULL || row.queued[PEER] == 0 || sample_us == 0) {
		return;
	}
#if defined(CONFIG_MELDRT_JOINT_SCHED)
	bool reserve = false;
#ifdef MELDRT_RESERVE_CHECKPOINT_MATRIX
	reserve = row.mode == JOINT_RESERVE_CHECKPOINT;
#endif
#ifdef MELDRT_MIXED_ARRIVAL_MATRIX
	reserve |= row.mode == JOINT_BRANCH_CHECKPOINT;
#endif
#ifdef MELDRT_CROSS_BATCH_UART
	reserve |= cross_batch_uart_enabled();
#endif
	bool release_mode = false;
#ifdef MELDRT_RELEASE_HANDOFF_MATRIX
	release_mode = at_release && row.mode == JOINT_RELEASE_HANDOFF;
#endif
	if (row.mode != JOINT && !reserve && !release_mode) {
		return;
	}
#else
	const bool reserve = false;
	ARG_UNUSED(at_release);
	if (row.mode == FIXED_REPORT) {
		return;
	}
#endif
	const struct workload_profile *work = &workload_profiles[row.profile];
	uint32_t gap = (next->arrival_ms - row.arrival_ms) * 1000u;
	uint32_t release = gap + work->peer_delay_ms * 1000u;
	uint32_t now = elapsed();
	if ((!reserve && now < release) || now >= gap + next->peer_due_us) {
		return;
	}
	uint32_t peer_per_call = DIV_ROUND_UP(row.cpu_end[PEER] - row.start[PEER], peer_invocations);
	uint32_t cost = MAX(sample_us, peer_per_call);
	if (cost > row.unit) {
		return;
	}
	unsigned target = next->position % STREAM_BANKS;
	unsigned int key = irq_lock();
	bool available = !(pending & (((1u << ROLES) - 1) << (target * ROLES)));
	uint32_t blocking = remaining_locked();
	uint32_t background = background_locked();
	irq_unlock(key);
	if (!available) {
		return;
	}
	uint32_t report_left = cost * invocations_left;
	uint32_t peer_cpu = cost * peer_invocations;
#if defined(MELDRT_RELEASE_HANDOFF_MATRIX) && defined(CONFIG_MELDRT_JOINT_SCHED)
	if (at_release && report_call_started_us != 0) {
		uint32_t guard = k_ticks_to_us_ceil32(1);
		/* Use service observed after the original peer stopped running. The
		 * preempted report prefix only supplies the configured fallback.
		 */
		if (report_call_observed_us > row.unit) {
			return;
		}
		if (report_call_observed_us != 0) {
			cost = MIN(row.unit, report_call_observed_us + guard);
			report_left = cost * invocations_left;
		}
		uint32_t peer_elapsed = row.cpu_end[PEER] - row.start[PEER];
		peer_cpu = MIN(peer_cpu, peer_elapsed + guard);
		uint32_t running_since = MAX(report_call_started_us, row.cpu_end[PEER]);
		uint32_t executed = now - MIN(now, running_since);
		executed -= MIN(executed, guard);
		report_left -= MIN(cost - 1u, executed);
	}
#endif
	uint32_t peer_wire = wire_us(row.bytes[PEER]);
	uint32_t peer_due = gap + next->peer_due_us;
#ifdef CONFIG_MELDRT_JOINT_SCHED
	struct meldrt_joint_checkpoint point = {
		row.job + 1, release, peer_due, report_left, peer_cpu, peer_wire, blocking, background,
	};
#ifdef MELDRT_RESERVE_CHECKPOINT_MATRIX
	if (now < release) {
		int hold = meldrt_joint_reserve_successor(row.job, point, cost);
		if (hold <= 0) {
			record_error(REPORT, hold);
			return;
		}
		uint32_t start = elapsed();
		int64_t uptime = k_uptime_get();
		uint32_t target = next->arrival_ms + work->peer_delay_ms;
		int32_t delay = (int32_t)(target - (uint32_t)uptime);
		if (delay > 0) {
			k_sleep(K_TIMEOUT_ABS_MS(uptime + delay));
		}
		/* The absolute tick and the dispatch cycle timestamp can differ by
		 * a fraction of a tick. Keep the peer behind its measured release.
		 */
		uint32_t woke = elapsed();
		uint32_t align_us = release - MIN(release, woke);
		if (align_us < k_ticks_to_us_ceil32(1)) {
			k_busy_wait(align_us + 32u);
		}
		row.reserve_wait_us += elapsed() - start;
		key = irq_lock();
		point.wire_remaining_us = remaining_locked();
		point.background_us = background_locked();
		irq_unlock(key);
	}
#endif
	int grant = at_release ? meldrt_joint_grant_released_successor(row.job, point, !IS_ENABLED(MELDRT_WIRE_SLACK)) :
				meldrt_joint_grant_successor(row.job, point);
	if (grant <= 0) {
		record_error(REPORT, grant);
		return;
	}
#else
	if (row.mode == FIXED_PEER) {
		if (peer_due >= row.due[REPORT]) {
			return;
		}
	} else {
		struct cost report_cost = {report_left, wire_us(report_bytes[row.branch])};
		struct cost peer_cost = {peer_cpu, peer_wire};
		uint32_t first[3], later[3];
		uint32_t frame = wire_us(FRAME_BYTES);
		loss(now, now + blocking, background, peer_cost, report_cost, peer_due, row.due[REPORT], frame, first);
		loss(now, now + blocking, background, report_cost, peer_cost, row.due[REPORT], peer_due, frame, later);
		if (first[0] != 0 || later[0] == 0) {
			return;
		}
	}
#endif
	uint32_t anchor = stamp();
	uint32_t offset = elapsed() - gap;
	volatile struct joint_row *future = next->trace;
	memset((void *)future, 0, sizeof(*future));
	future->job = row.job + 1;
	future->image = next->image;
	future->arrival_ms = next->arrival_ms;
	future->due[PEER] = next->peer_due_us;
	future->bytes[PEER] = row.bytes[PEER];
	future->release[PEER] = work->peer_delay_ms * 1000u;
	future->carried_from = row.job;
#ifdef MELDRT_RELEASE_HANDOFF_MATRIX
	future->loan_at_release = at_release;
#endif
	bank[target].trace = future;
	bank[target].origin = anchor;
	bank[target].offset_us = offset;
	bank[target].position = next->position;
	next_image = NULL;
	carry_target = next;
#ifdef CONFIG_MELDRT_JOINT_SCHED
	if (at_release) {
		k_thread_priority_set(&report, LOW);
	}
#endif
	k_sem_give(&peer_go);
	record_error(REPORT, k_sem_take(&carry_done, K_SECONDS(3)));
#ifdef CONFIG_MELDRT_JOINT_SCHED
	if (at_release) {
		k_thread_priority_set(&report, HIGH);
	}
#endif
}
#endif

static uint32_t continuation(unsigned role, unsigned first, unsigned count, unsigned alternate)
{
	struct vision_result result = {0};
	uint32_t combined = 2166136261u;
#if defined(MELDRT_RELEASE_HANDOFF_MATRIX) && defined(CONFIG_MELDRT_JOINT_SCHED)
	bool track_release = role == REPORT && row.mode == JOINT_RELEASE_HANDOFF;
#endif
#if defined(MELDRT_INCREMENTAL_RESULTS) && defined(MELDRT_UART_RESERVE) && defined(CONFIG_MELDRT_JOINT_SCHED)
	uint32_t sample_us = observed_report_us();
#ifdef MELDRT_UART_OBSERVED_READY
	if (role == PEER && first_record_us[PEER] != 0) {
		sample_us = first_record_us[PEER];
	}
#endif
	bool forecast = forecast_records(row.mode);
	uint32_t bytes = role == REPORT ? report_bytes[row.branch] : row.bytes[PEER];
#endif
	for (unsigned i = 0; i < count; ++i) {
		unsigned image = i % 2 ? alternate : first;
#if defined(MELDRT_RELEASE_HANDOFF_MATRIX) && defined(CONFIG_MELDRT_JOINT_SCHED)
		if (track_release) {
			unsigned int key = irq_lock();
			atomic_set(&report_calls_left, count - i);
			report_call_started_us = elapsed();
			irq_unlock(key);
		}
#endif
#ifdef MELDRT_CHECKPOINT_MATRIX
		uint32_t start = stamp();
#endif
#if defined(MELDRT_INCREMENTAL_RESULTS) && defined(MELDRT_UART_RESERVE) && defined(CONFIG_MELDRT_JOINT_SCHED)
		if (forecast) {
			forecast_record(role, sample_us == 0 ? row.unit : MIN(sample_us, row.unit),
					bytes / count * (count - i));
		}
		uint32_t started = forecast ? stamp() : 0;
#endif
		int status = vision_run(role, image, &result);
#if defined(MELDRT_RELEASE_HANDOFF_MATRIX) && defined(CONFIG_MELDRT_JOINT_SCHED)
		if (track_release) {
			unsigned int key = irq_lock();
			if (next_image != NULL && row.cpu_end[PEER] != 0 &&
			    report_call_started_us >= row.cpu_end[PEER]) {
				uint32_t sample = elapsed() - report_call_started_us;
				report_call_observed_us = MAX(report_call_observed_us, sample);
			}
			atomic_set(&report_calls_left, count - i - 1);
			report_call_started_us = 0;
			irq_unlock(key);
		}
#endif
		record_error(role, status);
#ifdef MELDRT_INCREMENTAL_RESULTS
#if defined(MELDRT_UART_RESERVE) && defined(CONFIG_MELDRT_JOINT_SCHED)
		if (forecast) {
			sample_us = elapsed_since(started);
#ifdef MELDRT_UART_OBSERVED_READY
			if (role == PEER && i == 0 && status == 0 && sample_us != 0 && sample_us <= row.unit) {
				first_record_us[PEER] = sample_us;
			}
#endif
		}
#endif
		if (status == 0) {
			record_error(role, publish_result(role, i, count, result.digest));
		}
#ifdef MELDRT_PEER_PREFIX_GAP
		if (status == 0 && row.mode == JOINT_INCREMENTAL && role == PEER &&
		    i + 1 < count && row.stage == 0) {
			unsigned int key = irq_lock();
			const struct packet *pkt = &queue[current_bank * ROLES + PEER];
			uint32_t ready_us = wire_us(available_bytes(pkt) - pkt->offset);
			irq_unlock(key);
			int resumed = meldrt_joint_resume_report_prefix(row.job, ready_us, sample_us);
			record_error(PEER, resumed < 0);
			if (resumed > 0) {
				row.report_handoffs = 4;
			}
		}
#endif
#endif
#if defined(MELDRT_RUNTIME_PROGRESS) && defined(CONFIG_MELDRT_JOINT_SCHED) && defined(MELDRT_UART_RESERVE)
		if (status == 0 && row.mode == JOINT_INCREMENTAL && role == REPORT && i + 1 < count &&
		    row.release[PEER] != 0 && row.start[PEER] == 0) {
			report_progress(i + 1, sample_us);
		}
#endif
		combined = (combined ^ result.digest) * 16777619u;
#ifdef MELDRT_CHECKPOINT_MATRIX
		if (role == REPORT && i + 1 < count) {
			report_checkpoint(count - i - 1, elapsed_since(start), false);
		}
#endif
	}
	return count == 1 ? result.digest : combined;
}

#if defined(MELDRT_UART_PREFIX_US) || (defined(MELDRT_UART_RESERVE) && !defined(MELDRT_INCREMENTAL_RESULTS))
static void forecast_result(unsigned role, uint32_t ready_in_us)
{
#ifdef CONFIG_MELDRT_JOINT_SCHED
	record_error(role, meldrt_joint_serial_expect(row.job, ready_in_us));
#endif
	unsigned int key = irq_lock();
#ifndef CONFIG_MELDRT_JOINT_SCHED
	expected_role = role;
	expected_at = elapsed() + ready_in_us;
#endif
	if (waiting_for_foreground) {
		k_timer_stop(&tx_guard);
		resume_tx_locked();
	}
	irq_unlock(key);
}
#endif

static void run_report(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	for (;;) {
		k_sem_take(&report_go, K_FOREVER);
		struct vision_result initial = {0};
#ifdef MELDRT_PIPELINED_MATRIX
		if (prefix.requested) {
			prefix.requested = false;
			k_sem_give(&prefix_accepted);
#ifdef MELDRT_PREFETCH_AT_RELEASE
			sleep_until_ms(prefix.arrival_ms);
#endif
			prefix.start_ms = clock_ms();
			uint32_t start = stamp();
			prefix.status = vision_run(REPORT, prefix.image, &prefix.result);
			prefix.service_us = elapsed_since(start);
			continue;
		}
#endif
#ifdef MELDRT_UART_PREFIX_US
		forecast_result(REPORT, MELDRT_UART_PREFIX_US);
#endif
#ifdef MELDRT_UART_FIRST_READY
		if (row.mode == JOINT_INCREMENTAL && workload_profiles[row.profile].telemetry_bytes != 0) {
			uint32_t forecast_us = row.unit;
#ifdef MELDRT_UART_OBSERVED_READY
			if (first_record_us[REPORT] != 0) {
				forecast_us = first_record_us[REPORT];
			}
#endif
			record_error(REPORT, meldrt_joint_serial_expect(row.job, forecast_us));
		}
#endif
#ifdef MELDRT_PIPELINED_MATRIX
		if (prefix.job != 0) {
			record_error(REPORT, prefix.job != row.job || prefix.image != row.image || prefix.status);
			initial = prefix.result;
			row.prefix_start_ms = prefix.start_ms;
			row.prefix_us = prefix.service_us;
			prefix.job = 0;
		} else
#endif
		{
			record_error(REPORT, vision_run(REPORT, row.image, &initial));
		}
		row.initial_digest = initial.digest;
		row.margin = initial.margin;
		row.branch = initial.margin < MIXED_MARGIN;
		row.stage = elapsed();
#ifdef MELDRT_UART_OBSERVED_READY
		uint32_t prefix_us = observed_report_us();
		if ((row.start[PEER] == 0 || row.start[PEER] > row.stage) &&
		    prefix_us != 0 && prefix_us <= row.unit) {
			first_record_us[REPORT] = prefix_us;
		}
#endif
#ifdef MELDRT_WORKLOAD_MATRIX
		if (deferred_telemetry_bytes != 0) {
			record_error(BACKGROUND, enqueue(BACKGROUND, deferred_telemetry_bytes, row.job, NULL));
		}
#endif
#ifdef MELDRT_TIMED_MATRIX
		if (!timed_peer)
#endif
		{
			row.release[PEER] = row.stage;
			k_sem_give(&peer_go);
		}
		record_error(REPORT, notify_serial(NULL, &row.wire_at_stage));
#ifdef CONFIG_MELDRT_JOINT_SCHED
#ifdef MELDRT_PIPELINED_MATRIX
		if (row.prefix_us != 0) {
			record_error(REPORT, meldrt_joint_observe_prefix(row.job, row.prefix_us));
		}
#endif
		record_error(REPORT, k_meldrt_joint_stage(row.job, row.branch));
		record_error(REPORT, k_meldrt_joint_begin(row.job));
#else
		if (stock_peer_first()) {
			k_thread_priority_set(&report, LOW);
		}
#endif
		row.start[REPORT] = elapsed();
		if (row.branch) {
#ifdef MELDRT_MIXED_ARRIVAL_MATRIX
#ifdef CONFIG_MELDRT_JOINT_SCHED
		bool branch_boundary = row.mode == JOINT_BRANCH_CHECKPOINT;
#ifdef MELDRT_CROSS_BATCH_UART
		branch_boundary |= cross_batch_uart_enabled();
#endif
		if (branch_boundary) {
#else
		if (row.mode == FIXED_PEER || row.mode == NATIVE_FULL_FRAME) {
#endif
			report_checkpoint(tail_invocations, observed_report_us(), false);
		}
#endif
#if defined(MELDRT_UART_RESERVE) && !defined(MELDRT_INCREMENTAL_RESULTS)
			forecast_result(REPORT, observed_report_us() * tail_invocations);
#elif defined(MELDRT_UART_PREFIX_US)
			forecast_result(REPORT, observed_report_us());
#endif
			row.tail_digest = continuation(REPORT, MIXED_TAIL_IMAGE, tail_invocations, row.image);
		}
#ifdef MELDRT_INCREMENTAL_RESULTS
		if (!row.branch) {
			record_error(REPORT, publish_result(REPORT, 0, 1, initial.digest));
		}
#else
		row.cpu_end[REPORT] = elapsed();
		record_error(REPORT, enqueue(REPORT, report_bytes[row.branch],
					    row.branch ? row.tail_digest : row.initial_digest, &report));
#endif
		k_sem_give(&produced);
	}
}

static void run_peer(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	for (;;) {
		k_sem_take(&peer_go, K_FOREVER);
#ifdef MELDRT_CHECKPOINT_MATRIX
		if (carry_target != NULL) {
			const struct scheduled_image *next = carry_target;
			carry_target = NULL;
			volatile struct joint_row *future = next->trace;
			unsigned slot = (next->position % STREAM_BANKS) * ROLES + PEER;
			future->start[PEER] = packet_elapsed(slot);
			uint32_t digest = continuation(PEER, MIXED_PEER_IMAGE, peer_invocations, future->image);
			future->cpu_end[PEER] = packet_elapsed(slot);
			future->peer_digest = digest;
#ifdef CONFIG_MELDRT_JOINT_SCHED
			int owned = meldrt_joint_commit_successor(row.job, future->job);
			record_error(PEER, owned);
			if (owned == 0) {
				record_error(PEER, queue_packet(slot, future->bytes[PEER], digest));
			}
#else
			record_error(PEER, queue_packet(slot, future->bytes[PEER], digest));
#endif
			k_sem_give(&carry_done);
			continue;
		}
#endif
#ifdef CONFIG_MELDRT_JOINT_SCHED
		record_error(PEER, k_meldrt_joint_stage(row.job, 0));
		record_error(PEER, k_meldrt_joint_begin(row.job));
#endif
		row.start[PEER] = elapsed();
#if defined(MELDRT_UART_RESERVE) && !defined(MELDRT_INCREMENTAL_RESULTS)
		forecast_result(PEER, observed_report_us() * peer_invocations);
#elif defined(MELDRT_UART_PREFIX_US)
		forecast_result(PEER, observed_report_us());
#endif
		uint32_t digest = continuation(PEER, MIXED_PEER_IMAGE, peer_invocations, row.image);
#ifndef MELDRT_INCREMENTAL_RESULTS
		row.cpu_end[PEER] = elapsed();
		row.peer_digest = digest;
		record_error(PEER, enqueue(PEER, row.bytes[PEER], digest, &peer));
#else
		row.peer_digest = digest;
#endif
#ifdef MELDRT_RELEASE_MATRIX
		if (row.stage == 0) {
#ifdef CONFIG_MELDRT_JOINT_SCHED
			record_error(PEER, meldrt_joint_commit_early_peer(row.job));
#else
			k_thread_priority_set(&report, HIGH);
#endif
		}
#endif
		k_sem_give(&produced);
	}
}

#ifdef MELDRT_TIMED_MATRIX
static void release_peer(void)
{
	row.release[PEER] = elapsed();
#if defined(MELDRT_PHASE_SWEEP) && defined(CONFIG_MELDRT_JOINT_SCHED)
	record_error(PEER, meldrt_joint_set_peer_released(row.job, true));
#endif
#ifdef MELDRT_RELEASE_PREEMPT
	if (row.mode == JOINT_INCREMENTAL && row.branch && row.start[REPORT] != 0) {
		unsigned completed = 0;
		while (completed < tail_invocations && row.result_at[REPORT][completed] != 0) {
			++completed;
		}
		unsigned int key = irq_lock();
		uint32_t link = remaining_locked();
		uint32_t background = background_locked();
		irq_unlock(key);
		int status = meldrt_joint_preempt_at_peer_release(row.job, completed, link, background);
		record_error(PEER, status < 0);
		if (status == 1) {
			row.report_handoffs = 2; /* Release interrupt, before the next result boundary. */
		} else if (status == 2) {
			row.report_handoffs = 3; /* Report completion before the peer continuation. */
		}
	}
#endif
#if defined(MELDRT_RELEASE_MATRIX) && !defined(CONFIG_MELDRT_JOINT_SCHED)
	if (stock_early_peer_first()) {
		k_thread_priority_set(&report, LOW);
	}
#endif
	k_sem_give(&peer_go);
}
#endif

#ifdef MELDRT_STREAM_MATRIX
static int drain_packets(uint32_t mask)
{
	for (;;) {
		unsigned int key = irq_lock();
		bool occupied = (pending & mask) != 0;
		drain_waiting = occupied;
		irq_unlock(key);
		if (!occupied) {
			return 0;
		}
		int status = k_sem_take(&sent, K_SECONDS(3));
		if (status != 0) {
			return status;
		}
	}
}
#endif

static int run(uint32_t job, unsigned mode, unsigned image, bool busy, unsigned profile, uint32_t unit,
	       uint32_t arrival, const struct scheduled_image *next)
{
	bool carried = false;
#ifdef MELDRT_CHECKPOINT_MATRIX
	carried = row.carried_from != 0;
	if (carried && (row.job != job || row.carried_from + 1 != job ||
			row.image != image || row.arrival_ms != arrival)) {
		row.errors |= BIT(PEER);
		return 1;
	}
	next_image = next;
#endif
	if (!carried) {
		memset((void *)&row, 0, sizeof(row));
	}
#if defined(MELDRT_RELEASE_HANDOFF_MATRIX) && defined(CONFIG_MELDRT_JOINT_SCHED)
	report_call_observed_us = 0;
#endif
	memset(errors, 0, sizeof(errors));
	row.magic = MAGIC;
	row.job = job;
	row.mode = mode;
	row.image = image;
	row.busy = busy;
	row.profile = profile;
	row.unit = unit;
#ifdef MELDRT_WORKLOAD_MATRIX
	const struct workload_profile *work = &workload_profiles[profile];
	report_bytes[0] = work->report_bytes[0];
	report_bytes[1] = work->report_bytes[1];
	row.bytes[PEER] = work->peer_bytes;
	row.due[REPORT] = work->report_due;
	row.due[PEER] = work->peer_due;
#ifdef MELDRT_MIXED_DEADLINE_MATRIX
	if (bank[current_bank].position % 2) {
		row.due[REPORT] = work->tight_report_due;
		row.due[PEER] = work->relaxed_peer_due;
	}
#endif
	uint32_t background = work->telemetry_bytes;
#ifdef MELDRT_TIMED_MATRIX
	uint32_t telemetry_delay_ms = work->telemetry_delay_ms;
	uint32_t peer_delay_ms = work->peer_delay_ms;
#ifdef MELDRT_PHASE_SWEEP
	if (bank[current_bank].position % 2) {
		row.due[REPORT] = work->alternate_report_due;
		row.due[PEER] = work->alternate_peer_due;
		peer_delay_ms = work->alternate_peer_delay_ms;
		telemetry_delay_ms = work->alternate_telemetry_delay_ms;
	}
#endif
#ifdef MELDRT_MIXED_ARRIVAL_MATRIX
	telemetry_delay_ms = work->telemetry_pattern_ms[bank[current_bank].position % ARRAY_SIZE(work->telemetry_pattern_ms)];
#endif
#endif
	deferred_telemetry_bytes = work->telemetry_at_stage ? background : 0;
	background -= deferred_telemetry_bytes;
	tail_invocations = work->tail_invocations;
	peer_invocations = work->peer_invocations;
#else
	report_bytes[0] = payload_size(unit * 115 / 100);
	report_bytes[1] = payload_size(unit * 85 / 100);
	row.bytes[PEER] = payload_size(unit * 9 / 100);
	row.due[REPORT] = unit * 366 / 100;
	row.due[PEER] = unit * 335 / 100;
	if (profile) {
		/* Periodic reply target: two inference periods (including the
		 * first stage), one status payload, and two wire frame slots.
		 */
		row.due[REPORT] = unit * 4;
		row.due[PEER] = unit * 210 / 100 + 2 * (FRAME_BYTES * 10000000u / BAUD);
	}
	uint32_t background = payload_size(unit * 225 / 100);
#endif
#ifndef MELDRT_STREAM_MATRIX
	active = TX_SLOTS;
	pending = next_ticket = 0;
#endif
#ifdef MELDRT_UART_FIT_FRAMES
	background_reframed = false;
#endif
#if defined(MELDRT_UART_PREFIX_US) && !defined(CONFIG_MELDRT_JOINT_SCHED)
	expected_at = 0;
#endif
	k_thread_priority_set(&report, HIGH);
#if defined(MELDRT_STM32_DMA) && !defined(MELDRT_STREAM_MATRIX)
	uint32_t dma_start_count = meldrt_uart_stm32_dma_completions(uart);
#endif
#ifdef MELDRT_TIMED_MATRIX
	sleep_until_ms(arrival);
#ifdef MELDRT_UART_BURSTS
	unsigned int tx_key = irq_lock();
	next_admission_ms = next == NULL ? 0 : next->arrival_ms;
	irq_unlock(tx_key);
#endif
	row.arrival_ms = arrival;
	row.dispatch_ms = clock_ms();
	release_lag_us = (row.dispatch_ms - arrival) * 1000u;
	timed_peer = peer_delay_ms != 0;
#else
	ARG_UNUSED(arrival);
#endif
	origin = stamp();
#ifdef MELDRT_STREAM_MATRIX
	if (carried) {
		origin = bank[current_bank].origin;
		release_lag_us = bank[current_bank].offset_us;
	} else {
		bank[current_bank].origin = origin;
		bank[current_bank].offset_us = release_lag_us;
	}
#endif
#ifdef CONFIG_MELDRT_JOINT_SCHED
	struct meldrt_joint_plan report_plan = {row.due[REPORT],
		{unit * (1 + tail_invocations), wire_us(MAX(report_bytes[0], report_bytes[1]))},
		{{0, wire_us(report_bytes[0])}, {unit * tail_invocations, wire_us(report_bytes[1])}},
		{0, tail_invocations}};
	struct meldrt_joint_cost peer_cost = {unit * peer_invocations, wire_us(row.bytes[PEER])};
	struct meldrt_joint_plan peer_plan = {row.due[PEER], peer_cost, {peer_cost, peer_cost},
					      {peer_invocations, peer_invocations}};
	if (meldrt_joint_admit(&report, &peer, job, &report_plan, &peer_plan, 0, wire_us(FRAME_BYTES),
			       IS_ENABLED(MELDRT_JOINT_LIVE_COST))) {
		row.errors = 1;
		return 1;
	}
#ifdef MELDRT_TIMED_MATRIX
	if (meldrt_joint_arrival_lag(job, carried ? elapsed() : release_lag_us)) {
		(void)meldrt_joint_finish(job);
		row.errors = 1;
		return 1;
	}
#ifdef MELDRT_PHASE_SWEEP
	if (timed_peer && meldrt_joint_set_peer_released(job, false)) {
		(void)meldrt_joint_finish(job);
		row.errors = 1;
		return 1;
	}
#endif
#endif
#ifdef MELDRT_RELEASE_MATRIX
	int early_status = 0;
	if (!carried && mode != JOINT_AFTER_BRANCH) {
#ifdef MELDRT_PHASE_ADMISSION
		if (mode == JOINT_INCREMENTAL) {
			early_status = meldrt_joint_enable_branch_lookahead(job, unit);
		} else
#endif
#ifdef MELDRT_MIXED_DEADLINE_MATRIX
		if (mode == JOINT_DEADLINE_LOOKAHEAD
#ifdef MELDRT_ADAPTIVE_FRAMES
		    || mode == JOINT_FIT_FRAME
#endif
		) {
			early_status = meldrt_joint_enable_branch_lookahead(job, unit);
		} else
#endif
		{
			early_status = meldrt_joint_enable_early_peer(job, unit);
		}
	}
	if (early_status) {
		(void)meldrt_joint_finish(job);
		row.errors = 1;
		return 1;
	}
#endif
#ifdef MELDRT_UART_RESERVE
#ifdef MELDRT_INCREMENTAL_RESULTS
	bool reserve_uart = forecast_records(mode);
#else
	bool reserve_uart = !carried;
#endif
	if (reserve_uart && meldrt_joint_enable_reservation(job, k_ticks_to_us_ceil32(2))) {
		(void)meldrt_joint_finish(job);
		row.errors = 1;
		return 1;
	}
#endif
#ifdef MELDRT_INCREMENTAL_RESULTS
	bool project_records = mode == JOINT_INCREMENTAL;
#ifdef MELDRT_RUNTIME_PROGRESS
	project_records |= mode == JOINT_RECORDS_ONLY;
#endif
	if (project_records && meldrt_joint_enable_incremental(job)) {
		(void)meldrt_joint_finish(job);
		row.errors = 1;
		return 1;
	}
#endif
#ifdef MELDRT_STREAM_MATRIX
	unsigned int admission_key = irq_lock();
	stream_admitted = true;
	irq_unlock(admission_key);
	record_error(REPORT, notify_serial(NULL, NULL));
#endif
#endif
	if (busy && background != 0
#ifdef MELDRT_TIMED_MATRIX
	    && telemetry_delay_ms == 0
#endif
	) {
		record_error(BACKGROUND, enqueue(BACKGROUND, background, job, NULL));
	}
	row.release[REPORT] = elapsed();
	k_sem_give(&report_go);
#ifdef MELDRT_TIMED_MATRIX
	if (!carried && timed_peer && (telemetry_delay_ms == 0 ||
			   peer_delay_ms <= telemetry_delay_ms)) {
		sleep_until_ms(arrival + peer_delay_ms);
		release_peer();
	}
	if (telemetry_delay_ms != 0) {
		sleep_until_ms(arrival + telemetry_delay_ms);
		record_error(BACKGROUND, enqueue(BACKGROUND, background, job, NULL));
	}
	if (!carried && timed_peer && peer_delay_ms > telemetry_delay_ms &&
	    telemetry_delay_ms != 0) {
		sleep_until_ms(arrival + peer_delay_ms);
		release_peer();
	}
#endif
	unsigned produced_count = carried ? 1 : 0;
#if defined(MELDRT_RELEASE_HANDOFF_MATRIX) && defined(CONFIG_MELDRT_JOINT_SCHED)
	if (mode == JOINT_RELEASE_HANDOFF && next != NULL) {
		uint32_t target = next->arrival_ms + work->peer_delay_ms;
		uint32_t release = (target - arrival) * 1000u;
		while (produced_count < 2) {
			int64_t now = k_uptime_get();
			int32_t left = (int32_t)(target - (uint32_t)now);
			if (left <= 0 || k_sem_take(&produced, K_TIMEOUT_ABS_MS(now + left)) != 0) {
				unsigned calls_left = atomic_get(&report_calls_left);
				if (calls_left != 0) {
					uint32_t align = release - MIN(release, elapsed());
					if (align != 0 && align <= k_ticks_to_us_ceil32(1)) {
						k_busy_wait(align);
					}
					report_checkpoint(calls_left, observed_report_us(), true);
				}
				break;
			}
			++produced_count;
		}
	}
#endif
	for (; produced_count < 2; ++produced_count) {
		record_error(REPORT, k_sem_take(&produced, K_SECONDS(3)));
	}
#ifdef MELDRT_PIPELINED_MATRIX
	prepare_successor(job, next);
#else
	ARG_UNUSED(next);
#endif
#ifdef MELDRT_STREAM_MATRIX
	if (mode == JOINT_DRAIN) {
		record_error(BACKGROUND, drain_packets(UINT32_MAX));
	}
#else
	for (unsigned i = 0; i < (busy ? 3u : 2u); ++i) {
		record_error(BACKGROUND, k_sem_take(&sent, K_SECONDS(3)));
	}
#endif
#if defined(MELDRT_STM32_DMA) && !defined(MELDRT_STREAM_MATRIX)
	uint32_t dma_events = meldrt_uart_stm32_dma_completions(uart) - dma_start_count;
	if (dma_events != row.irq_count) {
		errors[BACKGROUND] |= 1;
	}
	row.irq_count += dma_events;
#endif
#ifdef CONFIG_MELDRT_JOINT_SCHED
#ifdef MELDRT_STREAM_MATRIX
	admission_key = irq_lock();
	stream_admitted = false;
#ifdef MELDRT_UART_WAIT
	if (waiting_for_foreground) {
		k_timer_stop(&tx_guard);
		resume_tx_locked();
	}
#endif
	irq_unlock(admission_key);
#endif
	record_error(REPORT, meldrt_joint_finish(job));
#endif
	unsigned int key = irq_lock();
	row.errors |= errors[REPORT] | (errors[PEER] << 1) | (errors[BACKGROUND] << 2);
	irq_unlock(key);
	return row.errors != 0;
}

#ifndef CONFIG_ARM
static void emit_row(const volatile struct joint_row *completed)
{
	uint32_t words[sizeof(row) / sizeof(uint32_t)];
	memcpy(words, (const void *)completed, sizeof(words));
	printf("JT RESULT");
	for (unsigned j = 0; j < ARRAY_SIZE(words); ++j) {
		printf(" %" PRIu32, words[j]);
	}
	puts("");
}
#endif

static int run_batch(uint32_t job, uint32_t unit)
{
	const unsigned images[] = MIXED_IMAGES;
#ifdef MELDRT_WORKLOAD_MATRIX
#ifdef CONFIG_MELDRT_JOINT_SCHED
#ifdef MELDRT_INCREMENTAL_ONLY
	const unsigned policies[] = {JOINT_INCREMENTAL};
#elif defined(MELDRT_INCREMENTAL_RESULTS)
	const unsigned policies[] = {JOINT, JOINT_RECORDS_ONLY, JOINT_INCREMENTAL};
#elif defined(MELDRT_FIT_ONLY)
	const unsigned policies[] = {JOINT_FIT_FRAME};
#elif defined(MELDRT_ADAPTIVE_FRAMES)
	const unsigned policies[] = {JOINT_CROSS_BATCH_UART, JOINT_DEADLINE_LOOKAHEAD, JOINT_FIT_FRAME};
#elif defined(MELDRT_MIXED_DEADLINE_MATRIX)
	const unsigned policies[] = {JOINT_CROSS_BATCH_UART, JOINT_DEADLINE_LOOKAHEAD};
#elif defined(MELDRT_CROSS_BATCH_UART_ONLY)
	const unsigned policies[] = {JOINT_CROSS_BATCH_UART};
#elif defined(MELDRT_CROSS_BATCH_UART)
	const unsigned policies[] = {JOINT_BRANCH_CHECKPOINT, JOINT_CROSS_BATCH_UART};
#elif defined(MELDRT_MIXED_ARRIVAL_MATRIX)
	const unsigned policies[] = {JOINT, JOINT_RESERVE_CHECKPOINT, JOINT_BRANCH_CHECKPOINT};
#elif defined(MELDRT_RELEASE_HANDOFF_ONLY)
	const unsigned policies[] = {JOINT_RELEASE_HANDOFF};
#elif defined(MELDRT_RELEASE_HANDOFF_MATRIX)
	const unsigned policies[] = {JOINT, JOINT_RESERVE_CHECKPOINT, JOINT_RELEASE_HANDOFF};
#elif defined(MELDRT_RESERVE_CHECKPOINT_MATRIX)
	const unsigned policies[] = {JOINT, JOINT_RESERVE_CHECKPOINT};
#elif defined(MELDRT_CHECKPOINT_MATRIX)
	const unsigned policies[] = {JOINT, JOINT_NO_CHECKPOINT};
#elif defined(MELDRT_STREAM_MATRIX)
	const unsigned policies[] = {JOINT, JOINT_DRAIN};
#elif defined(MELDRT_RELEASE_MATRIX)
	const unsigned policies[] = {JOINT, JOINT_AFTER_BRANCH};
#else
	const unsigned policies[] = {JOINT};
#endif
#else
	const unsigned policies[] = {FIXED_REPORT, FIXED_PEER, NATIVE_FULL_FRAME};
#endif
	enum { variants = ARRAY_SIZE(workload_profiles) * ARRAY_SIZE(policies) };
#else
#ifdef CONFIG_MELDRT_JOINT_SCHED
	const unsigned first = JOINT, modes = 1;
#elif defined(MELDRT_JOINT_LIVE_COST)
	const unsigned first = NATIVE_FULL_FRAME, modes = 1;
#else
	const unsigned first = FIXED_REPORT, modes = JOINT;
#endif
	const unsigned variants = 4 * modes;
#endif
	if (unit < 5000 || unit > 400000) {
		return 1;
	}
#if defined(MELDRT_STM32_DMA) && defined(MELDRT_STREAM_MATRIX)
	dma_checkpoint = meldrt_uart_stm32_dma_completions(uart);
#endif
#ifdef CONFIG_ARM
#ifdef MELDRT_WORKLOAD_MATRIX
	BUILD_ASSERT(ARRAY_SIZE(images) * variants <= ROWS);
#else
	BUILD_ASSERT(4 * ARRAY_SIZE(images) * JOINT <= ROWS);
#endif
	memset((void *)joint_rows, 0, sizeof(joint_rows));
	unsigned index = 0;
#endif
#ifdef MELDRT_TIMED_MATRIX
	const unsigned outer = variants, inner = ARRAY_SIZE(images);
#ifndef CONFIG_ARM
	static struct joint_row stream_rows[ARRAY_SIZE(images)];
#endif
#else
	const unsigned outer = ARRAY_SIZE(images), inner = variants;
#endif
	for (unsigned i = 0; i < outer; ++i) {
#ifdef MELDRT_TIMED_MATRIX
		uint32_t arrival = clock_ms();
#ifdef MELDRT_STREAM_MATRIX
		stream_origin_ms = arrival;
		next_ticket = 0;
#ifndef CONFIG_ARM
		frame_order_size = 0;
#ifdef MELDRT_CHECKPOINT_MATRIX
		memset(stream_rows, 0, sizeof(stream_rows));
#endif
#endif
#endif
#else
		uint32_t arrival = 0;
#endif
		for (unsigned step = 0; step < inner; ++step) {
#ifdef MELDRT_STREAM_MATRIX
			current_bank = step % STREAM_BANKS;
#ifdef CONFIG_ARM
			current_row = &joint_rows[index++];
#else
			current_row = &stream_rows[step];
#endif
#ifdef MELDRT_CHECKPOINT_MATRIX
			if (!row.carried_from)
#endif
			{
				if (drain_packets(((1u << ROLES) - 1) << (current_bank * ROLES))) {
					return 1;
				}
			}
			bank[current_bank].trace = current_row;
			bank[current_bank].position = step;
#endif
#ifdef MELDRT_TIMED_MATRIX
			unsigned variant = i, image = images[step];
#else
			unsigned variant = (i + step) % variants, image = images[i];
#endif
#ifdef MELDRT_WORKLOAD_MATRIX
			unsigned profile = variant % ARRAY_SIZE(workload_profiles);
			const struct scheduled_image *next = NULL;
#ifdef MELDRT_TIMED_MATRIX
			const struct workload_profile *work = &workload_profiles[profile];
			uint32_t interval = work->period_ms;
#ifdef MELDRT_MIXED_ARRIVAL_MATRIX
			interval = work->interval_pattern_ms[step % ARRAY_SIZE(work->interval_pattern_ms)];
#elif defined(MELDRT_STREAM_MATRIX)
			if (work->short_interval_ms != 0) {
				unsigned short_gap = work->short_interval_ms;
				interval = step % 2 ? 2 * interval - short_gap : short_gap;
			}
#endif
#ifdef MELDRT_PIPELINED_MATRIX
			if (work->burst_interval_ms != 0) {
				interval = step % 2 ? 2 * interval - work->burst_interval_ms : work->burst_interval_ms;
			}
#endif
#if defined(MELDRT_PIPELINED_MATRIX) || defined(MELDRT_CHECKPOINT_MATRIX) || defined(MELDRT_UART_BURSTS)
			struct scheduled_image successor = {
				.image = images[(step + 1) % inner], .arrival_ms = arrival + interval,
#ifdef MELDRT_CHECKPOINT_MATRIX
#ifdef CONFIG_ARM
				.trace = step + 1 < inner ? &joint_rows[index] : NULL,
#else
				.trace = step + 1 < inner ? &stream_rows[step + 1] : NULL,
#endif
				.position = step + 1,
				.peer_due_us = work->peer_due,
#endif
			};
#ifdef MELDRT_MIXED_DEADLINE_MATRIX
			if (successor.position % 2) {
				successor.peer_due_us = work->relaxed_peer_due;
			}
#endif
			if (step + 1 < inner) {
				next = &successor;
			}
#endif
#endif
			int status = run(job++, policies[variant / ARRAY_SIZE(workload_profiles)], image,
					 workload_profiles[profile].telemetry_bytes != 0, profile, unit, arrival, next);
#ifdef MELDRT_TIMED_MATRIX
			arrival += interval;
#endif
#else
			int status = run(job++, first + variant / 4, image, variant % 2,
					 (variant / 2) % 2, unit, arrival, NULL);
#endif
#ifdef MELDRT_STREAM_MATRIX
			/* The UART updates the owning row until the phase drains. */
#elif defined(CONFIG_ARM)
			joint_rows[index++] = row;
#elif defined(MELDRT_TIMED_MATRIX)
			stream_rows[step] = row;
#else
#ifdef MELDRT_TFLM_DIAGNOSTICS
			vision_flush_diagnostics();
#endif
			emit_row(&row);
#endif
			if (status) {
				return status;
			}
		}
#ifdef MELDRT_STREAM_MATRIX
		if (drain_packets(UINT32_MAX)) {
			return 1;
		}
#endif
#if defined(MELDRT_TIMED_MATRIX) && !defined(CONFIG_ARM)
#ifdef MELDRT_TFLM_DIAGNOSTICS
		vision_flush_diagnostics();
#endif
		for (unsigned j = 0; j < inner; ++j) {
			emit_row(&stream_rows[j]);
		}
#ifdef MELDRT_STREAM_MATRIX
		for (unsigned j = 0; j < frame_order_size; ++j) {
			if (j % 32 == 0) {
				printf("JT ORDER");
			}
			printf(" %u", (unsigned)frame_order[j]);
			if (j % 32 == 31 || j + 1 == frame_order_size) {
				puts("");
			}
		}
		puts("JT FLUSH");
#endif
#endif
	}
	return 0;
}

#ifdef MELDRT_FREERTOS
static void freertos_report(void *arg)
{
	run_report(arg, NULL, NULL);
}

static void freertos_peer(void *arg)
{
	run_peer(arg, NULL, NULL);
}

void app_main(void)
{
	vTaskPrioritySet(NULL, 6);
	esp_log_level_set("*", ESP_LOG_NONE);
	struct k_sem *sems[] = {&report_go, &peer_go, &produced, &sent,
#ifdef MELDRT_CHECKPOINT_MATRIX
			       &carry_done,
#endif
#ifdef MELDRT_PIPELINED_MATRIX
			       &prefix_accepted,
#endif
	};
	for (unsigned i = 0; i < ARRAY_SIZE(sems); ++i) {
		struct k_sem *sem = sems[i];
		sem->handle = xSemaphoreCreateCountingStatic(sem->limit, 0, &sem->storage);
		configASSERT(sem->handle);
	}
	const uart_config_t config = {
		.baud_rate = BAUD, .data_bits = UART_DATA_8_BITS, .parity = UART_PARITY_DISABLE,
		.stop_bits = UART_STOP_BITS_1, .flow_ctrl = UART_HW_FLOWCTRL_DISABLE, .source_clk = UART_SCLK_DEFAULT,
	};
	int status = 1;
	if (!vision_init(2) && uart_param_config(UART_NUM_0, &config) == ESP_OK &&
	    uart_driver_install(UART_NUM_0, 256, 256, 0, NULL, 0) == ESP_OK) {
		K_THREAD_STACK_DEFINE(sender_stack, 3072);
		static StaticTask_t sender_task;
		report.handle = xTaskCreateStatic(freertos_report, "report", sizeof(report_stack),
						  NULL, 8 - HIGH, report_stack, &report.storage);
		peer.handle = xTaskCreateStatic(freertos_peer, "peer", sizeof(peer_stack),
						NULL, 8 - PEER_PRIORITY, peer_stack, &peer.storage);
		uart_worker = xTaskCreateStatic(transmit_freertos, "uart", sizeof(sender_stack),
					       NULL, 7, sender_stack, &sender_task);
		if (report.handle && peer.handle && uart_worker) {
			vTaskDelay(pdMS_TO_TICKS(100));
			status = run_batch(1, MIXED_UNIT);
		}
	}
	puts(status ? "JT FAILED" : "JT DONE");
	fflush(stdout);
}
#elif defined(MELDRT_FREERTOS_F4)
#include "joint_freertos_f4_boot.inc"
#elif defined(MELDRT_RTTHREAD)
#include "joint_rtthread_boot.inc"
#elif defined(MELDRT_THREADX)
#include "joint_threadx_boot.inc"
#else
int main(void)
{
	int status = 1;
	if (device_is_ready(uart) && !vision_init(2) &&
#ifdef MELDRT_STM32_DMA
	    !uart_callback_set(uart, dma_frame_complete, NULL)) {
#else
	    !uart_irq_callback_user_data_set(uart, transmit, NULL)) {
#endif
#ifdef MELDRT_ESP32_TX_IDLE_CLEAR
		unsigned int idle_before;
		unsigned int idle_after = meldrt_uart_tx_clear_idle_padding(uart, &idle_before);
		printf("JT TX IDLE BITS %u %u\n", idle_before, idle_after);
		if (idle_after != 0) {
			puts("JT FAILED");
			return status;
		}
#endif
		k_thread_create(&report, report_stack, K_THREAD_STACK_SIZEOF(report_stack),
				run_report, NULL, NULL, NULL, HIGH, 0, K_NO_WAIT);
		k_thread_create(&peer, peer_stack, K_THREAD_STACK_SIZEOF(peer_stack),
				run_peer, NULL, NULL, NULL, PEER_PRIORITY, 0, K_NO_WAIT);
#ifdef CONFIG_ARM
		status = run_batch(request[1], request[4]);
#else
		k_msleep(100);
		status = run_batch(1, MIXED_UNIT);
#endif
	}
#ifdef CONFIG_ARM
	__asm volatile("dsb; bkpt #0" ::: "memory");
#else
	puts(status ? "JT FAILED" : "JT DONE");
#endif
	return status;
}
#endif
