/* Optional L475 instrumentation image. The unmodified CLI image is built separately. */
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "stm32l4xx_hal.h"
#include "TargetFeatures.h"
#include "main.h"
#include "FreeRTOS.h"
#include "task.h"
#include "queue.h"
#include "FreeRTOS_CLI.h"

extern void uartSendBuf(uint8_t *data, uint32_t length);
extern void __real_RegisterCLICommands(void);

enum { HORIZON_US = 5000000, REPORT_US = 20000, LONG_US = 250000, SENSE_US = 50000 };
enum kind { REPORT, COMPUTE, SENSE, KIND_COUNT };
enum mode { FIFO, PREEMPT, REPORT_ONLY, SAMPLING };
struct job { uint32_t seq, release; enum kind kind; };
struct sample {
    uint32_t irq, exit, ready, dispatch, done;
    int32_t mean_x, status;
};
static union {
    struct sample samples[HORIZON_US / SENSE_US];
    struct {
        uint32_t done[HORIZON_US / REPORT_US];
        uint32_t compute_wall[HORIZON_US / LONG_US];
        uint8_t compute_done[HORIZON_US / LONG_US];
    } pressure;
} records;
static enum mode current_mode;
static QueueHandle_t short_queue, long_queue;
static TaskHandle_t sampler;
static volatile uint32_t posted[KIND_COUNT], finished[KIND_COUNT];
static volatile uint32_t waking_sample, waiting_to_dispatch;
static uint32_t iterations, sink = 1;
static int used;

static void line(const char *fmt, ...)
{
    char buf[164];
    va_list args;
    va_start(args, fmt);
    int n = vsnprintf(buf, sizeof(buf), fmt, args);
    va_end(args);
    if (n > 0 && (size_t)n < sizeof(buf)) uartSendBuf((uint8_t *)buf, (uint32_t)n);
}

/* These hooks are invoked inside the actual kernel ready-list and dispatch paths. */
void io_probe_ready(const void *task)
{
    if (waking_sample && task == sampler) {
        records.samples[waking_sample - 1].ready = TIM2->CNT;
        waiting_to_dispatch = waking_sample;
    }
}

void io_probe_dispatch(const void *task)
{
    if (waiting_to_dispatch && task == sampler) {
        records.samples[waiting_to_dispatch - 1].dispatch = TIM2->CNT;
        waiting_to_dispatch = 0;
    }
}

static void release_job(volatile uint32_t *compare, uint32_t irq_bit,
                        uint32_t period, enum kind kind, uint32_t entry,
                        BaseType_t *reschedule, uint32_t *sample_id)
{
    /* If IRQ service fell behind, skip the elapsed slots. The release-number gap survives. */
    uint32_t scheduled = *compare;
    uint32_t now = TIM2->CNT;
    uint32_t next = scheduled + ((now - scheduled) / period + 1) * period;
    struct job job = {scheduled / period - 1, scheduled, kind};
    if (next > HORIZON_US) TIM2->DIER &= ~irq_bit;
    else *compare = next;
    if (kind == SENSE) {
        *sample_id = job.seq + 1;
        /* Only the programmed compare constitutes an observed hardware event. */
        records.samples[job.seq].irq = entry;
        waking_sample = *sample_id;
    }
    QueueHandle_t q = kind == COMPUTE ? long_queue : short_queue;
    if (xQueueSendFromISR(q, &job, reschedule) == pdPASS) ++posted[kind];
    waking_sample = 0;
}

void TIM2_IRQHandler(void)
{
    uint32_t entry = TIM2->CNT;
    uint32_t active = TIM2->SR & TIM2->DIER;
    uint32_t id = 0;
    BaseType_t reschedule = pdFALSE;
    TIM2->SR = ~active;
    if (active & TIM_SR_CC1IF) {
        int sense = current_mode == SAMPLING;
        release_job(&TIM2->CCR1, TIM_DIER_CC1IE, sense ? SENSE_US : REPORT_US,
                    sense ? SENSE : REPORT, entry, &reschedule, &id);
    }
    if (active & TIM_SR_CC2IF)
        release_job(&TIM2->CCR2, TIM_DIER_CC2IE, LONG_US, COMPUTE, entry, &reschedule, &id);
#ifdef ENABLE_MODEL_TRACE
    if (!TIM2->DIER) mt_mark(MT_IO_LAST_RELEASE, TIM2->CNT);
#endif
    if (id) records.samples[id - 1].exit = TIM2->CNT;
    portYIELD_FROM_ISR(reschedule);
}

