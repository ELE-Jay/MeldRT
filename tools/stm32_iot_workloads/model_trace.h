#ifndef STM32_IOT_MODEL_TRACE_H
#define STM32_IOT_MODEL_TRACE_H

enum mt_kind {
    MT_HAR_RELEASE = 1, MT_HAR_SERVICE, MT_ASC_RELEASE, MT_ASC_SERVICE,
    MT_ASC_COLUMN_DONE, MT_HAR_WINDOW_READY, MT_ASC_WINDOW_READY,
    MT_HAR_CALL, MT_HAR_RETURN, MT_ASC_CALL, MT_ASC_RETURN, MT_TASK_READY, MT_SWITCH_IN,
    MT_IO_BEGIN, MT_IO_LAST_RELEASE, MT_IO_DRAINED
};
void mt_mark(enum mt_kind kind, unsigned value);
void mt_pcm(unsigned samples, unsigned half);
void mt_task(enum mt_kind kind, const void *task, const char *name);
void mt_register_cli(void);
#ifdef ENABLE_SWD_CONTROL
#include <stddef.h>
void mt_swd_console(char *reply, size_t size) __attribute__((noreturn));
#endif
#endif
