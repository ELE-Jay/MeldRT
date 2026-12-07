#include "window_kernel.h"
extern void sample_task_switch(const void *);
extern TX_THREAD *_tx_thread_current_ptr;
static TX_THREAD workers[3];
static TX_SEMAPHORE model_ready;
static TX_QUEUE report_queue;
static ULONG queue_storage[8], model_stack[1152], control_stack[256], report_stack[256];
static void (*entries[3])(void *);
static unsigned startup_error;

void _tx_execution_initialize(void) {} /* Collection starts with the hardware timer. */
void _tx_execution_thread_enter(void) { sample_task_switch(_tx_thread_current_ptr); }
void _tx_execution_thread_exit(void) { sample_task_switch(NULL); }
void _tx_execution_isr_enter(void) {}
void _tx_execution_isr_exit(void) {}
void window_signal_isr(window_task task, irq_wake *wake) {
    (void)task; (void)wake; tx_semaphore_put(&model_ready);
}
void window_wait(void) { tx_semaphore_get(&model_ready,TX_WAIT_FOREVER); }
int window_send_isr(unsigned value, irq_wake *wake) {
    ULONG word=value;
    (void)wake;
    return tx_queue_send(&report_queue,&word,TX_NO_WAIT)==TX_SUCCESS;
}
int window_receive(unsigned *value) {
    ULONG word;
    if (tx_queue_receive(&report_queue,&word,TX_WAIT_FOREVER)!=TX_SUCCESS) return 0;
    *value=word;
    return 1;
}
static void start_entry(ULONG index) { entries[index](NULL); }
#ifdef F4_LAYER_TRACE
unsigned window_stack_free(window_task task) {
    if (task!=&workers[0]) return 0;
    unsigned words=0;
    while (words<sizeof(model_stack)/sizeof(*model_stack) && model_stack[words]==TX_STACK_FILL) ++words;
    return words;
}
#endif
void tx_application_define(void *unused) {
    (void)unused;
    if (tx_semaphore_create(&model_ready,"window ready",0)!=TX_SUCCESS) startup_error=98;
    if (entries[2] && (tx_queue_create(&report_queue,"frames",TX_1_ULONG,queue_storage,sizeof queue_storage)!=TX_SUCCESS ||
        tx_thread_create(&workers[2],"report",start_entry,2,report_stack,sizeof report_stack,3,3,TX_NO_TIME_SLICE,TX_AUTO_START)!=TX_SUCCESS))
        startup_error=97;
    if (tx_thread_create(&workers[0],"model",start_entry,0,model_stack,sizeof model_stack,4,4,TX_NO_TIME_SLICE,TX_AUTO_START)!=TX_SUCCESS ||
        tx_thread_create(&workers[1],"control",start_entry,1,control_stack,sizeof control_stack,5,5,TX_NO_TIME_SLICE,TX_AUTO_START)!=TX_SUCCESS)
        startup_error=98;
    if (startup_error) {
        extern void window_start_failed(unsigned);
        window_start_failed(startup_error);
    }
}
int window_start(void (*model)(void *), window_task *model_id, void (*control)(void *),
                 window_task *control_id, void (*report)(void *), window_task *report_id) {
    entries[0]=model; entries[1]=control; entries[2]=report;
    *model_id=&workers[0]; *control_id=&workers[1]; *report_id=report ? &workers[2] : NULL;
    tx_kernel_enter();
    return 99;
}
