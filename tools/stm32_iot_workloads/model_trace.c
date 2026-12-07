/* Trace the existing application without splitting its shared processing thread. */
#include <stdio.h>
#include <string.h>
#include "stm32l4xx_hal.h"
#include "FreeRTOS.h"
#include "FreeRTOS_CLI.h"
#include "model_trace.h"

extern void uartSendBuf(uint8_t *data, uint32_t length);
extern int __real_aiRun(const char *name, int index, void *input, void *output);

struct event { uint32_t us, kind, value; };
static struct event events[2500] __attribute__((section(".mt_buffer"), aligned(8)));
static unsigned count, overflow, har_seq, asc_seq, pcm_samples, repeated_dma_half;
static unsigned last_half = 2;
static volatile unsigned active;
static unsigned armed, tasks_used;
static const void *last_task;
static struct { const void *handle; char name[configMAX_TASK_NAME_LEN]; } tasks[16];

static void add_event(enum mt_kind kind, unsigned value)
{
    if (count == sizeof(events)/sizeof(events[0])) {
        ++overflow;
        return;
    }
    events[count++] = (struct event){TIM5->CNT, kind, value};
}

void mt_mark(enum mt_kind kind, unsigned value)
{
    if (!active) return;
    uint32_t mask = __get_PRIMASK();
    __disable_irq();
    if (kind == MT_HAR_RELEASE) ++har_seq;
    if (kind == MT_ASC_RELEASE) ++asc_seq;
    if (kind == MT_HAR_SERVICE || kind == MT_HAR_RELEASE) value = har_seq;
    if (kind == MT_ASC_SERVICE || kind == MT_ASC_RELEASE || kind == MT_ASC_COLUMN_DONE) value = asc_seq;
    add_event(kind, value);
    __set_PRIMASK(mask);
}

void mt_pcm(unsigned samples, unsigned half)
{
    /* Both L475 DMA callbacks run on the same IRQ. No per-sample serial output. */
    if (active) {
        pcm_samples += samples;
        if (last_half == half) ++repeated_dma_half;
        last_half = half;
    }
}

void mt_task(enum mt_kind kind, const void *task, const char *name)
{
    if (!active) return;
    uint32_t mask = __get_PRIMASK();
    __disable_irq();
    if (kind != MT_SWITCH_IN || task != last_task) {
        unsigned id = 0;
        while (id < tasks_used && tasks[id].handle != task) ++id;
        if (id == sizeof(tasks)/sizeof(tasks[0])) ++overflow;
        else {
            if (id == tasks_used) {
                tasks[id].handle = task;
                strncpy(tasks[id].name, name, sizeof(tasks[id].name) - 1);
                ++tasks_used;
            }
            if (kind == MT_SWITCH_IN) last_task = task;
            add_event(kind, id);
        }
    }
    __set_PRIMASK(mask);
}

int __wrap_aiRun(const char *name, int index, void *input, void *output)
{
    int har = strcmp(name, "har_ign") == 0, asc = strcmp(name, "asc") == 0;
    if (har || asc) mt_mark(har ? MT_HAR_CALL : MT_ASC_CALL, 0);
    int result = __real_aiRun(name, index, input, output);
    if (har || asc) mt_mark(har ? MT_HAR_RETURN : MT_ASC_RETURN, (unsigned)result);
    return result;
}

static void transmit(const char *line)
{
    uartSendBuf((uint8_t *)line, strlen(line));
}

