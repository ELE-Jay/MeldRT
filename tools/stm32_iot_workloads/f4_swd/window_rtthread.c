/* RT-Thread's native single-core scheduler, semaphore and copying queue. */
#include "window_kernel.h"

void sample_task_switch(const void *task);

static struct rt_thread model_thread, control_thread, report_thread;
static struct rt_semaphore model_ready;
static struct rt_messagequeue reports;
static _Alignas(8) uint32_t model_stack[1152], control_stack[256], report_stack[256];
static _Alignas(RT_ALIGN_SIZE) unsigned char report_pool[RT_MQ_BUF_SIZE(sizeof(unsigned), 8)];

/* PendSV calls this at the actual context-load site, while interrupts are masked. */
void sample_rtthread_switch(void)
{
    sample_task_switch(rt_thread_self());
}

void window_signal_isr(window_task task, irq_wake *wake)
{
    (void)task;
    (void)wake;
    rt_sem_release(&model_ready);
}

void window_wait(void)
{
    rt_sem_take(&model_ready, RT_WAITING_FOREVER);
}

int window_send_isr(unsigned value, irq_wake *wake)
{
    (void)wake;
    return rt_mq_send(&reports, &value, sizeof value)==RT_EOK;
}

int window_receive(unsigned *value)
{
    return rt_mq_recv(&reports, value, sizeof *value, RT_WAITING_FOREVER)==sizeof *value;
}

int window_start(void (*model)(void *), window_task *model_id, void (*control)(void *),
                 window_task *control_id, void (*report)(void *), window_task *report_id)
{
    rt_system_timer_init();
    rt_system_scheduler_init();
    if (rt_sem_init(&model_ready, "ready", 0, RT_IPC_FLAG_PRIO)!=RT_EOK ||
        rt_thread_init(&model_thread, "model", model, RT_NULL, model_stack, sizeof model_stack, 4, 1)!=RT_EOK ||
        rt_thread_init(&control_thread, "control", control, RT_NULL, control_stack, sizeof control_stack, 5, 1)!=RT_EOK)
        return 98;
    if (report && (rt_mq_init(&reports, "frames", report_pool, sizeof(unsigned), sizeof report_pool,
                              RT_IPC_FLAG_FIFO)!=RT_EOK ||
                   rt_thread_init(&report_thread, "report", report, RT_NULL,
                                  report_stack, sizeof report_stack, 3, 1)!=RT_EOK))
        return 97;
    *model_id=&model_thread;
    *control_id=&control_thread;
    *report_id=report ? &report_thread : RT_NULL;
    if (rt_thread_startup(&model_thread)!=RT_EOK || rt_thread_startup(&control_thread)!=RT_EOK ||
        (report && rt_thread_startup(&report_thread)!=RT_EOK))
        return 98;
    rt_thread_idle_init();
    rt_thread_defunct_init();
    /* SysTick priority and PendSV priority are set by the native context port. */
    volatile uint32_t *systick=(volatile uint32_t *)0xe000e010u;
    systick[1]=WINDOW_CLOCK/WINDOW_TICK-1u;
    systick[2]=0;
    systick[0]=7;
    rt_system_scheduler_start();
    return 99;
}
