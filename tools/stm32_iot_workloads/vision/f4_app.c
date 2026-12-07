/* TIM2 releases the same MNIST and UART work on FreeRTOS and RTX5. */
#include <stddef.h>
#include <stdint.h>

#include "frame.h"
#include "model.h"
#include "stm32f407zg_platform.h"
#include "window_kernel.h"

#define REG(a) (*(volatile uint32_t *)(a))
#define TIM(off) REG(0x40000000u + (off))
#define NOW TIM(0x24)
enum { VISION_RELEASE = 4000, MAX_EDGES = 256, VISION_MAGIC = 0x53463431 };

extern char end, _stack_top;
extern uint32_t _bss_begin, _bss_end;
static window_task model_task, control_task, report_task;
static unsigned posted, release_model, observing;

volatile struct {
    uint32_t magic, id, mode, image, reserved;
} request __attribute__((section(".request"), used));
volatile struct {
    uint32_t magic, id, mode, image, status, start, done, label, hash;
    uint32_t allocated, frames, count, dropped, elapsed;
    struct { uint32_t start, done, payload; } reports[REPORTS];
    struct { uint32_t at, role; } switches[MAX_EDGES];
} evidence;

void *_sbrk(ptrdiff_t bytes)
{
    static char *next = &end;
    char *previous = next;
    if (bytes > (&_stack_top - 4096) - next || bytes < &end - next)
        return (void *)-1;
    next += bytes;
    return previous;
}

__attribute__((noreturn)) static void finish(unsigned status)
{
    __asm volatile("cpsid i" ::: "memory");
    TIM(0x0c) = 0;
    evidence.elapsed = NOW;
    evidence.status = status;
    __asm volatile("dsb; bkpt #0" ::: "memory");
    for (;;) {}
}

void fault(void) { finish(90); }
void boot(void);
__attribute__((naked)) void Reset_Handler(void)
{
    __asm volatile("cpsid i\nldr r0, =_stack_top\nmsr msp, r0\nb boot");
}
#if defined(F4_RTX5) || defined(F4_MELDRT)
#define VISION_TICK SysTick_Handler
#else
static void systick(void) { window_tick(); }
#define VISION_TICK systick
#endif
static void timer_irq(void);
typedef void (*vector)(void);
__attribute__((section(".vectors"), used))
static const vector vectors[98] = {
    [0] = (vector)&_stack_top, [1] = Reset_Handler, [2 ... 97] = fault,
    [11] = WINDOW_SVC, [14] = WINDOW_PEND, [15] = VISION_TICK, [16+28] = timer_irq
};

void sample_task_ready(const void *task) { (void)task; }
void sample_task_switch(const void *task)
{
    if (!observing) return;
    unsigned role = task == model_task ? 0 : task == report_task ? 2 : task == control_task ? 4 : 5;
    unsigned i = evidence.count;
    if (i && evidence.switches[i-1].role == role) return;
    if (i >= MAX_EDGES) { ++evidence.dropped; return; }
    evidence.switches[i].at = NOW;
    evidence.switches[i].role = role;
    evidence.count = i+1;
}

static void timer_irq(void)
{
    irq_wake wake = 0;
    TIM(0x10) = ~2u;
    if (release_model) {
        release_model = 0;
        window_signal_isr(model_task, &wake);
    } else {
        if (!window_send_isr(posted, &wake)) finish(93);
        ++posted;
    }
    if (request.mode && posted < REPORTS) TIM(0x34) = (posted+1)*REPORT_PERIOD_US;
    else TIM(0x0c) = 0;
    window_yield_isr(wake);
}

static void classify(void *unused)
{
    (void)unused;
    window_wait();
    struct vision_result result;
    evidence.start = NOW;
    if (vision_run(0, request.image, &result)) finish(92);
    evidence.done = NOW;
    evidence.label = result.label;
    evidence.hash = result.digest;
    for (;;) window_wait();
}

static void transmit(void *unused)
{
    (void)unused;
    unsigned i;
    for (;;) {
        if (!window_receive(&i)) continue;
        char bytes[REPORT_BYTES];
        evidence.reports[i].start = NOW;
        evidence.reports[i].payload = vision_frame(bytes, request.mode, i);
        for (unsigned b = 0; b < sizeof bytes; ++b) iotosbench_f407_uart_putc(bytes[b]);
        while (!(REG(0x40004400) & (1u<<6))) {}
        evidence.reports[i].done = NOW;
        ++evidence.frames;
    }
}

static void control(void *unused)
{
    (void)unused;
    *(volatile uint8_t *)(0xe000e400+28) = 0x60;
    REG(0xe000e280) = 1u<<28;
    REG(0xe000e100) = 1u<<28;
    release_model = 1;
    TIM(0x34) = VISION_RELEASE;
    TIM(0x10) = 0;
    TIM(0x0c) = 2;
    observing = 1;
    TIM(0) = 1;
    sample_task_switch(control_task);
    do {
        window_sleep(10);
        if (NOW > 1500000) finish(94);
    } while (!evidence.done || (request.mode && evidence.frames != REPORTS));
    finish(1);
}

__attribute__((used, noinline, noreturn)) void boot(void)
{
    for (volatile uint32_t *p = &_bss_begin; p < &_bss_end; ++p) *p = 0;
    REG(0xe000ed08) = (uintptr_t)vectors;
    REG(0xe000ed88) |= 15u<<20;
    __asm volatile("dsb; isb" ::: "memory");
    iotosbench_f407_clock_init();
    REG(0x40023840) |= 1u;
    (void)REG(0x40023840);
    TIM(0) = 0; TIM(0x0c) = 0; TIM(0x28) = 83; TIM(0x2c) = UINT32_MAX; TIM(0x14) = 1;
    evidence.magic = request.magic;
    evidence.id = request.id;
    evidence.mode = request.mode;
    evidence.image = request.image;
    if (request.magic != VISION_MAGIC || request.mode > 1 || vision_init(1)) finish(91);
    evidence.allocated = vision_allocated();
    if (request.mode) iotosbench_f407_uart_init();
    finish(window_start(classify, &model_task, control, &control_task,
                        request.mode ? transmit : 0, &report_task));
}
