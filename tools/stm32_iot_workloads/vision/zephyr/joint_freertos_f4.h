#ifndef MELDRT_VISION_JOINT_FREERTOS_F4_H
#define MELDRT_VISION_JOINT_FREERTOS_F4_H

#include <stdbool.h>
#include "FreeRTOS.h"
#include "semphr.h"
#include "task.h"
#include "joint_f407_uart.h"

#define K_FOREVER portMAX_DELAY
#define K_SECONDS(s) pdMS_TO_TICKS((s) * 1000u)
#define K_SEM_DEFINE(name, count, maximum) static struct k_sem name = { .limit = (maximum) }

struct k_thread {
	TaskHandle_t handle;
	StaticTask_t storage;
};
typedef struct k_thread *k_tid_t;

struct k_sem {
	UBaseType_t limit;
	SemaphoreHandle_t handle;
	StaticSemaphore_t storage;
};

static inline unsigned int irq_lock(void)
{
	unsigned int key;
	__asm volatile("mrs %0, primask; cpsid i" : "=r"(key) :: "memory");
	return key;
}

static inline void irq_unlock(unsigned int key)
{
	__asm volatile("msr primask, %0" :: "r"(key) : "memory");
}

static inline int k_sem_take(struct k_sem *sem, TickType_t timeout)
{
	return xSemaphoreTake(sem->handle, timeout) == pdTRUE ? 0 : -ETIMEDOUT;
}

static inline void k_sem_give(struct k_sem *sem)
{
	unsigned int exception;
	__asm volatile("mrs %0, ipsr" : "=r"(exception));
	if (exception != 0) {
		BaseType_t wake = pdFALSE;
		xSemaphoreGiveFromISR(sem->handle, &wake);
		portYIELD_FROM_ISR(wake);
	} else {
		xSemaphoreGive(sem->handle);
	}
}

static inline void k_thread_priority_set(k_tid_t thread, unsigned int priority)
{
	vTaskPrioritySet(thread->handle, configMAX_PRIORITIES - priority);
}

#endif
