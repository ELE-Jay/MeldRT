/* TIM2 releases complete prerecorded windows to a worker on the selected native kernel. */
#include <stdint.h>
#include "window_kernel.h"
#include "model_replay.h"
#include "stm32f407zg_platform.h"
#ifdef F4_SCHED_TRIAL
#include "window_policy.h"
enum { MOTION_FIXED=19, AUDIO_FIXED, APP_CHECKPOINT, KERNEL_CHECKPOINT,
       DEADLINES_ONLY, WHOLE_MODEL_COST, STAGE_COST };
#endif

#define REG(a) (*(volatile uint32_t *)(a))
#define TIM(off) REG(0x40000000u + (off))
#define NOW TIM(0x24)
enum { HAR=1, ASC=2, HORIZON=2000000, TX_PERIOD=20000, NFRAME=100, NTRACE=384 };
enum { HAR_SOLO=10, ASC_SOLO, DUAL_NATIVE, DUAL_HISTORY, TX_NATIVE, TX_HISTORY };
enum { SWITCH=1, TIMER_ENTER, TIMER_EXIT, TICK_ENTER, TICK_EXIT };
struct window_desc { unsigned due, kind, source_id, offset, hash; };
#include "window_inputs.h"

#ifdef F4_REPORT_TRIAL
#define MAX_MOTION_GAP 64000u
static volatile unsigned cached_motion_slot;
#else
#define MAX_MOTION_GAP 32000u
#endif

