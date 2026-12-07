/* STM32F405/407 FreeRTOS workloads. SWD reads the evidence only after the run. */
#include <stdint.h>
#include "FreeRTOS.h"
#include "task.h"
#include "queue.h"
#include "stm32f407zg_platform.h"
#ifdef F4_MODEL_REPLAY
#include "model_replay.h"
#endif

#define REG(a) (*(volatile uint32_t *)(a))
#define TIM_REG(offset) REG(0x40000000u + (offset))
#define TIMER_NOW TIM_REG(0x24)
#define TIMER_IEN TIM_REG(0x0c)
#define TIMER_STATUS TIM_REG(0x10)
#define CYCCNT REG(0xe0001004u)
enum { HORIZON = 5000000, SENSE_PERIOD = 50000, TX_PERIOD = 20000, LONG_PERIOD = 250000,
       NSAMPLE = HORIZON / SENSE_PERIOD, NTX = HORIZON / TX_PERIOD, NLONG = HORIZON / LONG_PERIOD,
       CAL_WORK = 32768, MAGIC = 0x53463431 };
enum mode { ADC_ONLY = 1, FIFO_MODE, PRIORITY_MODE };
enum kind { TX, LONG, SAMPLE, KIND_COUNT };
struct request { uint32_t magic, id, mode, ms, reference_cycles; };
volatile struct request request __attribute__((section(".request"), used));
struct sample { uint32_t irq, exit, ready, switched, done, adc[4], mean; };
struct transmission { uint32_t start, done, digest; };
struct computation { uint32_t start, done; };
struct result {
    uint32_t magic, version, id, mode, ms, local_cal, ref_cal, iterations;
    uint32_t device_id, cpuid, clock_hz, tick_hz, posted[KIND_COUNT], finished[KIND_COUNT];
    uint32_t end_us, status, cfsr, hfsr, flash_kib, uart_brr, timer_psc, adc_ccr, rcc_cfgr, cal[5];
    struct sample samples[NSAMPLE];
    struct transmission tx[NTX];
    struct computation work[NLONG];
#ifdef F4_MODEL_REPLAY
    struct model_record models[NLONG];
#endif
};
volatile struct result evidence;
struct job { uint32_t kind, seq; };
static QueueHandle_t short_q, long_q;
static TaskHandle_t sample_worker;
static volatile uint32_t waking, dispatch_pending;
static uint32_t sink = 1234567;

static int samples_enabled(void)
{
#ifdef F4_MODEL_REPLAY
    if (request.mode == ADC_WITH_ASC) return 1;
#endif
    return request.mode == ADC_ONLY;
}
static int sends_enabled(void)
{
#ifdef F4_MODEL_REPLAY
    if (request.mode == TX_WITH_ASC || request.mode == TX_WITH_HAR) return 1;
#endif
    return request.mode == FIFO_MODE || request.mode == PRIORITY_MODE;
}
static int separate_workers(void)
{
#ifdef F4_MODEL_REPLAY
    if (request.mode >= ADC_WITH_ASC) return 1;
#endif
    return request.mode == PRIORITY_MODE;
}

__attribute__((noreturn, noinline)) static void finish(uint32_t status)
{
    __asm volatile("cpsid i" ::: "memory");
    TIMER_IEN = 0;
    evidence.cfsr = REG(0xe000ed28);
    evidence.hfsr = REG(0xe000ed2c);
    evidence.status = status;
    __asm volatile("dsb; bkpt #0" ::: "memory");
    for (;;) {}
}

void fault(void) { finish(90); }
extern uint32_t _stack_top, _bss_begin, _bss_end;
void Reset_Handler(void);
void vPortSVCHandler(void);
void xPortPendSVHandler(void);
void xPortSysTickHandler(void);
void timer_irq(void);
typedef void (*vector)(void);
__attribute__((section(".vectors"), used))
static const vector vectors[16 + 82] = {
    [0] = (vector)&_stack_top, [1] = Reset_Handler, [2 ... 97] = fault,
    [11] = vPortSVCHandler, [14] = xPortPendSVHandler, [15] = xPortSysTickHandler,
    [16 + 28] = timer_irq
};
__attribute__((naked)) void Reset_Handler(void)
{
    __asm volatile("cpsid i\nldr r0, =_stack_top\nmsr msp, r0\nb boot");
}

static void timer_init(void)
{
    REG(0x40023840) |= 1u; /* RCC_APB1ENR.TIM2EN */
    (void)REG(0x40023840);
    TIM_REG(0x00) = 0;
    TIMER_IEN = 0;
    TIM_REG(0x28) = 83; /* APB1 timer clock at 84 MHz. */
    TIM_REG(0x2c) = UINT32_MAX;
    TIM_REG(0x14) = 1;
    TIMER_STATUS = 0;
    TIM_REG(0x00) = 1;
}

