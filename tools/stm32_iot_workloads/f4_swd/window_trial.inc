/* Two native inference tasks with independent stacks and model activations. */
#ifdef F4_MELDRT
const void *meldrt_spawn(void (*task)(void *), uint32_t priority, unsigned stack_bytes);
_Noreturn void meldrt_start(void);
const void *meldrt_current_task(void);
uint32_t meldrt_notify_at_priority(const void *task, uint32_t priority);
unsigned meldrt_stack_free_words(const void *task);

static volatile unsigned motion_deferred, report_cpu_budget;

static void notify_motion(irq_wake *wake)
{
    if (in_gate || cached_motion_slot) {
        /* Both activity calls use the same engine instance. */
        motion_deferred=1;
        return;
    }
    motion_deferred=0;
    if (!pending[HAR]) finish(122);
    if (!request.publish) {
        window_signal_isr(motion_task,wake);
        return;
    }
    const unsigned slot=pending[HAR]-1;
    const unsigned report=active[ASC];
    const unsigned now=NOW;
    unsigned remaining=0, priority=2;
    if (report) {
        const unsigned elapsed=audio_clock(now)-audio_job_origin;
        remaining=elapsed<report_cpu_budget ? report_cpu_budget-elapsed : 0;
        /* Account for the other periodic work before comparing the two orders. */
        if (report_cpu_budget && remaining &&
            !motion_first(now+request.uart_reserve_us,release_time(slot)+request.motion_limit,
                          release_time(report-1)+request.audio_limit,request.har_cost,remaining))
            priority=4;
    }
    evidence.release_choice[slot].report_slot=report;
    evidence.release_choice[slot].at=now;
    evidence.release_choice[slot].remaining=remaining;
    evidence.release_choice[slot].priority=priority;
    if (!meldrt_notify_at_priority(motion_task,priority)) finish(122);
}

static void publish_report_budget(unsigned extra)
{
    report_cpu_budget=audio_clock(NOW)-audio_job_origin+request.report_asc_us+extra*request.har_cost;
}

static void allow_deferred_motion(void)
{
    if (!motion_deferred) return;
    irq_wake wake=0;
    notify_motion(&wake);
}
#endif

#ifdef F4_CONFIDENCE_GATE
#include "confidence_report.inc"
#endif
void layer_completed(unsigned op, uint32_t entered, uint32_t left)
{
#ifdef F4_MELDRT
    window_task current=meldrt_current_task();
#else
    window_task current=xTaskGetCurrentTaskHandle();
#endif
#ifdef F4_REPORT_TRIAL
#ifdef F4_CONFIDENCE_GATE
    if (in_gate && current == model_task) {
        ++evidence.gate[active[ASC]-1].gate_ops;
        return;
    }
#endif
    if (cached_motion_slot && current == model_task) {
        volatile typeof(evidence.report[0]) *report = &evidence.report[cached_motion_slot-1];
        unsigned index = report->layer_count++;
        if (index >= 4) finish(117);
        report->layers[index].op = op;
        report->layers[index].begin = entered;
        report->layers[index].end = left;
        return;
    }
#endif
    unsigned kind=current==motion_task ? HAR : ASC;
    if ((current!=model_task && current!=motion_task) || !active[kind]) finish(114);
    unsigned slot=active[kind]-1;
    unsigned layer=evidence.layers_used[slot]++;
    if (layer>=7) finish(110);
    volatile typeof(evidence.points[0][0]) *point=&evidence.points[slot][layer];
    point->op=op; point->begin=entered; point->end=left;
#ifndef F4_MELDRT
    if (kind!=ASC || layer==6 || mode<APP_CHECKPOINT) return;

    taskENTER_CRITICAL();
    unsigned peer=pending[HAR];
    unsigned now=NOW;
    point->decision_at=now;
    point->peer_slot=peer;
    if (peer) {
        unsigned motion_due=release_time(peer-1)+request.motion_limit;
        unsigned audio_due=release_time(slot)+request.audio_limit;
#ifdef F4_INFO_TRIAL
        unsigned elapsed=audio_clock(now)-audio_job_origin;
        evidence.forecast[slot][layer].audio_cpu_us=elapsed;
        if (mode==DEADLINES_ONLY) {
            point->decision=ulWindowDeadlineCheckpoint(now,motion_due,audio_due);
        } else {
            unsigned left_us;
            if (mode==WHOLE_MODEL_COST)
                left_us=elapsed<request.whole_audio_us ? request.whole_audio_us-elapsed : 0;
            else
                left_us=request.after_layer[layer];
#ifdef F4_CONFIDENCE_GATE
            left_us += ulWindowReportTailCost(request.har_cost);
#endif
            evidence.forecast[slot][layer].supplied_remaining_us=left_us;
            point->decision=ulWindowCheckpoint(now,motion_due,audio_due,request.har_cost,left_us);
        }
#elif defined(F4_KERNEL_TRIAL)
        point->decision=ulWindowCheckpoint(now,motion_due,audio_due,request.har_cost,request.after_layer[layer]);
#else
        if (motion_first(now,motion_due,audio_due,request.har_cost,request.after_layer[layer])) {
            point->decision=2;
            xTaskNotifyGive(motion_task);
        } else point->decision=1;
#endif
    }
    taskEXIT_CRITICAL();
#endif
}