struct request {
    uint32_t magic, id, mode, segment, reserved;
#ifdef F4_LAYER_TRACE
    uint32_t har_cost, asc_cost, after_layer[7];
#endif
#ifdef F4_SCHED_TRIAL
    uint32_t gap_us, motion_limit, audio_limit, har_cost;
#ifdef F4_MELDRT
    uint32_t report_asc_us, uart_reserve_us, unused_estimates[5];
#else
    uint32_t after_layer[7];
#endif
#endif
#ifdef F4_INFO_TRIAL
    uint32_t whole_audio_us;
#endif
#ifdef F4_REPORT_TRIAL
#ifdef F4_CONFIDENCE_GATE
    uint32_t input_index, publish;
#else
    uint32_t include_motion;
#endif
#endif
};
#ifdef F4_ZEPHYR
volatile struct request request __attribute__((section(".noinit"), used));
#else
volatile struct request request __attribute__((section(".request"), used));
#endif
struct window_result {
    uint32_t irq_at, mask, selected_at;
    struct model_record network;
};
struct tx_result { uint32_t start, done, digest; };
struct trace_edge { uint32_t us, tag, who; };
#ifdef F4_LAYER_TRACE
enum { HISTORY_ONLY=16, STAGE_VISIBLE, SWITCH_CONTROL };
struct layer_entry { uint32_t op, begin, end, cpu_elapsed, choice_available, forecast, switched; };
static unsigned active_slot, cpu_start[5], marked_at, model_cpu_total, model_on_cpu;
#endif
volatile struct {
    uint32_t magic, abi, id, mode, segment, device, clock, psc, tick, status, uart_brr;
    uint32_t posted, completed, tx_posted, tx_done, ntrace, lost, cfsr, hfsr, end, focus;
    struct window_result windows[5];
    struct tx_result frames[NFRAME];
    struct trace_edge trace[NTRACE];
#ifdef F4_SCHED_TRIAL
    uint32_t stack_free[2], heap_min, heap_free, deferrals, layers_used[5];
    struct { uint32_t op, begin, end, decision_at, peer_slot, decision; } points[5][7];
#endif
#ifdef F4_INFO_TRIAL
    uint32_t request_echo[12];
    struct { uint32_t audio_cpu_us, supplied_remaining_us; } forecast[5][7];
#endif
#ifdef F4_LAYER_TRACE
    uint32_t model_stack_free_words, har_cost, asc_cost, after_layer[7], layer_count[5];
    struct layer_entry layers[5][7];
#endif
#ifdef F4_REPORT_TRIAL
    uint32_t report_shape;
    struct {
        uint32_t completed_at, source_id, layer_count;
        struct {uint32_t op, begin, end;} layers[4];
        struct model_record cached_motion;
    } report[5];
#endif
#ifdef F4_CONFIDENCE_GATE
    uint32_t input_echo, publish_echo;
    struct {
        uint32_t source, extra, decided, published, final_class, gate_ops;
        struct model_record prediction;
    } gate[5];
#endif
#if defined(F4_MELDRT) && defined(F4_SCHED_TRIAL)
    uint32_t report_cost_echo, uart_reserve_echo;
    struct { uint32_t report_slot, at, remaining, priority; } release_choice[5];
#endif
} evidence;
#ifdef F4_CONFIDENCE_GATE
static volatile unsigned in_gate;
#endif
static unsigned segment, mode, cursor, sent, focus, running;
static volatile unsigned pending[3];
static window_task model_task, tx_task, control_task;
#ifdef F4_UART_IRQ
enum { UART_IRQ = 38, UART_TX_EMPTY = 1u << 7, UART_TX_COMPLETE = 1u << 6 };
#define UART_SR REG(0x40004400u)
#define UART_DR REG(0x40004404u)
#define UART_CR1 REG(0x4000440cu)
static uint32_t uart_frame[4];
static volatile unsigned uart_byte, uart_done;
static void uart_irq(void);
#endif
#ifdef F4_SCHED_TRIAL
static window_task motion_task;
static volatile unsigned active[3];
#ifdef F4_MELDRT
static void notify_motion(irq_wake *wake);
#endif
#endif
#if defined(F4_INFO_TRIAL) || (defined(F4_MELDRT) && defined(F4_SCHED_TRIAL))
static volatile unsigned audio_cpu_us, last_switch_us, audio_running;
static unsigned audio_job_origin;
static unsigned audio_clock(unsigned now)
{
    return audio_cpu_us+(audio_running ? now-last_switch_us : 0);
}
#endif
void irq(void);
#ifndef F4_ZEPHYR
extern uint32_t _stack_top, _bss_begin, _bss_end;
void Reset_Handler(void);
void fault(void);
#if defined(F4_RTX5) || defined(F4_MELDRT)
#define WINDOW_TICK_HANDLER SysTick_Handler
#else
void tick(void);
#define WINDOW_TICK_HANDLER tick
#endif
typedef void (*vector)(void);
__attribute__((section(".vectors"),used)) static const vector vectors[98]={
    [0]=(vector)&_stack_top,[1]=Reset_Handler,[2 ... 97]=fault,
    [11]=WINDOW_SVC,[14]=WINDOW_PEND,[15]=WINDOW_TICK_HANDLER,[16+28]=irq,
#ifdef F4_UART_IRQ
    [16+UART_IRQ]=uart_irq,
#endif
};
#endif

__attribute__((noreturn)) static void finish(unsigned status)
{
    __asm volatile("cpsid i" ::: "memory");
    TIM(0x0c)=0;
    evidence.cfsr=REG(0xe000ed28);
    evidence.hfsr=REG(0xe000ed2c);
    evidence.status=status;
    __asm volatile("dsb; bkpt #0" ::: "memory");
    for (;;) {}
}
#ifndef F4_ZEPHYR
void fault(void) { finish(90); }
#ifdef F4_THREADX
void window_start_failed(unsigned status) { finish(status); }
#endif
__attribute__((naked)) void Reset_Handler(void)
{
    __asm volatile("cpsid i\nldr r0, =_stack_top\nmsr msp, r0\nb boot");
}
#endif

