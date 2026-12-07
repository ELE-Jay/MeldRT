"""Exercise the Zephyr joint-scheduling glue with a small native queue stand-in."""

import argparse
from pathlib import Path
import subprocess
import tempfile


FIXTURE = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#define ARRAY_SIZE(x) (sizeof(x) / sizeof((x)[0]))
#define MAX(a, b) ((a) > (b) ? (a) : (b))
#define MIN(a, b) ((a) < (b) ? (a) : (b))
#define MELDRT_REPORT_PRIORITY 3
#define MELDRT_PEER_PRIORITY 4
#define MELDRT_DEFERRED_PRIORITY 5
#define K_USER (1U << 2)
struct k_thread {
    bool ready;
    struct { int prio; unsigned sched_locked, user_options; } base;
};
typedef struct k_thread *k_tid_t;
typedef int k_spinlock_key_t;
#include "meldrt_joint.h"

static bool user_context, isr_context, held;
static unsigned switches;
static int _sched_spinlock;
static uint64_t now;
static k_tid_t _current;
static struct { k_tid_t owner; } meldrt_window;
static bool k_is_user_context(void) { return user_context; }
static bool k_is_in_isr(void) { return isr_context; }
static int64_t k_uptime_ticks(void) { return now / 1000; }
static uint64_t k_us_to_ticks_ceil64(uint64_t us) { return (us + 999) / 1000; }
static uint32_t k_cycle_get_32(void) { return (uint32_t)now; }
static uint32_t k_cyc_to_us_floor32(uint32_t cycles) { return cycles; }
static bool z_is_thread_queued(k_tid_t t) { return t->ready; }
static int k_spin_lock(int *lock) { assert(lock == &_sched_spinlock && !held); held = true; return 1; }
static void k_spin_unlock(int *lock, int key) { assert(lock == &_sched_spinlock && held && key); held = false; }
static void z_reschedule(int *lock, int key) { ++switches; k_spin_unlock(lock, key); }
static bool thread_prio_set_locked(k_tid_t t, int prio, bool allow_coop_preemption)
{
    assert(held && !allow_coop_preemption);
    t->base.prio = prio;
    return t->ready;
}

#include "meldrt_joint.inc"