static void worker(void *arg)
{
    unsigned kind=(uintptr_t)arg;
    for (;;) {
        window_wait();
        interrupt_state key=window_lock();
        unsigned next=pending[kind];
        if (!next || active[kind]) finish(115);
        unsigned slot=next-1;
        volatile struct window_result *row=&evidence.windows[slot];
        row->mask=(pending[HAR] ? HAR : 0u) | (pending[ASC] ? ASC : 0u);
#if defined(F4_REPORT_TRIAL) && !defined(F4_KERNEL_TRIAL)
        if (kind == HAR && cached_motion_slot) finish(118);
#endif
#ifdef F4_CONFIDENCE_GATE
        if (kind==HAR && in_gate) finish(119);
#endif
        active[kind]=next;
        pending[kind]=0;
#ifdef F4_KERNEL_TRIAL
        if (kind==ASC) vWindowBeginAudio();
#endif
        row->selected_at=NOW;
#if defined(F4_INFO_TRIAL) || defined(F4_MELDRT)
        if (kind==ASC) audio_job_origin=audio_clock(row->selected_at);
#endif
#ifdef F4_MELDRT
        if (kind==ASC) report_cpu_budget=0;
#endif
        window_unlock(key);
#ifdef F4_CONFIDENCE_GATE
        unsigned fallback_index=0;
        if (kind==ASC) fallback_index=run_gate(slot);
#endif
        replay_window(kind,tensor_bytes+jobs[segment][slot].offset,&row->network);
#ifdef F4_REPORT_TRIAL
        if (kind == ASC) {
            volatile typeof(evidence.report[0]) *report = &evidence.report[slot];
#ifdef F4_CONFIDENCE_GATE
            volatile typeof(evidence.gate[0]) *gate=&evidence.gate[slot];
            volatile const uint32_t *selected=gate->prediction.har_out_bits;
            if (gate->extra) {
                const struct window_desc *cached=&jobs[gate_segment[fallback_index]][gate_slot[fallback_index]];
#else
            if (request.include_motion) {
                const struct window_desc *cached = &jobs[0][slot == 0 ? 0 : 3];
#endif
#ifdef F4_MELDRT
                key=window_lock();
#endif
                if (cached->kind != HAR || active[HAR]) finish(118);
                cached_motion_slot = slot + 1;
#ifdef F4_MELDRT
                window_unlock(key);
#endif
                report->source_id = cached->source_id;
                replay_window(HAR, tensor_bytes + cached->offset, &report->cached_motion);
#ifdef F4_MELDRT
                key=window_lock();
#endif
                cached_motion_slot = 0;
#ifdef F4_MELDRT
                allow_deferred_motion();
                window_unlock(key);
#endif
#ifdef F4_CONFIDENCE_GATE
                volatile const uint32_t *other=report->cached_motion.har_out_bits;
                if (other[highest_class(other)]>selected[highest_class(selected)]) selected=other;
#endif
            }
#ifdef F4_CONFIDENCE_GATE
            gate->final_class=highest_class(selected);
#endif
            report->completed_at = NOW;
#if defined(F4_CONFIDENCE_GATE) && !defined(F4_KERNEL_TRIAL) && !defined(F4_MELDRT)
            if (request.publish) vTaskPrioritySet(NULL,1);
#endif
        }
#endif
        key=window_lock();
        active[kind]=0;
        ++evidence.completed;
#ifdef F4_KERNEL_TRIAL
        if (kind==ASC) vWindowEndAudio(); else vWindowEndMotion();
#elif !defined(F4_MELDRT)
        if (mode==APP_CHECKPOINT && kind==ASC && pending[HAR]) xTaskNotifyGive(motion_task);
#endif
        window_unlock(key);
    }
}

#ifdef F4_MELDRT
static void motion_worker(void *unused) { (void)unused; worker((void *)(uintptr_t)HAR); }
static void report_worker(void *unused) { (void)unused; worker((void *)(uintptr_t)ASC); }
#endif

static int start_workers(void (*control)(void *), void (*report)(void *))
{
#ifdef F4_MELDRT
    tx_task=meldrt_spawn(report,1,1024);
    motion_task=meldrt_spawn(motion_worker,mode==AUDIO_FIXED ? 3 : 2,2304);
    model_task=meldrt_spawn(report_worker,mode==AUDIO_FIXED ? 2 : 3,2304);
    control_task=meldrt_spawn(control,5,1024);
    if (!tx_task || !motion_task || !model_task || !control_task) return 98;
    meldrt_start();
#else
    window_queue=xQueueCreate(8,sizeof(unsigned));
    if (!window_queue || xTaskCreate(report,"report",256,NULL,4,&tx_task)!=pdPASS) return 97;
    unsigned motion_priority=mode==AUDIO_FIXED ? 2 : 3;
    unsigned audio_priority=mode==AUDIO_FIXED ? 3 : 2;
#if defined(F4_CONFIDENCE_GATE) && !defined(F4_KERNEL_TRIAL)
    if (request.publish) { motion_priority=2; audio_priority=1; }
#endif
    if (xTaskCreate(worker,"motion",576,(void *)(uintptr_t)HAR,motion_priority,&motion_task)!=pdPASS ||
        xTaskCreate(worker,"audio",576,(void *)(uintptr_t)ASC,audio_priority,&model_task)!=pdPASS ||
        xTaskCreate(control,"control",256,NULL,1,&control_task)!=pdPASS) return 98;
#ifdef F4_KERNEL_TRIAL
    vWindowBindTasks(model_task,motion_task);
#endif
    __asm volatile("cpsie i" ::: "memory");
    vTaskStartScheduler();
    return 99;
#endif
}
