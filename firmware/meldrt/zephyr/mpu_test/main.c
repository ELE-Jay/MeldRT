/* MPU positive and negative controls on a native MeldRT/Zephyr kernel. */
#include <errno.h>
#include <zephyr/app_memory/mem_domain.h>
#include <zephyr/device.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#include <zephyr/meldrt.h>
#ifdef CONFIG_MELDRT_JOINT_SCHED
#include <zephyr/meldrt_joint.h>
#endif
#include <zephyr/sys/sys_io.h>
#ifdef MELDRT_PROTECTED_MODEL
#include <zephyr/app_memory/app_memdomain.h>
#include "mixed_inputs.h"
#include "model.h"

K_APPMEM_PARTITION_DEFINE(vision_partition);
static uint8_t model_heap[24576] K_APP_BMEM(vision_partition) __aligned(8);
static size_t allocated;

/* Initialization is privileged. The resulting graph and buffers belong to the model domain. */
void *vision_mpu_alloc(size_t size)
{
	size_t offset = ROUND_UP(allocated, 8);
	if (offset > sizeof(model_heap) || size > sizeof(model_heap) - offset) {
		return NULL;
	}
	allocated = offset + size;
	return model_heap + offset;
}

void vision_mpu_free(void *memory)
{
	/* The one initialized model owns the heap for the lifetime of this image. */
	ARG_UNUSED(memory);
}
#endif

#define MAGIC 0x4d505534u
#define PEER_VALUE 0x51afe016u

volatile uint32_t request[5] __attribute__((section(".noinit"), used));
volatile uint32_t evidence[16] __attribute__((section(".noinit"), used));
static volatile uint32_t report_arena[32] __aligned(128);
static volatile uint32_t peer_arena[32] __aligned(128);
K_MEM_PARTITION_DEFINE(report_partition, (void *)report_arena, sizeof(report_arena),
                       K_MEM_PARTITION_P_RW_U_RW);
K_MEM_PARTITION_DEFINE(peer_partition, (void *)peer_arena, sizeof(peer_arena),
                       K_MEM_PARTITION_P_RW_U_RW);

static struct k_mem_domain report_domain, peer_domain;
static struct k_thread positive, peer, memory_fault, object_fault, uart_worker;
K_THREAD_STACK_DEFINE(positive_stack, 1024);
K_THREAD_STACK_DEFINE(peer_stack, 1024);
K_THREAD_STACK_DEFINE(memory_stack, 1024);
K_THREAD_STACK_DEFINE(object_stack, 1024);
K_THREAD_STACK_DEFINE(uart_stack, 1024);
K_SEM_DEFINE(allowed, 0, 1);
K_SEM_DEFINE(forbidden, 0, 1);
static const struct device *const uart = DEVICE_DT_GET(DT_NODELABEL(usart2));

static int publish(uint32_t epoch, uint32_t branch)
{
#ifdef CONFIG_MELDRT_JOINT_SCHED
	return k_meldrt_joint_stage(epoch, branch);
#else
	return k_meldrt_publish(epoch, branch);
#endif
}

static int admit(uint32_t id)
{
#ifdef CONFIG_MELDRT_JOINT_SCHED
	struct meldrt_joint_plan plan = {700000, {10000, 1000}, {{1000, 1000}, {10000, 1000}}, {0, 0}};
	if (meldrt_joint_admit(&positive, &peer, id, &plan, &plan, 0, 1000, true) != -EPERM) {
		return -EINVAL;
	}
	return meldrt_joint_admit(&positive, &peer, id, &plan, &plan, 0, 1000, false);
#else
	struct meldrt_window plan = { id, k_cycle_get_32(), 700000, 1, 700000, 1, 100, 100 };
	return meldrt_prepare_window(&positive, &peer, &plan);
#endif
}