static int clock_start(void)
{
    uint32_t rate = HAL_RCC_GetPCLK1Freq();
    if (RCC->CFGR & RCC_CFGR_PPRE1) rate *= 2;
    if (!rate || rate % 1000000) return 0;
    __HAL_RCC_TIM2_CLK_ENABLE();
    __HAL_RCC_TIM2_CLK_SLEEP_ENABLE();
    TIM2->CR1 = 0;
    TIM2->DIER = 0;
    TIM2->PSC = rate / 1000000 - 1;
    TIM2->ARR = UINT32_MAX;
    TIM2->EGR = TIM_EGR_UG;
    TIM2->SR = 0;
    TIM2->CR1 = TIM_CR1_CEN;
    return 1;
}

__attribute__((noinline)) static void compute(uint32_t n)
{
    uint32_t value = sink;
    for (uint32_t i = 0; i < n; ++i) {
        value = value * 1664525u + 1013904223u;
        __asm__ volatile ("" : "+r"(value));
    }
    sink = value;
}

static void worker(void *arg)
{
    struct job j;
    int32_t history[4] = {0}, sum = 0;
    uint32_t pos = 0, valid = 0;
    for (;;) {
        if (xQueueReceive((QueueHandle_t)arg, &j, portMAX_DELAY) != pdPASS) continue;
        if (j.kind == REPORT) {
            uint32_t frame[4] = {0x31465053u, j.seq, j.release, 2166136261u};
            for (unsigned i = 0; i < 12; ++i)
                frame[3] = (frame[3] ^ ((uint8_t *)frame)[i]) * 16777619u;
            uartSendBuf((uint8_t *)frame, sizeof(frame));
            records.pressure.done[j.seq] = TIM2->CNT;
        } else if (j.kind == COMPUTE) {
            uint32_t begin = TIM2->CNT;
            compute(iterations);
            records.pressure.compute_wall[j.seq] = TIM2->CNT - begin;
            records.pressure.compute_done[j.seq] = 1;
        } else {
            MOTION_SENSOR_AxesRaw_t axes;
            struct sample *s = &records.samples[j.seq];
            s->status = MOTION_SENSOR_GetAxesRaw(TargetBoardFeatures.HandleAccSensor, MOTION_ACCELERO, &axes);
            if (s->status == BSP_ERROR_NONE) {
                sum += axes.x - history[pos];
                history[pos] = axes.x;
                pos = (pos + 1) % 4;
                if (valid < 4) ++valid;
                s->mean_x = sum / (int32_t)valid;
            }
            s->done = TIM2->CNT;
        }
        ++finished[j.kind];
    }
}

