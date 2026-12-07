/* Measured vision and UART tasks run on native RTOS threads. */
#include <inttypes.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "frame.h"
#include "model.h"

#if defined(MELDRT_ESP32)
#include "port.h"
#define printf ets_printf
#define puts(message) ets_printf("%s\n", message)
#elif defined(__ZEPHYR__)
#include <zephyr/device.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#else
#include "driver/uart.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#endif

enum { VISION0, VISION1, UART_WORKER, WORKERS, RELEASE=4, OTHER=5, MAX_EDGES=256 };
static struct job {
    uint32_t release, start, end;
    struct vision_result prediction;
    int status;
} jobs[2];
static struct frame {
    uint32_t release, start, end, payload;
} frames[REPORTS];
static struct edge { uint32_t at, role; } edges[MAX_EDGES];
static uint32_t origin;
static unsigned mode, frames_sent, edge_count, dropped;
static volatile bool observing;
static const unsigned images[] = {2, 9};

#if defined(MELDRT_ESP32)
static const void *workers[WORKERS], *controller;

static uint32_t stamp(void) { return meldrt_esp_cycle(); }
static uint32_t elapsed(void) { return (stamp() - origin) / 240; }
static void pause_ms(unsigned ms) { meldrt_esp_sleep(ms); }
static void wake(unsigned id) { meldrt_esp_notify(workers[id]); }
static void wait_release(unsigned id) { (void)id; meldrt_esp_wait(); }
static void complete(void) { meldrt_esp_complete(); }
static void wait_done(void) { meldrt_esp_wait_done(); }
static void uart_frame(const char *bytes) { meldrt_esp_write(bytes, REPORT_BYTES); }
#elif defined(__ZEPHYR__)
K_THREAD_STACK_ARRAY_DEFINE(stacks, WORKERS, 4096);
static struct k_thread workers[WORKERS];
static struct k_sem ready[WORKERS], done;
static k_tid_t controller;
static const struct device *const uart = DEVICE_DT_GET(DT_CHOSEN(zephyr_console));

static uint32_t stamp(void) { return k_cycle_get_32(); }
static uint32_t elapsed(void) { return k_cyc_to_us_floor32(stamp() - origin); }
static void pause_ms(unsigned ms) { k_sleep(K_MSEC(ms)); }
static void wake(unsigned id) { k_sem_give(&ready[id]); }
static void wait_release(unsigned id) { k_sem_take(&ready[id], K_FOREVER); }
static void complete(void) { k_sem_give(&done); }
static void wait_done(void) { k_sem_take(&done, K_FOREVER); }
static void uart_frame(const char *bytes)
{
    for (unsigned i = 0; i < REPORT_BYTES; ++i) uart_poll_out(uart, bytes[i]);
    while (uart_irq_tx_complete(uart) == 0) {}
}
#else
static TaskHandle_t workers[WORKERS], controller;
static SemaphoreHandle_t done;

static uint32_t stamp(void) { return (uint32_t)esp_timer_get_time(); }
static uint32_t elapsed(void) { return stamp() - origin; }
static void pause_ms(unsigned ms) { vTaskDelay(pdMS_TO_TICKS(ms)); }
static void wake(unsigned id) { xTaskNotifyGive(workers[id]); }
static void wait_release(unsigned id) { (void)id; ulTaskNotifyTake(pdFALSE, portMAX_DELAY); }
static void complete(void) { xSemaphoreGive(done); }
static void wait_done(void) { xSemaphoreTake(done, portMAX_DELAY); }
static void uart_frame(const char *bytes)
{
    uart_write_bytes(UART_NUM_0, bytes, REPORT_BYTES);
    uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(20));
}
#endif

static void record_switch(const void *task)
{
    if (!observing) return;
    unsigned role = OTHER;
    for (unsigned i = 0; i < WORKERS; ++i) {
#ifdef __ZEPHYR__
        if (task == &workers[i]) role = i;
#else
        if (task == workers[i]) role = i;
#endif
    }
    if (task == controller) role = RELEASE;
    if (edge_count && edges[edge_count-1].role == role) return;
    if (edge_count == MAX_EDGES) { ++dropped; return; }
    edges[edge_count++] = (struct edge){elapsed(), role};
}

#ifdef __ZEPHYR__
void sys_trace_thread_switched_in_user(void) { record_switch(k_current_get()); }
static void worker(void *argument, void *unused1, void *unused2)
#elif defined(MELDRT_ESP32)
void meldrt_esp_trace(const void *task) { record_switch(task); }
static void worker(void *argument)
#else
void tinyml_switch(const void *task, unsigned core) { if (core == 0) record_switch(task); }
static void worker(void *argument)
#endif
{
#ifdef __ZEPHYR__
    (void)unused1;
    (void)unused2;
#endif
    unsigned id = (unsigned)(uintptr_t)argument;
    for (;;) {
        wait_release(id);
        if (id == UART_WORKER) {
            struct frame *row = &frames[frames_sent];
            char bytes[REPORT_BYTES];
            row->start = elapsed();
            row->payload = vision_frame(bytes, mode, frames_sent);
            uart_frame(bytes);
            row->end = elapsed();
            ++frames_sent;
        } else {
            struct job *row = &jobs[id];
            row->start = elapsed();
            row->status = vision_run(id, images[id], &row->prediction);
            row->end = elapsed();
        }
        complete();
    }
}