static BaseType_t command(char *out, size_t size, const char *cmd)
{
    char buf[120];
    if (!strcmp(cmd, "mt arm") && !armed) {
        uint32_t rate = HAL_RCC_GetPCLK1Freq();
        if (RCC->CFGR & RCC_CFGR_PPRE1) rate *= 2;
        if (!rate || rate % 1000000) {
            snprintf(out, size, "MT INVALID clock\r\n");
            return pdFALSE;
        }
        __HAL_RCC_TIM5_CLK_ENABLE();
        __HAL_RCC_TIM5_CLK_SLEEP_ENABLE();
        TIM5->CR1 = 0;
        TIM5->PSC = rate / 1000000 - 1;
        TIM5->ARR = UINT32_MAX;
        TIM5->EGR = TIM_EGR_UG;
        TIM5->SR = 0;
        TIM5->CR1 = TIM_CR1_CEN;
        armed = active = 1;
        snprintf(out, size, "MT ARMED\r\n");
    } else if (!strcmp(cmd, "mt end") && active) {
        active = 0;
        snprintf(out, size, "MT STOPPED\r\n");
    } else if (!strcmp(cmd, "mt dump") && armed && !active) {
        snprintf(buf, sizeof(buf), "\r\nMT HEADER %u %u %u %u %u %u\r\n", count, overflow,
                 har_seq, asc_seq, pcm_samples, repeated_dma_half);
        transmit(buf);
        for (unsigned i = 0; i < tasks_used; ++i) {
            snprintf(buf, sizeof(buf), "MT TASK %u %s\r\n", i, tasks[i].name);
            transmit(buf);
        }
        for (unsigned i = 0; i < count; ++i) {
            const struct event *e = &events[i];
            snprintf(buf, sizeof(buf), "MT E %lu %lu %lu\r\n",
                     (unsigned long)e->us, (unsigned long)e->kind, (unsigned long)e->value);
            transmit(buf);
        }
        snprintf(out, size, "MT DUMP COMPLETE\r\n");
    } else snprintf(out, size, "MT INVALID command or state\r\n");
    return pdFALSE;
}

void mt_register_cli(void)
{
    static const CLI_Command_Definition_t cmd = {"mt", "\r\nmt arm, end or dump\r\n", command, 1};
    FreeRTOS_CLIRegisterCommand(&cmd);
}

#ifdef ENABLE_SWD_CONTROL
#include "task.h"
/* Same console thread and native application commands. One request per boot. */
volatile struct {
    uint32_t magic, version, stage, nonce, mode, duration_ms, echoed_nonce;
    uint32_t address, stored, lost, motion, columns, pcm, repeated_half, ntasks;
    char task_names[16][16];
} mt_swd_mailbox;

void mt_swd_console(char *reply, size_t size)
{
    static const char *const starts[] = {"", "har start ign", "asc start", "multi start"};
    static const char *const stops[] = {"", "har stop ign", "asc stop", "multi stop"};
    mt_swd_mailbox.magic = 0x4d544c34;
    mt_swd_mailbox.version = 1;
    mt_swd_mailbox.stage = 1;
    while (!mt_swd_mailbox.nonce) vTaskDelay(pdMS_TO_TICKS(20));
    unsigned mode = mt_swd_mailbox.mode, ms = mt_swd_mailbox.duration_ms;
    mt_swd_mailbox.echoed_nonce = mt_swd_mailbox.nonce;
    if (mode >= 1 && mode <= 3 && ms >= 1000 && ms <= 15000) {
        mt_swd_mailbox.stage = 2;
        command(reply, size, "mt arm");
        if (active) {
            while (FreeRTOS_CLIProcessCommand(starts[mode], reply, size) != pdFALSE) {}
            vTaskDelay(pdMS_TO_TICKS(ms));
            command(reply, size, "mt end");
            while (FreeRTOS_CLIProcessCommand(stops[mode], reply, size) != pdFALSE) {}
            mt_swd_mailbox.address = (uintptr_t)events;
            mt_swd_mailbox.stored = count;
            mt_swd_mailbox.lost = overflow;
            mt_swd_mailbox.motion = har_seq;
            mt_swd_mailbox.columns = asc_seq;
            mt_swd_mailbox.pcm = pcm_samples;
            mt_swd_mailbox.repeated_half = repeated_dma_half;
            mt_swd_mailbox.ntasks = tasks_used;
            for (unsigned i = 0; i < tasks_used; ++i) {
                size_t j = 0;
                while (j + 1 < sizeof(mt_swd_mailbox.task_names[i]) &&
                       j < sizeof(tasks[i].name) && tasks[i].name[j]) {
                    mt_swd_mailbox.task_names[i][j] = tasks[i].name[j];
                    ++j;
                }
                mt_swd_mailbox.task_names[i][j] = '\0';
            }
            __DMB();
            mt_swd_mailbox.stage = 3;
        } else mt_swd_mailbox.stage = 91;
    } else mt_swd_mailbox.stage = 90;
    for (;;) vTaskDelay(portMAX_DELAY);
}
#endif
