/* Native Zephyr readiness, FIFO and thread switching for the F407 workload. */
#include <errno.h>
#include "window_kernel.h"

extern void irq(void);
extern void sample_task_switch(const void *task);

/* The reused libm uses Newlib's errno symbol. Preserve Zephyr's per-thread errno. */
int *__errno(void) { return &errno; }

static K_SEM_DEFINE(window_model_ready,0,1);
K_MSGQ_DEFINE(window_queue,sizeof(unsigned),8,4);
K_THREAD_STACK_DEFINE(model_stack,4608);
K_THREAD_STACK_DEFINE(tx_stack,1024);
K_THREAD_STACK_DEFINE(control_stack,1024);
static struct k_thread model_thread, tx_thread, control_thread;
typedef void (*worker_fn)(void *);
static worker_fn workers[3];

static void worker(void *entry, void *unused1, void *unused2)
{
    (void)unused1;
    (void)unused2;
    (*(worker_fn *)entry)(NULL);
}

static void timer_isr(const void *unused)
{
    (void)unused;
    irq();
}

void sys_trace_thread_switched_in_user(void) { sample_task_switch(k_current_get()); }
void window_signal_isr(window_task task, irq_wake *wake)
{
    (void)task;
    (void)wake;
    k_sem_give(&window_model_ready);
}
void window_wait(void) { (void)k_sem_take(&window_model_ready,K_FOREVER); }
int window_send_isr(unsigned value, irq_wake *wake)
{
    (void)wake;
    return k_msgq_put(&window_queue,&value,K_NO_WAIT)==0;
}
int window_receive(unsigned *value) { return k_msgq_get(&window_queue,value,K_FOREVER)==0; }

int window_start(void (*model)(void *), window_task *model_id, void (*control)(void *),
                 window_task *control_id, void (*report)(void *), window_task *report_id)
{
    IRQ_CONNECT(28,4,timer_isr,NULL,0);
    workers[0]=model;
    workers[1]=report;
    workers[2]=control;
    if (report) {
        *report_id=k_thread_create(&tx_thread,tx_stack,K_THREAD_STACK_SIZEOF(tx_stack),
                                   worker,&workers[1],NULL,NULL,1,0,K_NO_WAIT);
    }
    *model_id=k_thread_create(&model_thread,model_stack,K_THREAD_STACK_SIZEOF(model_stack),
                              worker,&workers[0],NULL,NULL,2,0,K_NO_WAIT);
    *control_id=k_thread_create(&control_thread,control_stack,K_THREAD_STACK_SIZEOF(control_stack),
                                worker,&workers[2],NULL,NULL,3,0,K_NO_WAIT);
    k_sleep(K_FOREVER);
    return 99;
}
