#include "joint_f407_boot.inc"

static StaticTask_t controller;
static StackType_t controller_stack[1024];

static void report_entry(void *arg) { run_report(arg, NULL, NULL); }
static void peer_entry(void *arg) { run_peer(arg, NULL, NULL); }
static void control_entry(void *arg)
{
	ARG_UNUSED(arg);
	run_batch(request[1], request[4]);
	finish();
}

static void usart2(void) { transmit(uart, NULL); }

void vApplicationGetIdleTaskMemory(StaticTask_t **task, StackType_t **stack, uint32_t *words)
{
	static StaticTask_t idle;
	static StackType_t idle_stack[configMINIMAL_STACK_SIZE];
	*task = &idle;
	*stack = idle_stack;
	*words = ARRAY_SIZE(idle_stack);
}

void Reset_Handler(void);
extern void vPortSVCHandler(void);
extern void xPortPendSVHandler(void);
extern void xPortSysTickHandler(void);
__attribute__((section(".vectors"), used))
static const vector vectors[98] = {
	[0] = (vector)&_stack_top, [1] = Reset_Handler, [2 ... 97] = finish,
	[11] = vPortSVCHandler, [14] = xPortPendSVHandler, [15] = xPortSysTickHandler,
	[16 + 38] = usart2,
};

void Reset_Handler(void)
{
	BUILD_ASSERT(configTICK_RATE_HZ == 1000);
	initialize_board(vectors);
	/* This completion interrupt uses the FreeRTOS FromISR API. */
	*(volatile uint8_t *)(0xe000e400u + 38) = configMAX_SYSCALL_INTERRUPT_PRIORITY;
	struct k_sem *sems[] = { &report_go, &peer_go, &produced, &sent,
#ifdef MELDRT_CHECKPOINT_MATRIX
		&carry_done,
#endif
#ifdef MELDRT_PIPELINED_MATRIX
		&prefix_accepted,
#endif
	};
	for (unsigned int i = 0; i < ARRAY_SIZE(sems); ++i) {
		struct k_sem *sem = sems[i];
		sem->handle = xSemaphoreCreateCountingStatic(sem->limit, 0, &sem->storage);
		if (!sem->handle) {
			finish();
		}
	}
	if (vision_init(2)) {
		finish();
	}
	report.handle = xTaskCreateStatic(report_entry, "report", sizeof(report_stack) / sizeof(StackType_t),
					 NULL, configMAX_PRIORITIES - HIGH,
					 (StackType_t *)report_stack, &report.storage);
	peer.handle = xTaskCreateStatic(peer_entry, "peer", sizeof(peer_stack) / sizeof(StackType_t),
				       NULL, configMAX_PRIORITIES - PEER_PRIORITY,
				       (StackType_t *)peer_stack, &peer.storage);
	if (!report.handle || !peer.handle ||
	    !xTaskCreateStatic(control_entry, "control", ARRAY_SIZE(controller_stack),
			       NULL, configMAX_PRIORITIES - 2, controller_stack, &controller)) {
		finish();
	}
	vTaskStartScheduler();
	finish();
}