static void trace(unsigned tag, unsigned who)
{
    if (!running) return;
    uint32_t mask;
    __asm volatile("mrs %0, primask\ncpsid i" : "=r"(mask) :: "memory");
    unsigned us=NOW;
#if defined(F4_INFO_TRIAL) || (defined(F4_MELDRT) && defined(F4_SCHED_TRIAL))
    /* Observer and kernel-time estimate use exactly the same switch timestamp.
     * Interrupt handling between switches remains charged to the current task. */
    if (tag==SWITCH) {
        audio_cpu_us=audio_clock(us);
        last_switch_us=us;
        audio_running=(who==1);
    }
#endif
    if (us >= focus-3000 && us < focus+46000) {
        unsigned i=evidence.ntrace;
        if (i<NTRACE) {
            evidence.trace[i]=(struct trace_edge){us,tag,who};
            evidence.ntrace=i+1;
        } else ++evidence.lost;
    }
    __asm volatile("msr primask, %0" :: "r"(mask) : "memory");
}
void sample_task_ready(const void *task) { (void)task; }
void sample_task_switch(const void *task)
{
#ifdef F4_LAYER_TRACE
    if (running) {
        unsigned now=NOW;
        if (model_on_cpu) model_cpu_total+=now-marked_at;
        marked_at=now;
        model_on_cpu=(task==model_task);
    }
#endif
    unsigned who=0;
    if (task && task==model_task) who=1;
#ifdef F4_SCHED_TRIAL
    else if (task && task==motion_task) who=4;
#endif
    else if (task && task==tx_task) who=2;
    else if (task && task==control_task) who=3;
    trace(SWITCH,who);
}
#ifdef F4_ZEPHYR
static unsigned on_systick(void)
{
    unsigned ipsr;
    __asm volatile("mrs %0, ipsr" : "=r"(ipsr));
    return (ipsr&0x1ffu)==15u;
}
void sys_trace_isr_enter_user(void) { if (on_systick()) trace(TICK_ENTER,0); }
void sys_trace_isr_exit_user(void) { if (on_systick()) trace(TICK_EXIT,0); }
#elif !defined(F4_RTX5) && !defined(F4_MELDRT)
void tick(void)
{
    trace(TICK_ENTER,0);
#ifdef F4_RTTHREAD
    window_irq_enter();
#endif
    window_tick();
#ifdef F4_RTTHREAD
    window_irq_leave();
#endif
    trace(TICK_EXIT,0);
}
#endif

static int enabled(unsigned kind)
{
    return mode==HAR_SOLO ? kind==HAR : (mode==ASC_SOLO ? kind==ASC : 1);
}
static unsigned release_time(unsigned index)
{
    const struct window_desc *job=&jobs[segment][index];
#ifdef F4_SCHED_TRIAL
    if (segment==1 && job->kind==HAR) return job->due-16000+request.gap_us;
#endif
    return job->due;
}
static void arm_next(void)
{
    const struct window_desc *list=jobs[segment];
    while (cursor<job_count[segment] && !enabled(list[cursor].kind)) ++cursor;
    unsigned next=cursor<job_count[segment] ? release_time(cursor) : UINT32_MAX;
    if (mode>=TX_NATIVE && sent<NFRAME && (sent+1)*TX_PERIOD<next) next=(sent+1)*TX_PERIOD;
    TIM(0x0c)=0;
    if (next!=UINT32_MAX) {
        TIM(0x34)=next;
        TIM(0x10)=~2u;
        TIM(0x0c)=2u;
        if (NOW>=next) finish(91);
    }
}
void irq(void)
{
    unsigned entry=NOW, due=TIM(0x34);
    trace(TIMER_ENTER,0);
#ifdef F4_RTTHREAD
    window_irq_enter();
#endif
    TIM(0x10)=~2u;
    irq_wake wake=0;
    const struct window_desc *list=jobs[segment];
    while (cursor<job_count[segment] && release_time(cursor)==due) {
        unsigned i=cursor++, kind=list[i].kind;
        if (!enabled(kind)) continue;
        if (pending[kind]) finish(92);
        pending[kind]=i+1;
        evidence.windows[i].irq_at=entry;
        ++evidence.posted;
#ifdef F4_SCHED_TRIAL
#ifdef F4_MELDRT
        if (kind==HAR) notify_motion(&wake);
        else window_signal_isr(model_task,&wake);
#else
        if (kind==ASC || mode!=APP_CHECKPOINT || !active[ASC])
            window_signal_isr(kind==HAR ? motion_task : model_task,&wake);
#endif
#else
        window_signal_isr(model_task,&wake);
#endif
    }
    if (mode>=TX_NATIVE && sent<NFRAME && (sent+1)*TX_PERIOD==due) {
        unsigned seq=sent++;
        if (!window_send_isr(seq,&wake)) finish(93);
        ++evidence.tx_posted;
    }
    arm_next();
#ifdef F4_RTTHREAD
    window_irq_leave();
#endif
    trace(TIMER_EXIT,0);
    window_yield_isr(wake);
}