static void exercise(void *selector, void *job, void *unused)
{
	ARG_UNUSED(unused);
	uint32_t id = (uintptr_t)job;

	switch ((uintptr_t)selector) {
	case 0: {
		uint32_t branch = 0;
#ifdef MELDRT_PROTECTED_MODEL
		struct vision_result output;
		if (vision_run(0, MIXED_TAIL_IMAGE, &output)) {
			return;
		}
		report_arena[7] = output.digest;
		branch = output.margin < MIXED_MARGIN;
#endif
		report_arena[0] = k_is_user_context();
		report_arena[1] = publish(id + 1, 0) == -EINVAL;
		report_arena[2] = publish(id, 2) == -EINVAL;
		report_arena[3] = publish(id, branch) == 0;
		report_arena[4] = publish(id, branch) == -EALREADY;
#ifdef CONFIG_MELDRT_JOINT_SCHED
		report_arena[8] = k_meldrt_joint_begin(id) == 0 &&
				  k_meldrt_joint_begin(id) == -EALREADY;
		struct meldrt_joint_frame_set frames = {.ready = 1, .due_us = {10000}};
		report_arena[13] = meldrt_joint_pick_frame(id, 4, NULL) == -EPERM &&
				   meldrt_joint_serial_update(id, 0, NULL) == -EPERM &&
				   meldrt_joint_serial_queue(id, 0, 1000, NULL) == -EPERM &&
				   meldrt_joint_serial_expect(id, 1000) == -EPERM &&
				   meldrt_joint_enable_reservation(id, 1000) == -EPERM &&
				   meldrt_joint_arrival_lag(id, 1000) == -EPERM &&
				   meldrt_joint_observe_prefix(id, 1000) == -EPERM &&
				   meldrt_joint_enable_early_peer(id, 1000) == -EPERM &&
				   meldrt_joint_enable_branch_lookahead(id, 1000) == -EPERM &&
				   meldrt_joint_background_window(id, 1000) == 0 &&
				   meldrt_joint_commit_early_peer(id) == -EPERM &&
				   meldrt_joint_resume_report_prefix(id, 120000, 53000) == -EPERM &&
				   meldrt_joint_pick_stream_frame(frames) == -EPERM &&
				   meldrt_joint_pick_feasible_stream_frame(frames, (struct meldrt_joint_wire_costs){0}) == -EPERM &&
				   meldrt_joint_pick_slack_stream_frame(frames, (struct meldrt_joint_wire_costs){0}, 0, 10000) == -EPERM &&
				   meldrt_joint_pick_record_stream_frame(frames, (struct meldrt_joint_wire_costs){0}, 10000) == -EPERM &&
				   meldrt_joint_grant_successor(id, (struct meldrt_joint_checkpoint){0}) == -EPERM &&
				   meldrt_joint_grant_released_successor(id, (struct meldrt_joint_checkpoint){0}, true) == -EPERM &&
				   meldrt_joint_reserve_successor(id, (struct meldrt_joint_checkpoint){0}, 1000) == -EPERM &&
				   meldrt_joint_previous_frame_delay(id, 100, 10000, 300) == 0 &&
				   meldrt_joint_commit_successor(id, id + 1) == -EPERM;
#endif
		k_sem_give(&allowed);
#ifdef CONFIG_MELDRT_JOINT_SCHED
		report_arena[10] = k_thread_priority_get(k_current_get()) == MELDRT_REPORT_PRIORITY;
		report_arena[11] = 2;
		k_thread_priority_set(k_current_get(), MELDRT_DEFERRED_PRIORITY);
		report_arena[11] = 1;
#endif
		break;
	}
	case 1:
#ifdef CONFIG_MELDRT_JOINT_SCHED
		peer_arena[1] = k_is_user_context() && k_meldrt_joint_begin(id) == -EINVAL;
#else
		peer_arena[1] = k_is_user_context() && publish(id, 0) == -EPERM;
#endif
		break;
	case 2:
		report_arena[5] = 2;
		peer_arena[0] = 0;
		report_arena[5] = 1;
		break;
	case 3:
#ifdef CONFIG_MELDRT_JOINT_SCHED
		report_arena[9] = publish(id, 0) == -EPERM && k_meldrt_joint_begin(id) == -EPERM;
#endif
		report_arena[6] = 2;
		k_sem_give(&forbidden);
		report_arena[6] = 1;
		break;
	}
}

void k_sys_fatal_error_handler(unsigned int reason, const struct arch_esf *esf)
{
	ARG_UNUSED(esf);
#ifdef CONFIG_MELDRT_JOINT_SCHED
	if (k_current_get() == &positive && reason == K_ERR_KERNEL_OOPS && report_arena[11] == 2) {
		report_arena[12] = 1;
		return;
	}
#endif
	if (k_current_get() == &memory_fault && reason != K_ERR_KERNEL_PANIC &&
	    reason != K_ERR_KERNEL_OOPS && reason != K_ERR_STACK_CHK_FAIL) {
		evidence[8] = reason + 1;
	} else if (k_current_get() == &object_fault && reason == K_ERR_KERNEL_OOPS) {
		evidence[9] = reason + 1;
	} else {
		evidence[11] = k_current_get() == &peer ? 1 : k_current_get() == &positive ? 2 : 0;
		evidence[12] = esf ? esf->basic.lr : 0;
		evidence[13] = esf ? esf->basic.pc : 0;
		evidence[14] = reason + 1;
		k_fatal_halt(reason);
	}
}

static void transmit_after_faults(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	uint32_t start = k_cycle_get_32();
	const char text[] = "MPU CONTINUE\n";
	for (unsigned i = 0; i < sizeof(text) - 1; ++i) {
		uart_poll_out(uart, text[i]);
	}
	while (uart_irq_tx_complete(uart) == 0 &&
	       k_cyc_to_us_floor32(k_cycle_get_32() - start) < 20000) {
		/* Confirm the last byte completed on the hardware. */
	}
	evidence[13] = uart_irq_tx_complete(uart) == 1;
}

