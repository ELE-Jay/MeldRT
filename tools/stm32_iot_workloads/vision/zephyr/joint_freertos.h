#ifndef MELDRT_VISION_JOINT_FREERTOS_H
#define MELDRT_VISION_JOINT_FREERTOS_H

#include <stdbool.h>
#include <errno.h>
#include "driver/uart.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#ifndef MIN
#define MIN(a, b) ((a) < (b) ? (a) : (b))
#endif
#ifndef MAX
#define MAX(a, b) ((a) > (b) ? (a) : (b))
#endif
#ifndef BIT
#define BIT(n) (1u << (n))
#endif
#define DIV_ROUND_UP(a, b) (((a) + (b) - 1) / (b))
#define IS_ENABLED(option) 0
#define BUILD_ASSERT(x) _Static_assert(x, #x)
#define ARRAY_SIZE(x) (sizeof(x) / sizeof((x)[0]))
#define ARG_UNUSED(x) ((void)(x))
#define K_FOREVER portMAX_DELAY
#define K_SECONDS(s) pdMS_TO_TICKS((s) * 1000)
#define K_THREAD_STACK_DEFINE(name, size) static StackType_t name[(size) / sizeof(StackType_t)]

struct k_thread {
	TaskHandle_t handle;
	StaticTask_t storage;
};
typedef struct k_thread *k_tid_t;

struct k_sem {
	unsigned limit;
	SemaphoreHandle_t handle;
	StaticSemaphore_t storage;
};
#define K_SEM_DEFINE(name, count, max_count) static struct k_sem name = {.limit = (max_count)}

static portMUX_TYPE tx_lock = portMUX_INITIALIZER_UNLOCKED;
static TaskHandle_t uart_worker;

static inline unsigned int irq_lock(void)
{
	portENTER_CRITICAL(&tx_lock);
	return 0;
}

static inline void irq_unlock(unsigned int key)
{
	ARG_UNUSED(key);
	portEXIT_CRITICAL(&tx_lock);
}

static inline int k_sem_take(struct k_sem *sem, TickType_t wait)
{
	return xSemaphoreTake(sem->handle, wait) == pdTRUE ? 0 : -ETIMEDOUT;
}

static inline void k_sem_give(struct k_sem *sem)
{
	xSemaphoreGive(sem->handle);
}

static inline void k_thread_priority_set(k_tid_t thread, unsigned priority)
{
	vTaskPrioritySet(thread->handle, 8 - priority);
}

#endif