static void adc_init(void)
{
    REG(0x40023844) |= 1u << 8;  /* RCC_APB2ENR.ADC1EN */
    (void)REG(0x40023844);
    REG(0x40012304) = (1u << 23) | (1u << 16); /* Internal reference; PCLK2 / 4. */
    REG(0x4001200c) = 7u << 21;                /* Channel 17: 480 sample cycles. */
    REG(0x4001202c) = 0;
    REG(0x40012034) = 17;
    REG(0x40012008) = 1;
    uint32_t start = TIMER_NOW;
    while (TIMER_NOW - start < 50u) {}
}

static uint32_t adc_read(void)
{
    REG(0x40012008) |= 1u << 30;
    uint32_t start = TIMER_NOW;
    while (!(REG(0x40012000) & (1u << 1)))
        if (TIMER_NOW - start > 1000u) finish(91);
    return REG(0x4001204c);
}

void sample_task_ready(const void *task)
{
    if (waking && task == sample_worker) {
        evidence.samples[waking - 1].ready = TIMER_NOW;
        dispatch_pending = waking;
    }
}
void sample_task_switch(const void *task)
{
    if (dispatch_pending && task == sample_worker) {
        evidence.samples[dispatch_pending - 1].switched = TIMER_NOW;
        dispatch_pending = 0;
    }
}

static uint32_t release(volatile uint32_t *compare, uint32_t flag, enum kind kind,
                        uint32_t period, uint32_t entry, BaseType_t *reschedule)
{
    uint32_t at = *compare;
    uint32_t next = at + ((TIMER_NOW - at) / period + 1u) * period;
    if (next > HORIZON) TIMER_IEN &= ~flag;
    else *compare = next;
    struct job j = {kind, at / period - 1u};
    if (kind == SAMPLE) {
        evidence.samples[j.seq].irq = entry;
        waking = j.seq + 1;
    }
    if (xQueueSendFromISR(kind == LONG ? long_q : short_q, &j, reschedule) == pdPASS)
        ++evidence.posted[kind];
    waking = 0;
    return j.seq;
}

void timer_irq(void)
{
    uint32_t entry = TIMER_NOW;
    uint32_t active = TIMER_STATUS & TIMER_IEN;
    TIMER_STATUS = ~active;
    BaseType_t reschedule = pdFALSE;
    uint32_t seq = NSAMPLE;
    if (active & 2u) {
        if (samples_enabled())
            seq = release(&TIM_REG(0x34), 2u, SAMPLE, SENSE_PERIOD, entry, &reschedule);
        else release(&TIM_REG(0x34), 2u, TX, TX_PERIOD, entry, &reschedule);
    }
    if (active & 4u)
        release(&TIM_REG(0x38), 4u, LONG, LONG_PERIOD, entry, &reschedule);
    if (seq < NSAMPLE) evidence.samples[seq].exit = TIMER_NOW;
    portYIELD_FROM_ISR(reschedule);
}

__attribute__((noinline)) static void compute(uint32_t iterations)
{
    uint32_t value = sink;
    for (uint32_t i = 0; i < iterations; ++i) {
        value = value * 1664525u + 1013904223u;
        __asm volatile("" : "+r"(value));
    }
    sink = value;
}

static void calibrate(void)
{
    REG(0xe000edfc) |= 1u << 24;
    REG(0xe0001000) |= 1u;
    uint32_t sorted[5];
    for (unsigned i = 0; i < 5; ++i) {
        uint32_t start = CYCCNT;
        compute(CAL_WORK);
        uint32_t dt = CYCCNT - start;
        evidence.cal[i] = dt;
        unsigned pos = i;
        while (pos && sorted[pos - 1] > dt) { sorted[pos] = sorted[pos - 1]; --pos; }
        sorted[pos] = dt;
    }
    evidence.local_cal = sorted[2];
    evidence.ref_cal = request.reference_cycles ? request.reference_cycles : sorted[2];
    if (evidence.ref_cal < CAL_WORK || evidence.ref_cal > 100u * CAL_WORK) finish(92);
    uint64_t cycles = (uint64_t)request.ms * (IOTOSBENCH_F407_SYSCLK_HZ / 1000u);
    evidence.iterations = (cycles * CAL_WORK + evidence.ref_cal / 2u) / evidence.ref_cal;
}

