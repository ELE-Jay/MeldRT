/* Scheduler services used by the same prerecorded-window workload on both kernels. */
#ifndef WINDOW_KERNEL_H
#define WINDOW_KERNEL_H
#include <stdint.h>

#ifdef F4_ZEPHYR
#include <zephyr/kernel.h>
typedef k_tid_t window_task;
typedef unsigned irq_wake;
typedef unsigned interrupt_state;
#define WINDOW_CLOCK CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC
#define WINDOW_TICK CONFIG_SYS_CLOCK_TICKS_PER_SEC
static inline interrupt_state window_lock(void) { return irq_lock(); }
static inline void window_unlock(interrupt_state key) { irq_unlock(key); }
static inline void window_sleep(unsigned ticks) { k_sleep(K_TICKS(ticks)); }
static inline void window_yield_isr(irq_wake wake) { (void)wake; }
void window_signal_isr(window_task task, irq_wake *wake);
void window_wait(void);
int window_send_isr(unsigned value, irq_wake *wake);
int window_receive(unsigned *value);
unsigned window_stack_free(window_task task);
int window_start(void (*model)(void *), window_task *model_id, void (*control)(void *),
                 window_task *control_id, void (*report)(void *), window_task *report_id);
#elif defined(F4_THREADX)
#include "tx_api.h"
typedef TX_THREAD *window_task;
typedef unsigned irq_wake;
#define WINDOW_CLOCK 168000000u
#define WINDOW_TICK TX_TIMER_TICKS_PER_SECOND
#define WINDOW_SVC __tx_SVCallHandler
#define WINDOW_PEND __tx_PendSVHandler
void WINDOW_SVC(void);
void WINDOW_PEND(void);
void _tx_timer_interrupt(void);
typedef unsigned interrupt_state;
static inline interrupt_state window_lock(void) { return tx_interrupt_control(TX_INT_DISABLE); }
static inline void window_unlock(interrupt_state state) { tx_interrupt_control(state); }
static inline void window_tick(void) { _tx_timer_interrupt(); }
static inline void window_sleep(unsigned ticks) { tx_thread_sleep(ticks); }
static inline void window_yield_isr(irq_wake wake) { (void)wake; } /* Native Cortex-M preemption uses PendSV. */
void window_signal_isr(window_task task, irq_wake *wake);
void window_wait(void);
int window_send_isr(unsigned value, irq_wake *wake);
int window_receive(unsigned *value);
unsigned window_stack_free(window_task task);
int window_start(void (*model)(void *), window_task *model_id, void (*control)(void *),
                 window_task *control_id, void (*report)(void *), window_task *report_id);
#elif defined(F4_RTX5) || defined(F4_MELDRT)
#ifdef F4_RTX5
#include "cmsis_os2.h"
typedef osThreadId_t window_task;
#else
typedef const void *window_task;
uint32_t meldrt_sleep(uint32_t ticks);
#endif
typedef unsigned irq_wake;
typedef unsigned interrupt_state;
#define WINDOW_CLOCK 168000000u
#define WINDOW_TICK 1000u
#define WINDOW_SVC SVC_Handler
#define WINDOW_PEND PendSV_Handler
void SVC_Handler(void);
void PendSV_Handler(void);
void SysTick_Handler(void);
static inline interrupt_state window_lock(void)
{
    unsigned state;
    __asm volatile("mrs %0, primask\ncpsid i" : "=r"(state) :: "memory");
    return state;
}
static inline void window_unlock(interrupt_state state)
{
    __asm volatile("msr primask, %0" :: "r"(state) : "memory");
}
#ifdef F4_RTX5
static inline void window_sleep(unsigned ticks) { osDelay(ticks); }
#else
static inline void window_sleep(unsigned ticks) { meldrt_sleep(ticks); }
#endif
static inline void window_yield_isr(irq_wake wake) { (void)wake; }
void window_signal_isr(window_task task, irq_wake *wake);
void window_wait(void);
int window_send_isr(unsigned value, irq_wake *wake);
int window_receive(unsigned *value);
int window_start(void (*model)(void *), window_task *model_id, void (*control)(void *),
                 window_task *control_id, void (*report)(void *), window_task *report_id);