static BaseType_t command(char *out, size_t size, const char *cmd)
{
    char mode_name[12], trailing;
    unsigned ms = 0, reference = 0;
    if (used) { snprintf(out, size, "Reset before the next run\r\n"); return pdFALSE; }
    int fields = sscanf(cmd, "io %11s %u %u %c", mode_name, &ms, &reference, &trailing);
    int calibrated = (ms == 0 && fields == 2) || (fields == 3 && reference && reference <= 10000);
    if (!strcmp(cmd, "io sense")) current_mode = SAMPLING;
    else if (!strcmp(cmd, "io report")) current_mode = REPORT_ONLY;
    else if (calibrated && ms <= 200 && ms % 50 == 0 && !strcmp(mode_name, "fifo")) current_mode = FIFO;
    else if (calibrated && ms <= 200 && ms % 50 == 0 && !strcmp(mode_name, "preempt")) current_mode = PREEMPT;
    else { snprintf(out, size, "io: sense, report, fifo or preempt ms [reference_us]\r\n"); return pdFALSE; }
    used = 1;
    snprintf(out, size, "IO INVALID: setup\r\n");
    if (!clock_start()) return pdFALSE;
    if (current_mode == SAMPLING &&
        (MOTION_SENSOR_Enable(TargetBoardFeatures.HandleAccSensor, MOTION_ACCELERO) != BSP_ERROR_NONE ||
         MOTION_SENSOR_SetOutputDataRate(TargetBoardFeatures.HandleAccSensor, MOTION_ACCELERO, 52.0f) != BSP_ERROR_NONE))
        return pdFALSE;
    short_queue = xQueueCreate(32, sizeof(struct job));
    long_queue = current_mode == PREEMPT ? xQueueCreate(32, sizeof(struct job)) : short_queue;
    if (!short_queue || !long_queue) return pdFALSE;
    int high = current_mode == PREEMPT || current_mode == REPORT_ONLY;
    if (xTaskCreate(worker, "io-short", 256, short_queue, high ? 4 : 3, &sampler) != pdPASS) return pdFALSE;
    if (current_mode == PREEMPT && xTaskCreate(worker, "io-long", 256, long_queue, 3, NULL) != pdPASS) return pdFALSE;
    uint32_t best = UINT32_MAX;
    if (current_mode == PREEMPT || current_mode == FIFO) {
        for (unsigned i = 0; i < 5; ++i) {
            taskENTER_CRITICAL();
            uint32_t t = TIM2->CNT;
            compute(2048);
            uint32_t dt = TIM2->CNT - t;
            taskEXIT_CRITICAL();
            if (dt && dt < best) best = dt;
        }
        if (best == UINT32_MAX) return pdFALSE;
        if (!reference) reference = best;
        iterations = (uint32_t)(((uint64_t)ms * 1000 * 2048 + reference / 2) / reference);
    } else best = 0;
    line("\r\nIO BEGIN %s %u %lu %u %lu\r\n", mode_name, ms,
         (unsigned long)iterations, reference, (unsigned long)best);
    TIM2->CR1 = 0;
    TIM2->CNT = 0;
    TIM2->CCR1 = current_mode == SAMPLING ? SENSE_US : REPORT_US;
    TIM2->CCR2 = LONG_US;
    TIM2->SR = 0;
    HAL_NVIC_SetPriority(TIM2_IRQn, configLIBRARY_MAX_SYSCALL_INTERRUPT_PRIORITY + 1, 0);
    HAL_NVIC_EnableIRQ(TIM2_IRQn);
    TIM2->DIER = TIM_DIER_CC1IE | ((current_mode == FIFO || current_mode == PREEMPT) ? TIM_DIER_CC2IE : 0);
    TIM2->CR1 = TIM_CR1_CEN;
    unsigned polls = 0;
#ifdef ENABLE_MODEL_TRACE
    mt_mark(MT_IO_BEGIN, TIM2->CNT);
#endif
    do {
        vTaskDelay(pdMS_TO_TICKS(10));
        if (++polls >= 1000) { TIM2->DIER = 0; snprintf(out, size, "IO INVALID: timeout\r\n"); return pdFALSE; }
    } while (TIM2->DIER || finished[REPORT] != posted[REPORT] ||
             finished[COMPUTE] != posted[COMPUTE] || finished[SENSE] != posted[SENSE]);
#ifdef ENABLE_MODEL_TRACE
    mt_mark(MT_IO_DRAINED, TIM2->CNT);
#endif
    line("\r\nIO END %lu %lu %lu\r\n", (unsigned long)finished[REPORT],
         (unsigned long)finished[COMPUTE], (unsigned long)finished[SENSE]);
    if (current_mode == SAMPLING) {
        for (unsigned i = 0; i < HORIZON_US / SENSE_US; ++i) {
            const struct sample *s = &records.samples[i];
            line("S %u %lu %lu %lu %lu %lu %ld %ld\r\n", i, (unsigned long)s->irq,
                 (unsigned long)s->exit, (unsigned long)s->ready, (unsigned long)s->dispatch,
                 (unsigned long)s->done, (long)s->mean_x, (long)s->status);
        }
    } else {
        for (unsigned i = 0; i < HORIZON_US / REPORT_US; ++i)
            line("F %u %lu\r\n", i, (unsigned long)records.pressure.done[i]);
        if (current_mode != REPORT_ONLY)
            for (unsigned i = 0; i < HORIZON_US / LONG_US; ++i)
                line("C %u %u %lu\r\n", i, (unsigned)records.pressure.compute_done[i],
                     (unsigned long)records.pressure.compute_wall[i]);
    }
    snprintf(out, size, "IO DUMP COMPLETE\r\n");
    return pdFALSE;
}

void __wrap_RegisterCLICommands(void)
{
    static const CLI_Command_Definition_t cmd = {"io", "\r\nio: sampling or reporting workload\r\n", command, -1};
    __real_RegisterCLICommands();
    FreeRTOS_CLIRegisterCommand(&cmd);
}
