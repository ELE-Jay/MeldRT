/* Native RTX5 wake-up, queue, and thread-priority services. */
#include "window_kernel.h"

uint32_t SystemCoreClock = WINDOW_CLOCK;
static osMessageQueueId_t reports;
static const osThreadAttr_t model_attr = {
    .name = "model", .priority = osPriorityAboveNormal, .stack_size = 4608
};
static const osThreadAttr_t control_attr = {
    .name = "control", .priority = osPriorityNormal, .stack_size = 1024
};
static const osThreadAttr_t report_attr = {
    .name = "report", .priority = osPriorityHigh, .stack_size = 1024
};

void window_signal_isr(window_task task, irq_wake *wake)
{
    (void)wake;
    osThreadFlagsSet(task, 1);
}

void window_wait(void)
{
    osThreadFlagsWait(1, osFlagsWaitAny, osWaitForever);
}

int window_send_isr(unsigned value, irq_wake *wake)
{
    (void)wake;
    return osMessageQueuePut(reports, &value, 0, 0) == osOK;
}

int window_receive(unsigned *value)
{
    return osMessageQueueGet(reports, value, 0, osWaitForever) == osOK;
}

int window_start(void (*model)(void *), window_task *model_id, void (*control)(void *),
                 window_task *control_id, void (*report)(void *), window_task *report_id)
{
    __asm volatile("cpsie i" ::: "memory");
    if (osKernelInitialize() != osOK) return 98;
    if (report) {
        reports = osMessageQueueNew(8, sizeof(unsigned), 0);
        *report_id = osThreadNew(report, 0, &report_attr);
        if (!reports || !*report_id) return 97;
    }
    *model_id = osThreadNew(model, 0, &model_attr);
    *control_id = osThreadNew(control, 0, &control_attr);
    if (!*model_id || !*control_id) return 98;
    osKernelStart();
    return 99;
}
