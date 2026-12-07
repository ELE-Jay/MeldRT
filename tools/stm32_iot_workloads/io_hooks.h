#ifndef STM32_IOT_IO_HOOKS_H
#define STM32_IOT_IO_HOOKS_H

#ifdef ENABLE_IO_PROBE
void io_probe_ready(const void *task);
void io_probe_dispatch(const void *task);
#define IO_READY(task) io_probe_ready(task)
#define IO_IN(task) io_probe_dispatch(task)
#else
#define IO_READY(task) ((void)0)
#define IO_IN(task) ((void)0)
#endif

#ifdef ENABLE_MODEL_TRACE
#include "model_trace.h"
#define MT_READY(task) mt_task(MT_TASK_READY, task, (task)->pcTaskName)
#define MT_IN(task) mt_task(MT_SWITCH_IN, task, (task)->pcTaskName)
#else
#define MT_READY(task) ((void)0)
#define MT_IN(task) ((void)0)
#endif

#define traceMOVED_TASK_TO_READY_STATE(task) do { IO_READY(task); MT_READY(task); } while (0)
#define traceTASK_SWITCHED_IN() do { IO_IN(pxCurrentTCB); MT_IN(pxCurrentTCB); } while (0)

#endif