#ifdef F4_SCHED_TRIAL
#include "window_trial.inc"
#else
/* Called inside a critical section, and returns with that section released. */
static void dispatch(unsigned kind, unsigned mask, interrupt_state state)
{
    unsigned index=pending[kind]-1;
    pending[kind]=0;
    volatile struct window_result *row=&evidence.windows[index];
    row->mask=mask;
    row->selected_at=NOW;
#ifdef F4_LAYER_TRACE
    unsigned parent=active_slot;
    active_slot=index+1;
    cpu_start[index]=model_cpu_total+(NOW-marked_at);
#endif
    window_unlock(state);
    const struct window_desc *desc=&jobs[segment][index];
    replay_window(kind,tensor_bytes+desc->offset,&row->network);
#ifdef F4_LAYER_TRACE
    active_slot=parent;
#endif
    ++evidence.completed;
}

#ifdef F4_LAYER_TRACE
void layer_completed(unsigned op, uint32_t entered, uint32_t left)
{
    if (!active_slot) return;
    unsigned i=active_slot-1;
    unsigned layer=evidence.layer_count[i]++;
    if (layer>=7) finish(110);
    volatile struct layer_entry *point=&evidence.layers[i][layer];
    point->op=op; point->begin=entered; point->end=left;
    interrupt_state state=window_lock();
    unsigned elapsed=model_cpu_total+(NOW-marked_at)-cpu_start[i];
    point->cpu_elapsed=elapsed;
    if (mode<HISTORY_ONLY || jobs[segment][i].kind!=ASC || !pending[HAR] || layer==6) {
        window_unlock(state);
        return;
    }
    point->choice_available=1;
    unsigned remaining=elapsed<request.asc_cost ? request.asc_cost-elapsed : 0;
    if (mode==STAGE_VISIBLE) remaining=request.after_layer[layer];
    point->forecast=remaining;
    if (mode==SWITCH_CONTROL || remaining>request.har_cost) {
        point->switched=1;
        dispatch(HAR,HAR,state);
    } else window_unlock(state);
}
#endif

static void process_models(void *unused)
{
    (void)unused;
    for (;;) {
        window_wait();
        for (;;) {
            interrupt_state state=window_lock();
            unsigned mask=(pending[HAR]?HAR:0u) | (pending[ASC]?ASC:0u);
            if (!mask) { window_unlock(state); break; }
            unsigned kind=mask;
            if (mask==(HAR|ASC)) {
                int by_history=(mode==DUAL_HISTORY || mode>=TX_HISTORY);
                kind=by_history && HAR_HISTORY_US<ASC_HISTORY_US ? HAR : ASC;
            }
            dispatch(kind,mask,state);
        }
    }
}
#endif

#ifdef F4_UART_IRQ
static void uart_irq(void)
{
    unsigned status = UART_SR;
    unsigned enabled = UART_CR1;
    if (status & enabled & UART_TX_EMPTY) {
        UART_DR = ((const uint8_t *)uart_frame)[uart_byte++];
        if (uart_byte == sizeof uart_frame) {
            UART_CR1 = (enabled & ~UART_TX_EMPTY) | UART_TX_COMPLETE;
        }
    } else if (status & enabled & UART_TX_COMPLETE) {
        UART_CR1 = enabled & ~UART_TX_COMPLETE;
        uart_done = NOW;
        irq_wake wake = 0;
        window_signal_isr(tx_task, &wake);
        window_yield_isr(wake);
    }
}
#endif

