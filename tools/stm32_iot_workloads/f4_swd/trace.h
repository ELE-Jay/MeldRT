#ifndef STM32_F4_SAMPLER_TRACE_H
#define STM32_F4_SAMPLER_TRACE_H
#ifndef __ASSEMBLER__
void sample_task_ready(const void *task);
void sample_task_switch(const void *task);
#define traceMOVED_TASK_TO_READY_STATE(task) sample_task_ready(task)
#define traceTASK_SWITCHED_IN() sample_task_switch(pxCurrentTCB)
#endif
#endif
