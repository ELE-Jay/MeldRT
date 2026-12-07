/* Included inside the pinned tasks.c, immediately before vTaskSwitchContext.
 * All job API entries run with the FreeRTOS critical section held. */
#include "window_policy.h"
static TCB_t *windowAudio, *windowMotion;
static unsigned windowProtected, windowGrant, windowDeferrals;

static BaseType_t prvWindowReady(TCB_t *task)
{
    return listIS_CONTAINED_WITHIN(&pxReadyTasksLists[task->uxPriority], &task->xStateListItem);
}

void vWindowBindTasks(TaskHandle_t audio, TaskHandle_t motion)
{
    windowAudio = (TCB_t *)audio;
    windowMotion = (TCB_t *)motion;
}
#ifdef F4_CONFIDENCE_GATE
/* Unknown, no tail, one HAR tail. Only the active report writer publishes. */
static unsigned windowTail;
void vWindowSetReportTail(unsigned extra) { windowTail = 1 + extra; }
unsigned ulWindowReportTailCost(unsigned motion_cost)
{
    if (!windowTail) return (motion_cost + 1) / 2;
    return windowTail == 2 ? motion_cost : 0;
}
#endif
void vWindowBeginAudio(void) {
#ifdef F4_CONFIDENCE_GATE
    windowTail=0;
#endif
    windowProtected = 1;
}
void vWindowEndMotion(void) { windowGrant = 0; }
void vWindowEndAudio(void)
{
    windowProtected = 0;
    if (prvWindowReady(windowMotion)) taskYIELD();
}
unsigned ulWindowDeferrals(void) { return windowDeferrals; }

/* 0 = no ready motion job, 1 = continue audio, 2 = release motion. */
static unsigned prvWindowDispatch(unsigned grant)
{
    if (!prvWindowReady(windowMotion)) return 0;
    if (!grant) return 1;
    windowGrant = 1;
    taskYIELD();
    return 2;
}

unsigned ulWindowCheckpoint(unsigned now, unsigned motion_due, unsigned audio_due,
                            unsigned motion_cost, unsigned audio_left)
{
    return prvWindowDispatch(motion_first(now,motion_due,audio_due,motion_cost,audio_left));
}

#ifdef F4_INFO_TRIAL
unsigned ulWindowDeadlineCheckpoint(unsigned now, unsigned motion_due, unsigned audio_due)
{
    unsigned motion_late=now>motion_due, audio_late=now>audio_due;
    unsigned grant=motion_late==audio_late ? motion_due<audio_due : !motion_late;
    return prvWindowDispatch(grant);
}
#endif

static void prvWindowSelectReady(void)
{
    if (!windowProtected || windowGrant || pxCurrentTCB != windowMotion ||
        !prvWindowReady(windowAudio)) return;

    /* Defer only the protected model's peer. Other eligible native tasks,
     * including UART, retain their priorities and same-priority rotation. */
    for (UBaseType_t p = windowMotion->uxPriority; ; --p) {
        List_t *ready = &pxReadyTasksLists[p];
        UBaseType_t n = listCURRENT_LIST_LENGTH(ready);
        if (n > (p == windowMotion->uxPriority ? 1u : 0u)) {
            do { listGET_OWNER_OF_NEXT_ENTRY(pxCurrentTCB, ready); } while (pxCurrentTCB == windowMotion);
            ++windowDeferrals;
            return;
        }
        if (p <= windowAudio->uxPriority) return;
    }
}