static void transmit(void *unused)
{
    (void)unused;
    unsigned seq;
    for (;;) {
        if (!window_receive(&seq)) continue;
        volatile struct tx_result *row=&evidence.frames[seq];
        uint32_t frame[4]={0x31465053,seq,(seq+1)*TX_PERIOD,2166136261u};
        const uint8_t *bytes=(const uint8_t *)frame;
        row->start=NOW;
        for (unsigned i=0;i<12;++i) frame[3]=(frame[3]^bytes[i])*16777619u;
#ifdef F4_UART_IRQ
        for (unsigned i=0;i<4;++i) uart_frame[i]=frame[i];
        uart_done=0;
        uart_byte=0;
        __asm volatile("" ::: "memory");
        UART_CR1 |= UART_TX_EMPTY;
        window_wait();
        if (!uart_done || uart_byte != sizeof uart_frame) finish(121);
        row->done=uart_done;
#else
        for (unsigned i=0;i<sizeof(frame);++i) iotosbench_f407_uart_putc((char)bytes[i]);
        while (!(REG(0x40004400)&(1u<<6))) {}
        row->done=NOW;
#endif
        row->digest=frame[3];
        ++evidence.tx_done;
    }
}

static void controller(void *unused)
{
    (void)unused;
    *(volatile uint8_t *)(0xe000e400+28)=0x60;
    REG(0xe000e280)=1u<<28;
    REG(0xe000e100)=1u<<28;
    NOW=0;
    arm_next();
    running=1;
    TIM(0)=1;
    do {
        window_sleep(10);
        if (NOW>HORIZON+250000) finish(94);
    } while (NOW<HORIZON || TIM(0x0c) || evidence.completed!=evidence.posted ||
             evidence.tx_done!=evidence.tx_posted);
    evidence.end=NOW;
#ifdef F4_SCHED_TRIAL
#ifdef F4_MELDRT
    evidence.stack_free[0]=meldrt_stack_free_words(motion_task);
    evidence.stack_free[1]=meldrt_stack_free_words(model_task);
#else
    evidence.stack_free[0]=uxTaskGetStackHighWaterMark(motion_task);
    evidence.stack_free[1]=uxTaskGetStackHighWaterMark(model_task);
    evidence.heap_min=xPortGetMinimumEverFreeHeapSize();
    evidence.heap_free=xPortGetFreeHeapSize();
#ifdef F4_KERNEL_TRIAL
    evidence.deferrals=ulWindowDeferrals();
#endif
#endif
#endif
#ifdef F4_LAYER_TRACE
    evidence.model_stack_free_words=window_stack_free(model_task);
#endif
    finish(1);
}

