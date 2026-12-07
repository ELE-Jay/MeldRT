/* Bind the existing STM32 benchmark to MeldRT's native kernel services. */
#include <stddef.h>
#include <stdint.h>
#include "window_kernel.h"

const void *meldrt_spawn(void (*task)(void *), uint32_t priority, size_t stack_bytes);
_Noreturn void meldrt_start(void);
uint32_t meldrt_take(void);
uint32_t meldrt_give(void);
uint32_t meldrt_send(uint32_t value);
uint32_t meldrt_receive(void);
void fault(void);

#ifdef F4_UART_IRQ
uint32_t meldrt_notify_task(const void *task);
uint32_t meldrt_wait_notification(void);
#endif

void window_signal_isr(window_task task, irq_wake *wake)
{
    (void)wake;
#ifdef F4_UART_IRQ
    if (!meldrt_notify_task(task)) fault();
#else
    (void)task;
    if (!meldrt_give()) fault();
#endif
}

void window_wait(void)
{
#ifdef F4_UART_IRQ
    if (!meldrt_wait_notification()) fault();
#else
    if (!meldrt_take()) fault();
#endif
}

int window_send_isr(unsigned value, irq_wake *wake)
{
    (void)wake;
    return meldrt_send(value) != 0;
}

int window_receive(unsigned *value)
{
    *value = meldrt_receive();
    return 1;
}

int window_start(void (*model)(void *), window_task *model_id, void (*control)(void *),
                 window_task *control_id, void (*report)(void *), window_task *report_id)
{
    *model_id = meldrt_spawn(model, 4, 4608);
    *control_id = meldrt_spawn(control, 5, 1024);
    if (!*model_id || !*control_id) return 98;
    if (report) {
        *report_id = meldrt_spawn(report, 3, 1024);
        if (!*report_id) return 97;
    }
    meldrt_start();
}
