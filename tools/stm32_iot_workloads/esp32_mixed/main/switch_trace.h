#ifndef TINYML_SWITCH_TRACE_H
#define TINYML_SWITCH_TRACE_H
#ifdef __cplusplus
extern "C" {
#endif
void tinyml_switch(const void *task, unsigned core);
#ifdef __cplusplus
}
#endif
#define traceTASK_SWITCHED_IN() tinyml_switch(xTaskGetCurrentTaskHandle(), portGET_CORE_ID())
#endif