#elif defined(F4_RTTHREAD)
#include "rtthread.h"
#include "rthw.h"
typedef rt_thread_t window_task;
typedef unsigned irq_wake;
typedef rt_base_t interrupt_state;
#define WINDOW_CLOCK 168000000u
#define WINDOW_TICK RT_TICK_PER_SECOND
#define WINDOW_SVC fault
#define WINDOW_PEND PendSV_Handler
void WINDOW_PEND(void);
static inline interrupt_state window_lock(void) { return rt_hw_interrupt_disable(); }
static inline void window_unlock(interrupt_state level) { rt_hw_interrupt_enable(level); }
static inline void window_tick(void) { rt_tick_increase(); }
static inline void window_sleep(unsigned ticks) { rt_thread_delay(ticks); }
static inline void window_irq_enter(void) { rt_interrupt_enter(); }
static inline void window_irq_leave(void) { rt_interrupt_leave(); }
static inline void window_yield_isr(irq_wake wake) { (void)wake; }
void window_signal_isr(window_task task, irq_wake *wake);
void window_wait(void);
int window_send_isr(unsigned value, irq_wake *wake);
int window_receive(unsigned *value);
int window_start(void (*model)(void *), window_task *model_id, void (*control)(void *),
                 window_task *control_id, void (*report)(void *), window_task *report_id);
#else
#include "FreeRTOS.h"
#include "task.h"
#include "queue.h"
typedef TaskHandle_t window_task;
typedef BaseType_t irq_wake;
typedef unsigned interrupt_state;
#define WINDOW_CLOCK configCPU_CLOCK_HZ
#define WINDOW_TICK configTICK_RATE_HZ
#define WINDOW_SVC vPortSVCHandler
#define WINDOW_PEND xPortPendSVHandler
void WINDOW_SVC(void);
void WINDOW_PEND(void);
void xPortSysTickHandler(void);
static QueueHandle_t window_queue;
static inline interrupt_state window_lock(void) { taskENTER_CRITICAL(); return 0; }
static inline void window_unlock(interrupt_state ignored) { (void)ignored; taskEXIT_CRITICAL(); }
static inline void window_tick(void) { xPortSysTickHandler(); }
static inline void window_sleep(unsigned ticks) { vTaskDelay(ticks); }
static inline void window_signal_isr(window_task task, irq_wake *wake) { vTaskNotifyGiveFromISR(task,wake); }
static inline void window_wait(void) { ulTaskNotifyTake(pdTRUE,portMAX_DELAY); }
static inline int window_send_isr(unsigned value, irq_wake *wake) {
    return xQueueSendFromISR(window_queue,&value,wake)==pdPASS;
}
static inline int window_receive(unsigned *value) { return xQueueReceive(window_queue,value,portMAX_DELAY)==pdPASS; }
#ifdef F4_LAYER_TRACE
static inline unsigned window_stack_free(window_task task) { return uxTaskGetStackHighWaterMark(task); }
#endif
static inline void window_yield_isr(irq_wake wake) { portYIELD_FROM_ISR(wake); }
static inline int window_start(void (*model)(void *), window_task *model_id, void (*control)(void *),
                               window_task *control_id, void (*report)(void *), window_task *report_id) {
    if (report) {
        window_queue=xQueueCreate(8,sizeof(unsigned));
        if (!window_queue || xTaskCreate(report,"report",256,NULL,3,report_id)!=pdPASS) return 97;
    }
    if (xTaskCreate(model,"model",1152,NULL,2,model_id)!=pdPASS ||
        xTaskCreate(control,"control",256,NULL,1,control_id)!=pdPASS) return 98;
    __asm volatile("cpsie i" ::: "memory");
    vTaskStartScheduler();
    return 99;
}
#endif
#endif
