/* Buffered activity + acoustic report. A low-confidence first motion window
 * requests a second motion inference; classification uses the more confident
 * of the two. Both acoustic reports use this exact same entry point. */
static const unsigned gate_segment[4]={0,0,1,1};
static const unsigned gate_slot[4]={0,2,1,2};

static uint32_t highest_class(volatile const uint32_t *scores)
{
    /* Valid softmax scores are nonnegative IEEE binary32. Their unsigned
     * bit patterns preserve numeric order; ties retain the first class. */
    unsigned best=0;
    for (unsigned i=1;i<5;++i) if (scores[i]>scores[best]) best=i;
    return best;
}

static unsigned run_gate(unsigned slot)
{
    unsigned index=request.input_index ^ (slot!=0);
    const struct window_desc *input=&jobs[gate_segment[index]][gate_slot[index]];
    volatile typeof(evidence.gate[0]) *gate=&evidence.gate[slot];
#ifdef F4_MELDRT
    interrupt_state key=window_lock();
#endif
    if (active[HAR] || input->kind!=HAR) finish(119);
    in_gate=1;
#ifdef F4_MELDRT
    window_unlock(key);
#endif
    gate->source=input->source_id;
    replay_window(HAR,tensor_bytes+input->offset,&gate->prediction);
#ifndef F4_MELDRT
    in_gate=0;
#endif
    unsigned label=highest_class(gate->prediction.har_out_bits);
    gate->extra=gate->prediction.har_out_bits[label]<0x3f4ccccdu; /* 0.80f */
    gate->decided=NOW;
#ifdef F4_MELDRT
    key=window_lock();
    if (request.publish) {
        publish_report_budget(gate->extra);
        gate->published=NOW;
    }
    in_gate=0;
    allow_deferred_motion();
    window_unlock(key);
#else
    if (request.publish) {
#ifdef F4_KERNEL_TRIAL
        vWindowSetReportTail(gate->extra);
#else
        /* UART stays at 4; in this arm periodic motion runs at 2. */
        vTaskPrioritySet(NULL,gate->extra && request.audio_limit<=38000 ? 3 : 1);
#endif
        gate->published=NOW;
    }
#endif
    return index^1u;
}
