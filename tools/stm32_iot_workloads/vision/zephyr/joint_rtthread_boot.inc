/* Included by joint.c for the standalone XIP RT-Thread deployment. */
#include "joint_f407_boot.inc"
static struct rt_thread controller;
K_THREAD_STACK_DEFINE(controller_stack, 4096);

static void report_entry(void *arg) { run_report(arg, NULL, NULL); }
static void peer_entry(void *arg) { run_peer(arg, NULL, NULL); }
static void control_entry(void *arg)
{
	ARG_UNUSED(arg);
	run_batch(request[1], request[4]);
	finish();
}

static void systick(void)
{
	rt_interrupt_enter();
	rt_tick_increase();
	rt_interrupt_leave();
}

static void usart2(void)
{
	rt_interrupt_enter();
	transmit(uart, NULL);
	rt_interrupt_leave();
}

void Reset_Handler(void);
extern void PendSV_Handler(void);
__attribute__((section(".vectors"), used))
static const vector vectors[98] = {
	[0] = (vector)&_stack_top, [1] = Reset_Handler, [2 ... 97] = finish,
	[14] = PendSV_Handler, [15] = systick, [16 + 38] = usart2,
};

void Reset_Handler(void)
{
	initialize_board(vectors);
	BUILD_ASSERT(RT_TICK_PER_SECOND == 1000);

	rt_system_timer_init();
	rt_system_scheduler_init();
	if (vision_init(2) ||
	    rt_sem_init(&report_go, "report_go", 0, RT_IPC_FLAG_PRIO) != RT_EOK ||
	    rt_sem_init(&peer_go, "peer_go", 0, RT_IPC_FLAG_PRIO) != RT_EOK ||
	    rt_sem_init(&produced, "produced", 0, RT_IPC_FLAG_PRIO) != RT_EOK ||
	    rt_sem_init(&sent, "wire_done", 0, RT_IPC_FLAG_PRIO) != RT_EOK ||
#ifdef MELDRT_CHECKPOINT_MATRIX
	    rt_sem_init(&carry_done, "carry_done", 0, RT_IPC_FLAG_PRIO) != RT_EOK ||
#endif
#ifdef MELDRT_PIPELINED_MATRIX
	    rt_sem_init(&prefix_accepted, "prefix_accepted", 0, RT_IPC_FLAG_PRIO) != RT_EOK ||
#endif
	    rt_thread_init(&report, "report", report_entry, NULL, report_stack, sizeof(report_stack), HIGH, 1) ||
	    rt_thread_init(&peer, "peer", peer_entry, NULL, peer_stack, sizeof(peer_stack), PEER_PRIORITY, 1) ||
	    rt_thread_init(&controller, "control", control_entry, NULL, controller_stack,
			   sizeof(controller_stack), 2, 1) ||
	    rt_thread_startup(&report) || rt_thread_startup(&peer) || rt_thread_startup(&controller)) {
		finish();
	}
	rt_thread_idle_init();
	rt_thread_defunct_init();
	REG32(0xe000e014u) = 168000 - 1;
	REG32(0xe000e018u) = 0;
	REG32(0xe000e010u) = 7;
	rt_system_scheduler_start();
	finish();
}
