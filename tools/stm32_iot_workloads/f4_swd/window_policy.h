#ifndef F4_WINDOW_POLICY_H
#define F4_WINDOW_POLICY_H

/* All deadlines and times are in microseconds within a two-second trial.
 * Both placements use the same solo-calibrated costs. Future IRQ service
 * is not included in these predictions; true completion is timed separately. */
static inline unsigned motion_first(unsigned now, unsigned motion_due, unsigned audio_due,
                                    unsigned motion_cost, unsigned audio_left)
{
    unsigned both = now + motion_cost + audio_left;
    unsigned motion_misses = (now + motion_cost > motion_due) + (both > audio_due);
    unsigned audio_misses = (now + audio_left > audio_due) + (both > motion_due);
    if (motion_misses != audio_misses) return motion_misses < audio_misses;
    return motion_due < audio_due;
}

#ifdef F4_KERNEL_TRIAL
void vWindowBindTasks(TaskHandle_t audio, TaskHandle_t motion);
void vWindowBeginAudio(void);
#ifdef F4_CONFIDENCE_GATE
void vWindowSetReportTail(unsigned extra);
unsigned ulWindowReportTailCost(unsigned motion_cost);
#endif
void vWindowEndAudio(void);
void vWindowEndMotion(void);
unsigned ulWindowCheckpoint(unsigned now, unsigned motion_due, unsigned audio_due,
                            unsigned motion_cost, unsigned audio_left);
#ifdef F4_INFO_TRIAL
unsigned ulWindowDeadlineCheckpoint(unsigned now, unsigned motion_due, unsigned audio_due);
#endif
unsigned ulWindowDeferrals(void);
#endif
#endif
