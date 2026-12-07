#include "joint_f407_boot.inc"

static TX_THREAD controller;
K_THREAD_STACK_DEFINE(controller_stack, 4096);

static void report_entry(ULONG arg) { run_report(NULL, NULL, NULL); ARG_UNUSED(arg); }
static void peer_entry(ULONG arg) { run_peer(NULL, NULL, NULL); ARG_UNUSED(arg); }
static void control_entry(ULONG arg)
{
	ARG_UNUSED(arg);
	run_batch(request[1], request[4]);
	finish();
}

static void usart2(void) { transmit(uart, NULL); }

void tx_application_define(void *memory)
{
	ARG_UNUSED(memory);
	BUILD_ASSERT(TX_TIMER_TICKS_PER_SECOND == 1000);
	if (vision_init(2) || tx_semaphore_create(&report_go, "report_go", 0) != TX_SUCCESS ||
	    tx_semaphore_create(&peer_go, "peer_go", 0) != TX_SUCCESS ||
	    tx_semaphore_create(&produced, "produced", 0) != TX_SUCCESS ||
	    tx_semaphore_create(&sent, "wire_done", 0) != TX_SUCCESS ||
#ifdef MELDRT_CHECKPOINT_MATRIX
	    tx_semaphore_create(&carry_done, "carry_done", 0) != TX_SUCCESS ||
#endif
#ifdef MELDRT_PIPELINED_MATRIX
	    tx_semaphore_create(&prefix_accepted, "prefix_accepted", 0) != TX_SUCCESS ||
#endif
	    tx_thread_create(&report, "report", report_entry, 0, report_stack, sizeof(report_stack),
			     HIGH, HIGH, TX_NO_TIME_SLICE, TX_AUTO_START) != TX_SUCCESS ||
	    tx_thread_create(&peer, "peer", peer_entry, 0, peer_stack, sizeof(peer_stack),
			     PEER_PRIORITY, PEER_PRIORITY, TX_NO_TIME_SLICE, TX_AUTO_START) != TX_SUCCESS ||
	    tx_thread_create(&controller, "control", control_entry, 0, controller_stack, sizeof(controller_stack),
			     2, 2, TX_NO_TIME_SLICE, TX_AUTO_START) != TX_SUCCESS) {
		finish();
	}
}

void Reset_Handler(void);
extern void __tx_PendSVHandler(void);
extern void __tx_SysTickHandler(void);
__attribute__((section(".vectors"), used))
static const vector vectors[98] = {
	[0] = (vector)&_stack_top, [1] = Reset_Handler, [2 ... 97] = finish,
	[14] = __tx_PendSVHandler, [15] = __tx_SysTickHandler, [16 + 38] = usart2,
};

void Reset_Handler(void)
{
	initialize_board(vectors);
	tx_kernel_enter();
	finish();
}