static void worker(void *q)
{
    struct job j;
    for (;;) {
        if (xQueueReceive(q, &j, portMAX_DELAY) != pdPASS) continue;
        if (j.kind == SAMPLE) {
            volatile struct sample *s = &evidence.samples[j.seq];
            uint32_t sum = 0;
            for (unsigned i = 0; i < 4; ++i) { s->adc[i] = adc_read(); sum += s->adc[i]; }
            s->mean = sum / 4u;
            s->done = TIMER_NOW;
        } else if (j.kind == TX) {
            volatile struct transmission *f = &evidence.tx[j.seq];
            uint32_t frame[4] = {0x31465053, j.seq, (j.seq + 1) * TX_PERIOD, 2166136261u};
            uint8_t *bytes = (uint8_t *)frame;
            f->start = TIMER_NOW;
            for (unsigned i = 0; i < 12; ++i) frame[3] = (frame[3] ^ bytes[i]) * 16777619u;
            for (unsigned i = 0; i < sizeof(frame); ++i) iotosbench_f407_uart_putc((char)bytes[i]);
            while (!(REG(0x40004400) & (1u << 6))) {} /* USART2_SR.TC, last stop bit sent. */
            f->done = TIMER_NOW;
            f->digest = frame[3];
        } else {
            evidence.work[j.seq].start = TIMER_NOW;
#ifdef F4_MODEL_REPLAY
            if (request.mode >= HAR_ONLY)
                replay_models(request.mode, j.seq, &evidence.models[j.seq]);
            else
#endif
                compute(evidence.iterations);
            evidence.work[j.seq].done = TIMER_NOW;
        }
        ++evidence.finished[j.kind];
    }
}

static void controller(void *unused)
{
    (void)unused;
    TIM_REG(0x00) = 0;
    TIMER_NOW = 0;
    TIM_REG(0x34) = samples_enabled() ? SENSE_PERIOD : TX_PERIOD;
    TIM_REG(0x38) = LONG_PERIOD;
    TIMER_STATUS = 0;
    *(volatile uint8_t *)(0xe000e400 + 28) = 0x60;
    REG(0xe000e280) = 1u << 28;
    REG(0xe000e100) = 1u << 28;
    TIMER_IEN = ((sends_enabled() || samples_enabled()) ? 2u : 0u) | (request.mode != ADC_ONLY ? 4u : 0u);
    TIM_REG(0x00) = 1;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(10));
        if (TIMER_NOW > HORIZON + 3000000u) finish(93);
        if (!TIMER_IEN && evidence.finished[TX] == evidence.posted[TX] &&
            evidence.finished[LONG] == evidence.posted[LONG] &&
            evidence.finished[SAMPLE] == evidence.posted[SAMPLE]) break;
    }
    evidence.end_us = TIMER_NOW;
    finish(1);
}

__attribute__((used, noinline, noreturn)) void boot(void)
{
    for (volatile uint32_t *p = &_bss_begin; p < &_bss_end; ++p) *p = 0;
    REG(0xe000ed08) = (uintptr_t)vectors;
    REG(0xe000ed88) |= 15u << 20;
    __asm volatile("dsb; isb" ::: "memory");
    iotosbench_f407_clock_init();
    timer_init();
    evidence.magic = MAGIC;
    evidence.version = 1;
    evidence.id = request.id; evidence.mode = request.mode; evidence.ms = request.ms;
    evidence.device_id = REG(0xe0042000);
    evidence.cpuid = REG(0xe000ed00);
    evidence.flash_kib = *(volatile uint16_t *)0x1fff7a22;
    evidence.clock_hz = configCPU_CLOCK_HZ;
    evidence.tick_hz = configTICK_RATE_HZ;
    unsigned max_mode = PRIORITY_MODE;
#ifdef F4_MODEL_REPLAY
    max_mode = TX_WITH_ASC;
#endif
    if (request.magic != MAGIC || request.mode < ADC_ONLY || request.mode > max_mode ||
        request.ms > 200u || request.ms % 50u || (request.ms && !request.reference_cycles)) finish(94);
    if (samples_enabled()) adc_init();
    if (sends_enabled()) {
        iotosbench_f407_uart_init();
        evidence.uart_brr = REG(0x40004408);
        if (request.mode <= PRIORITY_MODE) calibrate();
    }
#ifdef F4_MODEL_REPLAY
    if (request.mode >= HAR_ONLY) {
        unsigned failure = models_init(request.mode);
        if (failure) finish(failure);
    }
#endif
    evidence.timer_psc = TIM_REG(0x28);
    evidence.adc_ccr = REG(0x40012304);
    evidence.rcc_cfgr = REG(0x40023808);
    short_q = xQueueCreate(32, sizeof(struct job));
    long_q = separate_workers() ? xQueueCreate(32, sizeof(struct job)) : short_q;
    if (!short_q || !long_q) finish(95);
    unsigned long_stack = 256;
#ifdef F4_MODEL_REPLAY
    if (request.mode >= HAR_ONLY) long_stack = 1152;
#endif
    if (xTaskCreate(worker, "short", separate_workers() ? 256 : long_stack, short_q, separate_workers() ? 3 : 2,
                    &sample_worker) != pdPASS) finish(96);
    if (separate_workers() &&
        xTaskCreate(worker, "long", long_stack, long_q, 2, NULL) != pdPASS) finish(97);
    if (xTaskCreate(controller, "control", 256, NULL, 1, NULL) != pdPASS) finish(98);
    __asm volatile("cpsie i" ::: "memory");
    vTaskStartScheduler();
    finish(99);
}