int main(void)
{
    struct k_thread controller = {true, {2, 0, 0}}, report = {true, {3, 0, 0}}, peer = {false, {4, 0, 0}};
    struct meldrt_joint_plan rp = {510000, {300000, 180000}, {{20000, 180000}, {190000, 150000}}, {0, 0}};
    struct meldrt_joint_plan pp = {475000, {190000, 10000}, {{190000, 10000}, {190000, 10000}}, {0, 0}};
    _current = &controller;
    assert(meldrt_joint_admit(&report, &peer, 1, &rp, &pp, 300000, 0, false) == 0);
    assert(z_impl_k_meldrt_joint_stage(1, 0) == -EPERM);
    _current = &report;
    user_context = true;
    assert(meldrt_joint_finish(1) == -EPERM);
    assert(meldrt_joint_serial_update(1, 0, NULL) == -EPERM);
    assert(meldrt_joint_serial_queue(1, 0, 1000, NULL) == -EPERM);
    assert(meldrt_joint_pick_frame(1, 4, NULL) == -EPERM);
    struct meldrt_joint_frame_set frames = {.ready = 1};
    assert(meldrt_joint_pick_stream_frame(frames) == -EPERM);
    struct meldrt_joint_wire_costs wire = {.now_us = 10, .remaining_us = {50, 20}};
    assert(meldrt_joint_pick_feasible_stream_frame(frames, wire) == -EPERM);
    assert(meldrt_joint_uart_burst_count(4, 16667, 100000, 200000, 300000) == 1);
    assert(meldrt_joint_serial_expect(1, 1000) == -EPERM);
    assert(meldrt_joint_enable_reservation(1, 1000) == -EPERM);
    assert(meldrt_joint_enable_early_peer(1, 1000) == -EPERM);
    assert(meldrt_joint_enable_branch_lookahead(1, 1000) == -EPERM);
    assert(meldrt_joint_background_window(1, 1000) == 0);
    assert(meldrt_joint_commit_early_peer(1) == -EPERM);
    assert(meldrt_joint_resume_report_prefix(1, 120000, 53000) == -EPERM);
    assert(meldrt_joint_grant_successor(1, (struct meldrt_joint_checkpoint){0}) == -EPERM);
    assert(meldrt_joint_grant_released_successor(1, (struct meldrt_joint_checkpoint){0}, true) == -EPERM);
    assert(meldrt_joint_pick_slack_stream_frame(frames, wire, 0, 10000) == -EPERM);
    assert(meldrt_joint_pick_record_stream_frame(frames, wire, 10000) == -EPERM);
    assert(meldrt_joint_reserve_successor(1, (struct meldrt_joint_checkpoint){0}, 1000) == -EPERM);
    assert(meldrt_joint_previous_frame_delay(1, 100, 10000, 300) == 0);
    assert(meldrt_joint_commit_successor(1, 2) == -EPERM);
    assert(meldrt_joint_arrival_lag(1, 1000) == -EPERM);
    assert(meldrt_joint_observe_prefix(1, 1000) == -EPERM);
    assert(z_impl_k_meldrt_joint_stage(2, 0) == -EINVAL);
    assert(z_impl_k_meldrt_joint_stage(1, 2) == -EINVAL);
    assert(z_impl_k_meldrt_joint_begin(1) == -EINVAL);
    assert(z_impl_k_meldrt_joint_stage(1, 0) == 0);
    assert(z_impl_k_meldrt_joint_stage(1, 0) == -EALREADY);
    assert(report.base.prio == 3 && !switches);
    k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
    peer.ready = true;
    joint_ready_locked(&peer);
    k_spin_unlock(&_sched_spinlock, key);
    assert(report.base.prio == 5);
    isr_context = true;
    assert(meldrt_joint_serial_update(0, 0, NULL) == -EINVAL);
    assert(meldrt_joint_serial_queue(1, 0, 2000001, NULL) == -ERANGE);
    assert(meldrt_joint_serial_update(1, 0, NULL) == 0);
    assert(report.base.prio == 3 && switches == 1);
    assert(meldrt_joint_serial_update(1, 300000, NULL) == 0);
    assert(report.base.prio == 5 && switches == 2);
    assert(meldrt_joint_serial_update(1, 0, &report) == -EINVAL);
    isr_context = false;
    _current = &peer;
    assert(z_impl_k_meldrt_joint_stage(1, 0) == 0);
    assert(z_impl_k_meldrt_joint_begin(1) == 0);
    assert(z_impl_k_meldrt_joint_begin(1) == -EALREADY);
    isr_context = true;
    assert(meldrt_joint_pick_frame(1, 2, NULL) == -EINVAL);
    assert(meldrt_joint_pick_frame(1, 4, NULL) == 2);
    assert(meldrt_joint_pick_frame(2, 4, NULL) == -EINVAL);
    assert(meldrt_joint_serial_update(1, 0, &peer) == 0);
    assert(meldrt_joint_serial_update(1, 0, &peer) == -EALREADY);
    assert(meldrt_joint_pick_frame(1, 6, NULL) == 1);
    assert(report.base.prio == 5 && switches == 2);
    isr_context = user_context = false;
    _current = &controller;
    assert(meldrt_joint_finish(1) == 0 && report.base.prio == 3);
    assert(meldrt_joint_pick_stream_frame(frames) == 0);
    frames.ready = 3;
    frames.due_us[0] = 40;
    frames.due_us[1] = 45;
    assert(meldrt_joint_pick_feasible_stream_frame(frames, wire) == 1);
    wire.now_us = 26;
    assert(meldrt_joint_pick_feasible_stream_frame(frames, wire) == 0);
    assert(meldrt_joint_admit(&report, &peer, 1, &rp, &pp, 300000, 0, false) == -EINVAL);
    assert(meldrt_joint_admit(&report, &peer, 2, &rp, &pp, 300000, 0, false) == 0);
    _current = &report;
    assert(z_impl_k_meldrt_joint_stage(2, 1) == 0 && report.base.prio == 3);
    assert(meldrt_joint_finish(2) == 0);
    assert(meldrt_joint_admit(&report, &peer, 3, &rp, &pp, 0, 0, false) == 0);
    now += UINT64_C(1) << 32;
    assert(z_impl_k_meldrt_joint_stage(3, 1) == -ETIMEDOUT);
    assert(meldrt_joint_finish(3) == 0 && !held);
    _current = &controller;
    report.base.user_options = K_USER;
    assert(meldrt_joint_admit(&report, &peer, 4, &rp, &pp, 0, 0, true) == -EPERM);
    report.base.user_options = 0;
    assert(meldrt_joint_admit(&report, &peer, 4, &rp, &pp, 0, 16000, true) == 0);
    _current = &report;
    now += 90000;
    assert(z_impl_k_meldrt_joint_stage(4, 1) == 0 && joint.observed_cpu_us == 90000);
    assert(meldrt_joint_serial_expect(5, 9000) == -EINVAL);
    assert(meldrt_joint_serial_expect(4, 9000) == 0);
    uint32_t retry_us = 0;
    assert(meldrt_joint_pick_frame(4, 4, &retry_us) == 2 && retry_us == 9000);
    now += 9000;
    assert(meldrt_joint_pick_frame(4, 4, &retry_us) == 2 && retry_us == 0);
    _current = &controller;
    assert(meldrt_joint_finish(4) == 0 && !held);
    assert(meldrt_joint_admit(&report, &peer, 5, &rp, &pp, 0, 16000, true) == 0);
    assert(meldrt_joint_arrival_lag(5, 450000) == 0);
    assert(meldrt_joint_arrival_lag(5, 1) == -EINVAL);
    assert(meldrt_joint_enable_reservation(5, 1000) == 0);
    _current = &peer;
    now += 10000;
    assert(z_impl_k_meldrt_joint_stage(5, 0) == 0);
    assert(z_impl_k_meldrt_joint_begin(5) == 0);
    assert(meldrt_joint_serial_expect(5, 2000) == 0);
    assert(meldrt_joint_frame_delay(5, 0, 16000) == 4000);
    now += 4000;
    assert(meldrt_joint_frame_delay(5, 0, 16000) == 0);
    _current = &controller;
    assert(meldrt_joint_finish(5) == 0 && !held);
    assert(meldrt_joint_admit(&report, &peer, 6, &rp, &pp, 0, 16000, true) == 0);
    assert(meldrt_joint_arrival_lag(6, 40000) == 0);
    assert(meldrt_joint_observe_prefix(6, 25000) == -EPERM);
    _current = &report;
    assert(meldrt_joint_observe_prefix(5, 25000) == -EINVAL);
    assert(meldrt_joint_observe_prefix(6, 25000) == 0);
    assert(meldrt_joint_observe_prefix(6, 27000) == -EINVAL);
    assert(z_impl_k_meldrt_joint_stage(6, 1) == 0 && joint.observed_cpu_us == 25000);
    _current = &controller;
    assert(meldrt_joint_finish(6) == 0 && !held);

    struct meldrt_joint_plan first = {100000, {45000, 10000}, {{0, 10000}, {15000, 10000}}, {0, 1}};
    struct meldrt_joint_plan independent = {33000, {20000, 5000}, {{20000, 5000}, {20000, 5000}}, {1, 1}};
    peer.ready = false;
    assert(meldrt_joint_admit(&report, &peer, 7, &first, &independent, 0, 16000, true) == 0);
    assert(meldrt_joint_enable_early_peer(7, 30000) == -EINVAL);
    assert(meldrt_joint_arrival_lag(7, 0) == 0);
    assert(meldrt_joint_enable_early_peer(7, 30001) == -EINVAL);
    assert(meldrt_joint_enable_early_peer(7, 30000) == 0);
    now += 5000;
    key = k_spin_lock(&_sched_spinlock);
    peer.ready = true;
    joint_ready_locked(&peer);
    k_spin_unlock(&_sched_spinlock, key);
    assert(report.base.prio == 5 && joint.early_peer_selected);
    assert(meldrt_joint_commit_early_peer(7) == -EINVAL);
    _current = &peer;
    assert(z_impl_k_meldrt_joint_stage(7, 0) == 0);
    assert(z_impl_k_meldrt_joint_begin(7) == 0);
    now += 20000;
    assert(meldrt_joint_serial_update(7, 0, &peer) == 0);
    assert(report.base.prio == 5);
    assert(meldrt_joint_commit_early_peer(6) == -EINVAL);
    assert(meldrt_joint_commit_early_peer(7) == 0 && report.base.prio == 3);
    assert(meldrt_joint_commit_early_peer(7) == -EINVAL);
    _current = &report;
    now += 25000;
    assert(z_impl_k_meldrt_joint_stage(7, 1) == 0 && joint.observed_cpu_us == 30000);
    _current = &controller;
    assert(meldrt_joint_finish(7) == 0 && !held);

    /* Leave the report first when the peer can wait without missing its deadline. */
    independent.deadline_us = 80000;
    peer.ready = false;
    assert(meldrt_joint_admit(&report, &peer, 8, &first, &independent, 0, 16000, true) == 0);
    assert(meldrt_joint_arrival_lag(8, 0) == 0);
    assert(meldrt_joint_enable_early_peer(8, 30000) == 0);
    now += 5000;
    key = k_spin_lock(&_sched_spinlock);
    peer.ready = true;
    joint_ready_locked(&peer);
    k_spin_unlock(&_sched_spinlock, key);
    assert(report.base.prio == 3 && !joint.early_peer_selected);
    assert(meldrt_joint_finish(8) == 0 && !held);

    first = (struct meldrt_joint_plan){375001, {69000, 75000}, {{0, 75000}, {46000, 75000}}, {0, 2}};
    independent = (struct meldrt_joint_plan){110000, {93000, 33334}, {{93000, 33334}, {93000, 33334}}, {4, 4}};
    assert(meldrt_joint_admit(&report, &peer, 9, &first, &independent, 0, 16667, true) == 0);
    assert(meldrt_joint_arrival_lag(9, 0) == 0);
    _current = &peer;
    assert(z_impl_k_meldrt_joint_stage(9, 0) == 0 && z_impl_k_meldrt_joint_begin(9) == 0);
    assert(meldrt_joint_serial_update(9, 0, &peer) == 0);
    _current = &report;
    assert(z_impl_k_meldrt_joint_stage(9, 1) == 0 && z_impl_k_meldrt_joint_begin(9) == 0);
    now += 139000;
    struct meldrt_joint_checkpoint checkpoint = {11, 131000, 268500, 23000, 93000, 33334, 0, 0};
    assert(meldrt_joint_grant_successor(9, checkpoint) == -EINVAL);
    checkpoint.successor = 10;
    assert(meldrt_joint_grant_released_successor(9, checkpoint, true) == -EPERM);
    _current = &controller;
    checkpoint.release_us = 140000;
    assert(meldrt_joint_grant_released_successor(9, checkpoint, true) == 0);
    checkpoint.release_us = 131000;
    _current = &report;
    assert(meldrt_joint_grant_successor(9, checkpoint) == 1);
    assert(meldrt_joint_grant_successor(9, checkpoint) == -EINVAL);
    assert(meldrt_joint_finish(9) == -EBUSY);
    assert(meldrt_joint_commit_successor(9, 10) == -EPERM);
    _current = &peer;
    assert(meldrt_joint_commit_successor(9, 11) == -EINVAL);
    assert(meldrt_joint_commit_successor(9, 10) == 0);
    assert(meldrt_joint_commit_successor(9, 10) == -EINVAL);
    _current = &controller;
    assert(meldrt_joint_finish(9) == 0);
    assert(meldrt_joint_admit(&report, &peer, 11, &first, &independent, 0, 16667, true) == -EINVAL);
    assert(meldrt_joint_admit(&report, &peer, 10, &first, &independent, 0, 16667, true) == 0);
    assert(joint.state[1] == JOINT_QUEUED && meldrt_joint_arrival_lag(10, 245000) == 0);
    assert(meldrt_joint_finish(10) == 0 && !held);

    independent = (struct meldrt_joint_plan){210166, {150000, 50000}, {{150000, 50000}, {150000, 50000}}, {6, 6}};
    assert(meldrt_joint_admit(&report, &peer, 11, &first, &independent, 0, 16667, true) == 0);
    assert(meldrt_joint_arrival_lag(11, 0) == 0 && meldrt_joint_enable_reservation(11, 2000) == 0);
    _current = &peer;
    assert(z_impl_k_meldrt_joint_stage(11, 0) == 0 && z_impl_k_meldrt_joint_begin(11) == 0);
    now += 145000;
    assert(meldrt_joint_serial_expect(11, 12000) == 0);
    assert(meldrt_joint_previous_frame_delay(11, 16667, 324334, 50000) == 13166);
    user_context = true;
    assert(meldrt_joint_previous_frame_delay(11, 16667, 324334, 50000) == 0);
    user_context = false;
    assert(meldrt_joint_previous_frame_delay(11, 16667, 262165, 50000) == 0);
    assert(meldrt_joint_finish(11) == 0 && !held);

    _current = &controller;
    assert(meldrt_joint_admit(&report, &peer, 12, &first, &independent, 0, 16667, true) == 0);
    assert(meldrt_joint_serial_needs_backlog(12));
    assert(!meldrt_joint_serial_needs_backlog(11));
    assert(meldrt_joint_enable_incremental(11) == -EINVAL);
    user_context = true;
    assert(!meldrt_joint_serial_needs_backlog(12));
    assert(meldrt_joint_enable_incremental(12) == -EPERM);
    user_context = false;
    assert(meldrt_joint_enable_incremental(12) == 0);
    _current = &peer;
    assert(meldrt_joint_serial_expect_record(12, 10000, 20000) == -EINVAL);
    assert(z_impl_k_meldrt_joint_stage(12, 0) == 0 && z_impl_k_meldrt_joint_begin(12) == 0);
    assert(!meldrt_joint_serial_needs_backlog(12));
    assert(meldrt_joint_enable_incremental(12) == -EINVAL);
    assert(meldrt_joint_serial_expect_record(12, 10000, 50001) == -EINVAL);
    assert(meldrt_joint_serial_expect_record(12, 10000, 20000) == 0 && joint.serial_unpublished_us == 20000);
    assert(meldrt_joint_serial_queue(12, 0, 0, &peer) == 0 && joint.serial_unpublished_us == 0);
    _current = &controller;
    assert(meldrt_joint_finish(12) == 0 && !held);

    struct meldrt_joint_plan batch = {180000, {100000, 16668}, {{0, 16668}, {50000, 16668}}, {0, 2}};
    struct meldrt_joint_plan alarm = {121000, {30000, 33334}, {{30000, 33334}, {30000, 33334}}, {1, 1}};
    peer.ready = false;
    assert(meldrt_joint_admit(&report, &peer, 13, &batch, &alarm, 0, 16667, true) == 0);
    assert(meldrt_joint_enable_incremental(13) == 0);
    now += 30000;
    _current = &report;
    assert(z_impl_k_meldrt_joint_stage(13, 1) == 0 && z_impl_k_meldrt_joint_begin(13) == 0);
    now += 30000;
    assert(meldrt_joint_report_progress(13, 1, 25000, 0, 0) == 0);
    peer.ready = true;
    assert(meldrt_joint_report_progress(12, 1, 25000, 0, 0) == -EINVAL);
    assert(meldrt_joint_report_progress(13, 0, 25000, 0, 0) == -EINVAL);
    user_context = true;
    assert(meldrt_joint_report_progress(13, 1, 25000, 0, 0) == -EPERM);
    user_context = false;
    unsigned before_handoff = switches;
    assert(meldrt_joint_report_progress(13, 1, 25000, 0, 0) == 1 && switches == before_handoff + 1);
    assert(meldrt_joint_report_progress(13, 1, 25000, 0, 0) == 0);
    assert(report.base.prio == MELDRT_DEFERRED_PRIORITY && peer.base.prio == MELDRT_PEER_PRIORITY);
    _current = &controller;
    assert(meldrt_joint_finish(13) == 0 && report.base.prio == MELDRT_REPORT_PRIORITY && !held);

    peer.ready = false;
    assert(meldrt_joint_admit(&report, &peer, 14, &batch, &alarm, 0, 16667, true) == 0);
    assert(meldrt_joint_enable_incremental(14) == 0);
    assert(meldrt_joint_enable_reservation(14, 2000) == 0);
    now += 30000;
    _current = &report;
    assert(z_impl_k_meldrt_joint_stage(14, 1) == 0 && z_impl_k_meldrt_joint_begin(14) == 0);
    now += 25000;
    assert(meldrt_joint_serial_expect_record(14, 25000, 16668) == 0);
    now += 5000;
    assert(meldrt_joint_preempt_at_peer_release(14, 0, 0, 0) == -EINVAL);
    _current = &controller;
    assert(meldrt_joint_preempt_at_peer_release(13, 0, 0, 0) == -EINVAL);
    user_context = true;
    assert(meldrt_joint_preempt_at_peer_release(14, 0, 0, 0) == -EPERM);
    user_context = false;
    assert(meldrt_joint_preempt_at_peer_release(14, 0, 0, 0) == 1);
    assert(meldrt_joint_preempt_at_peer_release(14, 0, 0, 0) == 0);
    assert(meldrt_joint_finish(14) == 0 && report.base.prio == MELDRT_REPORT_PRIORITY && !held);

    peer.ready = false;
    assert(meldrt_joint_admit(&report, &peer, 15, &batch, &alarm, 0, 16667, true) == 0);
    assert(meldrt_joint_arrival_lag(15, 0) == 0);
    assert(meldrt_joint_enable_branch_lookahead(15, 50000) == 0);
    assert(meldrt_joint_enable_incremental(15) == 0);
    assert(meldrt_joint_enable_reservation(15, 2000) == 0);
    _current = &report;
    now += 20000;
    assert(meldrt_joint_serial_expect(15, 10000) == 0);
    user_context = true;
    assert(meldrt_joint_first_ready_delay(15, 16667, 250000, 33334) == 0);
    user_context = false;
    assert(meldrt_joint_first_ready_delay(14, 16667, 250000, 33334) == 0);
    assert(meldrt_joint_first_ready_delay(15, 16667, 250000, 33334) == 12000);
    assert(meldrt_joint_first_ready_delay(15, 16667, 250000, 33334) == 0);
    assert(z_impl_k_meldrt_joint_stage(15, 1) == 0 && joint.serial_forecaster == NULL);
    _current = &controller;
    assert(meldrt_joint_finish(15) == 0 && !held);

    /* Both threads can still be ready when their preceding epoch completes.
     * A delayed peer has no work in the new epoch until the controller opens
     * its gate, even if the old peer epilogue has yet to run.
     */
    report.ready = peer.ready = true;
    assert(meldrt_joint_admit(&report, &peer, 16, &rp, &pp, 300000, 0, true) == 0);
    assert(meldrt_joint_arrival_lag(16, 0) == 0);
    assert(meldrt_joint_set_peer_released(16, false) == 0);
    now += 25000;
    _current = &peer;
    assert(z_impl_k_meldrt_joint_stage(16, 0) == -EAGAIN);
    _current = &report;
    assert(z_impl_k_meldrt_joint_stage(16, 0) == 0);
    assert(report.base.prio == MELDRT_REPORT_PRIORITY);
    assert(meldrt_joint_set_peer_released(16, true) == -EINVAL);
    _current = &controller;
    assert(meldrt_joint_set_peer_released(15, true) == -EINVAL);
    assert(meldrt_joint_set_peer_released(16, true) == 0);
    assert(meldrt_joint_serial_update(16, 300000, NULL) == 0);
    assert(report.base.prio == MELDRT_DEFERRED_PRIORITY);
    assert(meldrt_joint_finish(16) == 0 && !held);

    first = (struct meldrt_joint_plan){500000, {60000, 10000}, {{0, 10000}, {30000, 10000}}, {0, 3}};
    independent = (struct meldrt_joint_plan){316000, {30000, 300000},
                                            {{30000, 300000}, {30000, 300000}}, {3, 3}};
    peer.ready = false;
    assert(meldrt_joint_admit(&report, &peer, 17, &first, &independent, 0, 10000, true) == 0);
    assert(meldrt_joint_arrival_lag(17, 0) == 0);
    assert(meldrt_joint_enable_reservation(17, 1000) == 0);
    assert(meldrt_joint_enable_incremental(17) == 0);
    assert(meldrt_joint_enable_early_peer(17, 30000) == 0);
    now += 1000;
    key = k_spin_lock(&_sched_spinlock);
    peer.ready = true;
    joint_ready_locked(&peer);
    k_spin_unlock(&_sched_spinlock, key);
    assert(report.base.prio == 5 && joint.early_peer_selected);
    _current = &peer;
    assert(z_impl_k_meldrt_joint_stage(17, 0) == 0 && z_impl_k_meldrt_joint_begin(17) == 0);
    assert(meldrt_joint_resume_report_prefix(17, 40000, 10000) == 0);
    assert(meldrt_joint_resume_report_prefix(17, 60000, 10000) == 1);
    assert(report.base.prio == 3 && meldrt_joint_resume_report_prefix(17, 60000, 10000) == 0);
    _current = &report;
    assert(z_impl_k_meldrt_joint_stage(17, 1) == 0 && report.base.prio == 5);
    _current = &controller;
    assert(meldrt_joint_finish(17) == 0 && report.base.prio == 3 && !held);
    return 0;
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rustc", default="rustc")
    args = parser.parse_args()
    source = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="meldrt-joint-check-") as temp:
        work = Path(temp)
        (work / "zephyr/syscalls").mkdir(parents=True)
        (work / "zephyr/kernel.h").write_text("#define __syscall\n")
        (work / "zephyr/syscalls/meldrt_joint.h").touch()
        c_source = work / "check.c"
        c_source.write_text(FIXTURE)
        rust = [args.rustc, "--edition=2021", "-D", "warnings", str(source / "joint_sched.rs")]
        subprocess.run(rust + ["--test", "-o", str(work / "rust_check")], check=True)
        subprocess.run([work / "rust_check"], check=True)
        obj = work / "joint.o"
        subprocess.run(rust + ["--crate-type=lib", "--emit=obj", "-C", "panic=abort",
                               "-C", "opt-level=2", "-o", obj], check=True)
        binary = work / "kernel_check"
        subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", work, "-I", source,
                        c_source, obj, "-o", binary], check=True)
        subprocess.run([binary], check=True)
    print("Joint scheduling glue, kernel boundary and lifecycle checks passed")


if __name__ == "__main__":
    main()
