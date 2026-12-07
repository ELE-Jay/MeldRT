#ifndef MELDRT_VISION_JOINT_RTTHREAD_H
#define MELDRT_VISION_JOINT_RTTHREAD_H

#include "rtthread.h"
#include "rthw.h"
#include "joint_f407_uart.h"

#define K_FOREVER RT_WAITING_FOREVER
#define K_SECONDS(s) ((s) * RT_TICK_PER_SECOND)
#define K_SEM_DEFINE(name, count, limit) static struct rt_semaphore name
#define k_thread rt_thread
typedef rt_thread_t k_tid_t;

static inline unsigned int irq_lock(void) { return rt_hw_interrupt_disable(); }
static inline void irq_unlock(unsigned int key) { rt_hw_interrupt_enable(key); }
static inline int k_sem_take(struct rt_semaphore *sem, int timeout) { return rt_sem_take(sem, timeout); }
static inline void k_sem_give(struct rt_semaphore *sem) { rt_sem_release(sem); }

static inline void k_thread_priority_set(k_tid_t thread, unsigned priority)
{
	rt_uint8_t value = priority;
	if (rt_thread_control(thread, RT_THREAD_CTRL_CHANGE_PRIORITY, &value) == RT_EOK &&
	    thread == rt_thread_self()) {
		rt_schedule();
	}
}

#endif