static void wait_until(uint32_t due)
{
    uint32_t now = elapsed();
    if (now < due) pause_ms((due-now+999)/1000);
}

static void run(unsigned id)
{
    mode = id;
    frames_sent = edge_count = dropped = 0;
    memset(jobs, 0, sizeof jobs);
    memset(frames, 0, sizeof frames);
    const unsigned models = id == 2 ? 2 : 1;
    const unsigned reports = id ? REPORTS : 0;
    origin = stamp();
    observing = true;
    record_switch(controller);
    jobs[0].release = elapsed();
    wake(VISION0);
    if (models == 2) {
        wait_until(8000);
        jobs[1].release = elapsed();
        wake(VISION1);
    }
    for (unsigned i = 0; i < reports; ++i) {
        wait_until((i+1)*REPORT_PERIOD_US);
        frames[i].release = elapsed();
        wake(UART_WORKER);
    }
    for (unsigned i = 0; i < models+reports; ++i) wait_done();
    observing = false;
    printf("VIS CASE %u %u %u %u %u\n", id, models, reports, edge_count, dropped);
    for (unsigned i = 0; i < models; ++i) {
        const struct job *row = &jobs[i];
        printf("VIS JOB %u %u %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %d\n",
               i, images[i], row->release, row->start, row->end, row->prediction.label,
               row->prediction.digest, row->status);
    }
    for (unsigned i = 0; i < reports; ++i) {
        const struct frame *row = &frames[i];
        printf("VIS TX %u %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 "\n",
               i, row->release, row->start, row->end, row->payload);
    }
    for (unsigned i = 0; i < edge_count; ++i)
        printf("VIS SW %" PRIu32 " %" PRIu32 "\n", edges[i].at, edges[i].role);
    puts("VIS END");
#if !defined(__ZEPHYR__) && !defined(MELDRT_ESP32)
    fflush(stdout);
#endif
    pause_ms(20);
}

static void run_benchmark(void)
{
    for (unsigned i = 0; i < 3; ++i) run(i);
#ifdef MELDRT_ESP32
    printf("VIS_UART_IRQ %" PRIu32 "\n", meldrt_esp_uart_interrupts());
#endif
    puts("VIS DONE");
}

#if defined(MELDRT_ESP32)
static void meldrt_controller(void *unused)
{
    (void)unused;
    pause_ms(60);
    run_benchmark();
}

int meldrt_esp_prepare_app(void)
{
    if (vision_init(2)) return 0;
    const unsigned priority[] = {4, 3, 1};
    for (unsigned i = 0; i < WORKERS; ++i) {
        workers[i] = meldrt_esp_spawn(worker, (void *)(uintptr_t)i, priority[i], 4096);
        if (!workers[i]) return 0;
    }
    controller = meldrt_esp_spawn(meldrt_controller, NULL, 2, 4096);
    return controller != NULL;
}
#else
#ifdef __ZEPHYR__
int main(void)
#else
void app_main(void)
#endif
{
    bool ok = vision_init(2) == 0;
#ifdef __ZEPHYR__
    const int priority[] = {4, 3, 1};
    controller = k_current_get();
    k_sem_init(&done, 0, REPORTS+2);
    ok = ok && device_is_ready(uart) && uart_irq_tx_complete(uart) >= 0;
    for (unsigned i = 0; i < WORKERS; ++i) {
        k_sem_init(&ready[i], 0, REPORTS);
        k_thread_create(&workers[i], stacks[i], K_THREAD_STACK_SIZEOF(stacks[i]), worker,
                        (void *)(uintptr_t)i, NULL, NULL, priority[i], 0, K_NO_WAIT);
    }
#else
    const unsigned priority[] = {3, 4, 6};
    controller = xTaskGetCurrentTaskHandle();
    vTaskPrioritySet(controller, 5);
    done = xSemaphoreCreateCounting(REPORTS+2, 0);
    ok = ok && done && uart_driver_install(UART_NUM_0, 512, 0, 0, NULL, 0) == ESP_OK;
    for (unsigned i = 0; i < WORKERS; ++i)
        ok = (xTaskCreatePinnedToCore(worker, "vision", 4096, (void *)(uintptr_t)i, priority[i],
                                      &workers[i], 0) == pdPASS) && ok;
#endif
    pause_ms(60);
    if (ok) run_benchmark();
    else puts("VIS INIT FAILED");
#ifdef __ZEPHYR__
    return ok ? 0 : 1;
#else
    fflush(stdout);
#endif
}
#endif
