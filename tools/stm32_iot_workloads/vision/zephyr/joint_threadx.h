#ifndef MELDRT_VISION_JOINT_THREADX_H
#define MELDRT_VISION_JOINT_THREADX_H

#include "tx_api.h"
#include "joint_f407_uart.h"

#define K_FOREVER TX_WAIT_FOREVER
#define K_SECONDS(s) ((s) * TX_TIMER_TICKS_PER_SECOND)
#define K_SEM_DEFINE(name, count, limit) static TX_SEMAPHORE name
#define k_thread TX_THREAD_STRUCT
typedef TX_THREAD *k_tid_t;

static inline unsigned int irq_lock(void) { return tx_interrupt_control(TX_INT_DISABLE); }
static inline void irq_unlock(unsigned int key) { tx_interrupt_control(key); }
static inline int k_sem_take(TX_SEMAPHORE *sem, ULONG timeout)
{
	return tx_semaphore_get(sem, timeout) == TX_SUCCESS ? 0 : -ETIMEDOUT;
}
static inline void k_sem_give(TX_SEMAPHORE *sem) { tx_semaphore_put(sem); }
static inline void k_thread_priority_set(k_tid_t thread, unsigned priority)
{
	UINT previous;
	tx_thread_priority_change(thread, priority, &previous);
}

#endif