int main(void)
{
	const uint32_t id = request[1];
	for (unsigned i = 0; i < ARRAY_SIZE(evidence); ++i) {
		evidence[i] = 0;
	}
	evidence[0] = MAGIC;
	evidence[1] = id;
	evidence[2] = sys_read32(0xe000ed94); /* MPU_CTRL */
	struct k_mem_partition *report_parts[] = { &report_partition,
#ifdef MELDRT_PROTECTED_MODEL
		&vision_partition,
#endif
	};
	struct k_mem_partition *peer_parts[] = { &peer_partition };
	peer_arena[0] = PEER_VALUE;
	if (device_is_ready(uart) && !k_mem_domain_init(&report_domain, ARRAY_SIZE(report_parts), report_parts) &&
	    !k_mem_domain_init(&peer_domain, 1, peer_parts)) {
		k_thread_create(&positive, positive_stack, K_THREAD_STACK_SIZEOF(positive_stack),
				exercise, (void *)0, (void *)(uintptr_t)id, NULL,
				MELDRT_REPORT_PRIORITY, K_USER, K_FOREVER);
		k_thread_create(&peer, peer_stack, K_THREAD_STACK_SIZEOF(peer_stack),
				exercise, (void *)1, (void *)(uintptr_t)id, NULL,
				MELDRT_PEER_PRIORITY, K_USER, K_FOREVER);
		k_thread_create(&memory_fault, memory_stack, K_THREAD_STACK_SIZEOF(memory_stack),
				exercise, (void *)2, NULL, NULL, 3, K_USER, K_FOREVER);
		k_thread_create(&object_fault, object_stack, K_THREAD_STACK_SIZEOF(object_stack),
				exercise, (void *)3, (void *)(uintptr_t)id, NULL, 3, K_USER, K_FOREVER);
#ifdef MELDRT_PROTECTED_MODEL
		if (vision_init(1)) {
			evidence[14] = 1;
			__asm volatile("bkpt #0");
			return 1;
		}
#endif
		if (!k_mem_domain_add_thread(&report_domain, &positive) &&
		    !k_mem_domain_add_thread(&peer_domain, &peer) &&
		    !k_mem_domain_add_thread(&report_domain, &memory_fault) &&
		    !k_mem_domain_add_thread(&report_domain, &object_fault) &&
		    !admit(id)) {
			k_object_access_grant(&allowed, &positive);
#ifdef CONFIG_MELDRT_JOINT_SCHED
			k_object_access_grant(&positive, &positive);
#endif
			struct k_thread *controls[] = { &peer, &positive, &memory_fault, &object_fault };
			for (unsigned i = 0; i < ARRAY_SIZE(controls); ++i) {
				k_thread_start(controls[i]);
				if (!k_thread_join(controls[i], K_SECONDS(1))) {
					evidence[3] |= BIT(i);
				}
			}
			for (unsigned i = 0; i < 5; ++i) {
				evidence[4] |= report_arena[i] << i;
			}
#ifdef CONFIG_MELDRT_JOINT_SCHED
			evidence[4] |= (report_arena[8] << 5) | (report_arena[9] << 6);
			struct meldrt_joint_frame_set frames = {
				.ready = BIT(0) | BIT(4), .due_us = {[0] = 40000, [4] = 10000},
			};
			struct meldrt_joint_wire_costs costs = {
				.now_us = 5000, .remaining_us = {[0] = 30000, [4] = 6000},
			};
			evidence[4] |= (meldrt_joint_pick_frame(id, 4, NULL) == 2 &&
					meldrt_joint_pick_frame(id, 1, NULL) == -EINVAL &&
					meldrt_joint_pick_stream_frame(frames) == 4 &&
					meldrt_joint_pick_feasible_stream_frame(frames, costs) == 0) << 11;
			evidence[4] |= (meldrt_joint_finish(id) == 0) << 7;
			evidence[4] |= (report_arena[10] << 8) | ((report_arena[11] == 2 && report_arena[12] == 1) << 9);
			evidence[4] |= report_arena[13] << 10;
#endif
			evidence[5] = peer_arena[1];
			evidence[6] = k_sem_count_get(&allowed);
			evidence[7] = peer_arena[0];
			evidence[10] = (report_arena[5] << 4) | report_arena[6];
			evidence[11] = k_sem_count_get(&forbidden);
			k_thread_create(&uart_worker, uart_stack, K_THREAD_STACK_SIZEOF(uart_stack),
					transmit_after_faults, NULL, NULL, NULL, 1, 0, K_NO_WAIT);
			evidence[12] = k_thread_join(&uart_worker, K_MSEC(100)) == 0;
#ifdef MELDRT_PROTECTED_MODEL
			evidence[14] = report_arena[7];
#endif
		}
	}
	evidence[15] = MAGIC;
	__asm volatile("dsb; bkpt #0" ::: "memory");
	return 0;
}