__attribute__((used,noinline,noreturn)) void boot(void)
{
#ifndef F4_ZEPHYR
    for (volatile uint32_t *p=&_bss_begin;p<&_bss_end;++p) *p=0;
    REG(0xe000ed08)=(uintptr_t)vectors;
    REG(0xe000ed88)|=15u<<20;
    __asm volatile("dsb; isb" ::: "memory");
    iotosbench_f407_clock_init();
#endif
    REG(0x40023840)|=1u;
    (void)REG(0x40023840);
    TIM(0)=0; TIM(0x0c)=0; TIM(0x28)=83; TIM(0x2c)=UINT32_MAX; TIM(0x14)=1; TIM(0x10)=0;
    evidence.magic=request.magic;
    evidence.abi=2; evidence.id=request.id;
    mode=evidence.mode=request.mode; segment=evidence.segment=request.segment;
    evidence.device=REG(0xe0042000); evidence.clock=WINDOW_CLOCK;
    evidence.psc=TIM(0x28); evidence.tick=WINDOW_TICK;
    unsigned last_mode=TX_HISTORY;
#ifdef F4_SCHED_TRIAL
    last_mode=KERNEL_CHECKPOINT;
#ifdef F4_REPORT_TRIAL
#ifdef F4_CONFIDENCE_GATE
    if (request.input_index>=4 || request.publish>1 || (mode==STAGE_COST && !request.publish)) finish(116);
    evidence.input_echo=request.input_index;
    evidence.publish_echo=request.publish;
#else
    if (request.include_motion > 1) finish(116);
    evidence.report_shape=request.include_motion;
#endif
#endif

#ifdef F4_INFO_TRIAL
    last_mode=STAGE_COST;
    if (mode<DEADLINES_ONLY || mode>STAGE_COST || segment!=1 ||
        (mode==DEADLINES_ONLY ? request.har_cost!=0 : !request.har_cost) ||
        ((mode==WHOLE_MODEL_COST)!=(request.whole_audio_us!=0))) finish(112);
    evidence.request_echo[0]=request.gap_us;
    evidence.request_echo[1]=request.motion_limit;
    evidence.request_echo[2]=request.audio_limit;
    evidence.request_echo[3]=request.har_cost;
    for (unsigned i=0;i<7;++i) {
        evidence.request_echo[4+i]=request.after_layer[i];
        if (mode!=STAGE_COST && request.after_layer[i]) finish(113);
    }
    evidence.request_echo[11]=request.whole_audio_us;
#elif defined(F4_KERNEL_TRIAL)
    if (mode!=KERNEL_CHECKPOINT) finish(112);
#elif defined(F4_MELDRT)
    last_mode=AUDIO_FIXED;
    if (mode<MOTION_FIXED || mode>AUDIO_FIXED || (request.publish && mode!=MOTION_FIXED) ||
        request.report_asc_us==0 || request.report_asc_us>100000u || request.uart_reserve_us>20000u)
        finish(112);
    for (unsigned i=0;i<5;++i) if (request.unused_estimates[i]) finish(113);
    evidence.report_cost_echo=request.report_asc_us;
    evidence.uart_reserve_echo=request.uart_reserve_us;
#else
    if (mode<MOTION_FIXED || mode>APP_CHECKPOINT) finish(112);
#endif
    if ((!request.har_cost && mode!=DEADLINES_ONLY) || !request.motion_limit || !request.audio_limit ||
        (segment==0 ? request.gap_us!=0 : request.gap_us>MAX_MOTION_GAP)) finish(113);
#endif
#ifdef F4_LAYER_TRACE
    last_mode=SWITCH_CONTROL;
    evidence.har_cost=request.har_cost; evidence.asc_cost=request.asc_cost;
    for (unsigned i=0;i<7;++i) evidence.after_layer[i]=request.after_layer[i];
    if (mode>=HISTORY_ONLY && (!request.har_cost || !request.asc_cost)) finish(111);
#endif
    if (request.magic!=0x53463431 || segment>1 || mode<HAR_SOLO || mode>last_mode) finish(95);
    focus=evidence.focus=focus_at[segment];
    unsigned network=mode==HAR_SOLO ? HAR_ONLY : (mode==ASC_SOLO ? ASC_ONLY : BOTH_MODELS);
    unsigned error=models_init(network);
    if (error) finish(error);
    if (!recorded_quantization_matches(RECORDED_ASC_SCALE,RECORDED_ASC_ZERO)) finish(96);
    if (mode>=TX_NATIVE) {
        iotosbench_f407_uart_init();
        evidence.uart_brr=REG(0x40004408);
#ifdef F4_UART_IRQ
        *(volatile uint8_t *)(0xe000e400+UART_IRQ)=0x60;
        REG(0xe000e284)=1u<<(UART_IRQ-32);
        REG(0xe000e104)=1u<<(UART_IRQ-32);
#endif
    }
#ifdef F4_SCHED_TRIAL
    finish(start_workers(controller,transmit));
#else
    finish(window_start(process_models,&model_task,controller,&control_task,
                        mode>=TX_NATIVE ? transmit : 0,&tx_task));
#endif
}

#ifdef F4_ZEPHYR
int main(void)
{
    boot();
}
#endif
