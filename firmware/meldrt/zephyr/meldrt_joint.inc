/* Included by Zephyr sched.c. Every access to joint is under _sched_spinlock. */

#define JOINT_MAX_US 2000000u

struct joint_job {
	uint32_t cpu_us, serial_us, deadline_us;
};

struct joint_ready_pair {
	struct joint_job report, peer;
	uint32_t now_us, serial_ready_us, frame_us, prefer_peer_on_tie, observed_cpu_us;
	uint32_t report_invocations, peer_invocations;
	uint32_t background_us, reserve_margin_us;
};

extern int32_t meldrt_joint_choose(struct joint_ready_pair snapshot);
extern int32_t meldrt_joint_choose_incremental(struct joint_ready_pair snapshot);
extern int32_t meldrt_joint_report_progress_order(struct joint_ready_pair snapshot,
						 uint32_t completed, uint32_t invocation_us);
extern int32_t meldrt_joint_peer_release_order(struct joint_ready_pair snapshot,
					      uint32_t completed, uint32_t expected_us);
extern int32_t meldrt_joint_early_peer(struct joint_ready_pair snapshot, uint32_t prefix_left_us);
extern bool meldrt_joint_prefix_fits_queued_wire(uint32_t queued, uint32_t prefix, uint32_t next_record,
						  uint32_t margin);
extern int32_t meldrt_joint_branch_lookahead(struct joint_ready_pair snapshot, uint32_t prefix_left_us,
					    struct meldrt_joint_cost short_cost, struct meldrt_joint_cost long_cost);
extern int32_t meldrt_joint_incremental_branch_lookahead(struct joint_ready_pair snapshot, uint32_t prefix_left_us,
					       struct meldrt_joint_cost short_cost, struct meldrt_joint_cost long_cost,
					       uint32_t short_calls, uint32_t long_calls);
extern int32_t meldrt_joint_incremental_overload_lookahead(struct joint_ready_pair snapshot, uint32_t prefix_left_us,
						 struct meldrt_joint_cost short_cost, struct meldrt_joint_cost long_cost,
						 uint32_t short_calls, uint32_t long_calls);
extern int32_t meldrt_joint_checkpoint_pair(struct joint_ready_pair snapshot, uint32_t release_us);
extern int32_t meldrt_joint_released_checkpoint_pair(struct joint_ready_pair snapshot, uint32_t release_us);
extern int32_t meldrt_joint_reserve_checkpoint_pair(struct joint_ready_pair snapshot, uint32_t release_us,
						   uint32_t invocation_us);

enum joint_phase { JOINT_PENDING, JOINT_READY, JOINT_RUNNING, JOINT_QUEUED };
enum joint_event { JOINT_PUBLISH, JOINT_BEGIN, JOINT_ENQUEUE };

struct joint_transition {
	uint32_t state, event, epoch, request_epoch, branch, elapsed_us, deadline_us;
};

extern int32_t meldrt_joint_transition(struct joint_transition request);
extern int32_t meldrt_joint_serial_frame(uint32_t pending, uint32_t report_due, uint32_t peer_due);
extern int32_t meldrt_joint_serial_stream(struct meldrt_joint_frame_set snapshot);
extern int32_t meldrt_joint_feasible_stream(struct meldrt_joint_frame_set snapshot,
					    struct meldrt_joint_wire_costs costs);
extern int32_t meldrt_joint_slack_stream(struct meldrt_joint_frame_set snapshot, struct meldrt_joint_wire_costs costs,
					 uint32_t finishable, uint32_t guard_us);
extern int32_t meldrt_joint_record_stream(struct meldrt_joint_frame_set snapshot,
					struct meldrt_joint_wire_costs costs, uint32_t guard_us);
extern uint32_t meldrt_joint_serial_burst_count(uint32_t complete_frames, uint32_t frame_us,
					       uint32_t until_release_us, uint32_t selected_due, uint32_t unseen_due);
extern uint32_t meldrt_joint_serial_hold(uint32_t now, uint32_t ready, uint32_t frame);
extern uint32_t meldrt_joint_serial_reserve(uint32_t now, uint32_t frame, uint32_t ready,
					   uint32_t due, uint32_t service, uint32_t margin);
extern uint32_t meldrt_joint_foreground_gap(uint32_t now, uint32_t frame, uint32_t ready,
					   uint32_t due, uint32_t service, uint32_t margin);
extern uint32_t meldrt_joint_foreground_start_gap(uint32_t now, uint32_t frame, uint32_t ready, uint32_t due,
						 uint32_t service, uint32_t margin, uint32_t until_next,
						 uint32_t foreground_wire);
extern uint32_t meldrt_joint_first_ready_gap(uint32_t now, uint32_t frame, uint32_t ready,
					     uint32_t due, uint32_t service, uint32_t margin,
					     uint32_t until_next, uint32_t foreground_wire,
					     uint32_t queued_wire, uint32_t prefix);
extern uint32_t meldrt_joint_serial_reserve_across_batch(uint32_t now, uint32_t frame, uint32_t ready,
		uint32_t due, uint32_t service, uint32_t margin, uint32_t queued_due, uint32_t queued_service);

static struct {
	k_tid_t report, peer, controller;
	int64_t start_tick;
	uint32_t epoch, start_cycles, serial_ready_us, frame_us;
	uint32_t observed_cpu_us;
	uint32_t background_us, reserve_margin_us;
	uint32_t arrival_lag_us;
	uint32_t prefix_budget_us;
	bool observe_shared_cost, timed_arrival, peer_released;
	bool early_peer_selected, branch_lookahead, incremental_results;
	bool prefix_resumed;
	bool used_foreground_gap, report_finishes_first;
	k_tid_t serial_forecaster;
	uint32_t serial_expected_us, serial_unpublished_us, serial_sample_us;
	struct meldrt_joint_plan plans[2];
	struct meldrt_joint_cost remaining[2];
	uint32_t invocations[2];
	uint32_t state[2];
} joint;

static struct {
	k_tid_t peer;
	uint32_t successor;
	bool committed;
} handoff;

static bool joint_active_locked(void)
{
	return joint.report != NULL;
}

static bool joint_manages_locked(k_tid_t thread)
{
	return joint_active_locked() && (thread == joint.report || thread == joint.peer);
}

static uint32_t joint_elapsed_locked(void)
{
	if (k_uptime_ticks() - joint.start_tick >= (int64_t)k_us_to_ticks_ceil64(JOINT_MAX_US)) {
		return JOINT_MAX_US;
	}
	return k_cyc_to_us_floor32(k_cycle_get_32() - joint.start_cycles) + joint.arrival_lag_us;
}

static bool joint_can_reorder_locked(void)
{
	return joint_active_locked() && joint.state[0] < JOINT_RUNNING &&
		joint.state[1] < JOINT_RUNNING;
}

/* Reconsider the order before the report publishes a branch, or before
 * either of the two ready continuations starts.
 */
static bool joint_refresh_locked(void)
{
	if (!joint_can_reorder_locked() || !joint.peer_released ||
	    !z_is_thread_queued(joint.report) ||
	    !z_is_thread_queued(joint.peer) || joint.peer->base.prio != MELDRT_PEER_PRIORITY ||
	    (joint.report->base.prio != MELDRT_REPORT_PRIORITY &&
	     joint.report->base.prio != MELDRT_DEFERRED_PRIORITY)) {
		return false;
	}
	bool before_branch = joint.state[0] == JOINT_PENDING;
	if (before_branch && (!joint.prefix_budget_us || joint.early_peer_selected ||
			      joint.state[1] != JOINT_PENDING)) {
		return false;
	}
	struct joint_ready_pair pair = {
		.report = {joint.remaining[0].cpu_us, joint.remaining[0].serial_us,
			   joint.plans[0].deadline_us},
		.peer = {joint.remaining[1].cpu_us, joint.remaining[1].serial_us,
			 joint.plans[1].deadline_us},
		.now_us = joint_elapsed_locked(),
		.serial_ready_us = joint.serial_ready_us,
		.frame_us = joint.frame_us,
		.prefer_peer_on_tie = joint.report->base.prio == MELDRT_DEFERRED_PRIORITY,
		.observed_cpu_us = joint.observed_cpu_us,
		.report_invocations = joint.invocations[0],
		.peer_invocations = joint.invocations[1],
		.background_us = joint.background_us,
		.reserve_margin_us = joint.reserve_margin_us,
	};
	int32_t order;
	if (before_branch) {
		uint32_t spent = pair.now_us - joint.arrival_lag_us;
		if (spent >= joint.prefix_budget_us) {
			return false;
		}
		pair.report.cpu_us -= spent;
		uint32_t prefix_left = joint.prefix_budget_us - spent;
		const struct meldrt_joint_plan *plan = &joint.plans[0];
		bool select_peer;
		if (joint.incremental_results && joint.branch_lookahead) {
			select_peer = meldrt_joint_incremental_overload_lookahead(pair, prefix_left,
				plan->branch[0], plan->branch[1], plan->invocations[0], plan->invocations[1]);
		} else if (joint.incremental_results) {
			select_peer = meldrt_joint_incremental_branch_lookahead(pair, prefix_left,
				plan->branch[0], plan->branch[1], plan->invocations[0], plan->invocations[1]);
		} else {
			select_peer = meldrt_joint_early_peer(pair, prefix_left) || (joint.branch_lookahead &&
				meldrt_joint_branch_lookahead(pair, prefix_left, plan->branch[0], plan->branch[1]));
		}
		if (!select_peer) {
			return false;
		}
		joint.early_peer_selected = true;
		order = 1;
	} else if (joint.incremental_results) {
		order = meldrt_joint_choose_incremental(pair);
	} else {
		order = meldrt_joint_choose(pair);
	}
	if (order < 0) {
		return false;
	}
	int prio = order == 1 ? MELDRT_DEFERRED_PRIORITY : MELDRT_REPORT_PRIORITY;
	if (joint.report->base.prio == prio) {
		return false;
	}
	return thread_prio_set_locked(joint.report, prio, false);
}

static void joint_ready_locked(k_tid_t thread)
{
	if (joint_manages_locked(thread)) {
		joint_refresh_locked();
	}
}

static void joint_unlock_or_reschedule(k_spinlock_key_t key, bool changed)
{
	if (changed && _current->base.sched_locked == 0U) {
		z_reschedule(&_sched_spinlock, key);
	} else {
		k_spin_unlock(&_sched_spinlock, key);
	}
}

static bool joint_check_plan(const struct meldrt_joint_plan *plan)
{
	if (plan == NULL || plan->deadline_us == 0 || plan->deadline_us > JOINT_MAX_US ||
	    plan->initial.cpu_us > plan->deadline_us || plan->initial.serial_us > plan->deadline_us) {
		return false;
	}
	for (unsigned int i = 0; i < ARRAY_SIZE(plan->branch); ++i) {
		if (plan->invocations[i] > MELDRT_JOINT_MAX_INVOCATIONS ||
		    plan->branch[i].cpu_us > plan->initial.cpu_us ||
		    plan->branch[i].serial_us > plan->initial.serial_us) {
			return false;
		}
	}
	return true;
}

static int joint_step_locked(unsigned int role, enum joint_event event, uint32_t epoch,
			     uint32_t branch, uint32_t now)
{
	struct joint_transition request = {joint.state[role], event, joint.epoch, epoch, branch,
					   now, joint.plans[role].deadline_us};
	int32_t next = meldrt_joint_transition(request);
	switch (next) {
	case -1: return -EINVAL;
	case -2: return -ETIMEDOUT;
	case -3: return -EALREADY;
	case JOINT_READY:
	case JOINT_RUNNING:
	case JOINT_QUEUED:
		joint.state[role] = next;
		return 0;
	default:
		return -EINVAL;
	}
}

int meldrt_joint_admit(k_tid_t report, k_tid_t peer, uint32_t epoch,
		       const struct meldrt_joint_plan *report_plan,
		       const struct meldrt_joint_plan *peer_plan,
		       uint32_t serial_remaining_us, uint32_t frame_us, bool observe_shared_cost)
{
	if (k_is_user_context() || k_is_in_isr()) {
		return -EPERM;
	}
	if (report == NULL || peer == NULL || report == peer || epoch == 0 ||
	    serial_remaining_us > JOINT_MAX_US || frame_us > JOINT_MAX_US || !joint_check_plan(report_plan) ||
	    !joint_check_plan(peer_plan)) {
		return -EINVAL;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (joint_active_locked() || meldrt_window.owner != NULL) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EBUSY;
	}
	if (observe_shared_cost && ((report->base.user_options | peer->base.user_options) & K_USER)) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EPERM;
	}
	if (epoch <= joint.epoch || report->base.prio != MELDRT_REPORT_PRIORITY ||
	    peer->base.prio != MELDRT_PEER_PRIORITY) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	if (handoff.successor &&
	    (!handoff.committed || handoff.successor != epoch || handoff.peer != peer ||
	     !observe_shared_cost)) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	joint.report = report;
	joint.peer = peer;
	joint.controller = _current;
	joint.epoch = epoch;
	joint.start_tick = k_uptime_ticks();
	joint.start_cycles = k_cycle_get_32();
	joint.serial_ready_us = serial_remaining_us;
	joint.frame_us = frame_us;
	joint.observed_cpu_us = 0;
	joint.background_us = 0;
	joint.reserve_margin_us = 0;
	joint.arrival_lag_us = 0;
	joint.timed_arrival = false;
	joint.peer_released = true;
	joint.prefix_budget_us = 0;
	joint.early_peer_selected = false;
	joint.prefix_resumed = false;
	joint.branch_lookahead = false;
	joint.incremental_results = false;
	joint.used_foreground_gap = false;
	joint.report_finishes_first = false;
	joint.observe_shared_cost = observe_shared_cost;
	joint.serial_forecaster = NULL;
	joint.serial_expected_us = 0;
	joint.serial_unpublished_us = 0;
	joint.serial_sample_us = 0;
	joint.plans[0] = *report_plan;
	joint.plans[1] = *peer_plan;
	joint.remaining[0] = report_plan->initial;
	joint.remaining[1] = peer_plan->initial;
	joint.invocations[0] = 0;
	joint.invocations[1] = MAX(peer_plan->invocations[0], peer_plan->invocations[1]);
	joint.state[0] = JOINT_PENDING;
	joint.state[1] = handoff.committed ? JOINT_QUEUED : JOINT_PENDING;
	handoff.successor = 0;
	handoff.peer = NULL;
	handoff.committed = false;
	bool changed = joint_refresh_locked();
	joint_unlock_or_reschedule(key, changed);
	return 0;
}

int meldrt_joint_serial_queue(uint32_t epoch, uint32_t serial_remaining_us,
			      uint32_t background_us, k_tid_t queued)
{
	if (!k_is_in_isr() && k_is_user_context()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || epoch != joint.epoch ||
	    (queued != NULL && !joint_manages_locked(queued))) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	uint32_t now = joint_elapsed_locked();
	if (now >= JOINT_MAX_US || serial_remaining_us > JOINT_MAX_US - now ||
	    background_us > JOINT_MAX_US - now - serial_remaining_us) {
		k_spin_unlock(&_sched_spinlock, key);
		return -ERANGE;
	}
	if (queued != NULL) {
		int status = joint_step_locked(queued == joint.peer, JOINT_ENQUEUE, epoch, 0, now);
		if (status) {
			k_spin_unlock(&_sched_spinlock, key);
			return status;
		}
		if (queued == joint.serial_forecaster) {
			joint.serial_forecaster = NULL;
			joint.serial_expected_us = 0;
			joint.serial_unpublished_us = 0;
		}
	}
	joint.serial_ready_us = now + serial_remaining_us;
	joint.background_us = background_us;
	bool changed = joint_refresh_locked();
	joint_unlock_or_reschedule(key, changed);
	return 0;
}

bool meldrt_joint_serial_needs_backlog(uint32_t epoch)
{
	if (!k_is_in_isr() && k_is_user_context()) {
		return false;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	bool needed = joint.epoch == epoch && joint_can_reorder_locked();
	k_spin_unlock(&_sched_spinlock, key);
	return needed;
}

int meldrt_joint_report_progress(uint32_t epoch, uint32_t completed, uint32_t invocation_us,
				 uint32_t serial_remaining_us, uint32_t background_us)
{
	if (k_is_in_isr() || k_is_user_context()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || epoch != joint.epoch || _current != joint.report ||
	    !joint.incremental_results || !joint.observe_shared_cost || joint.state[0] != JOINT_RUNNING ||
	    completed == 0 || completed >= joint.invocations[0] || invocation_us == 0) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	if (joint.report_finishes_first || joint.state[1] >= JOINT_RUNNING || !z_is_thread_queued(joint.peer) ||
	    joint.report->base.prio != MELDRT_REPORT_PRIORITY || joint.peer->base.prio != MELDRT_PEER_PRIORITY) {
		k_spin_unlock(&_sched_spinlock, key);
		return 0;
	}
	uint32_t now = joint_elapsed_locked();
	if (now >= JOINT_MAX_US || serial_remaining_us > JOINT_MAX_US - now ||
	    background_us > JOINT_MAX_US - now - serial_remaining_us) {
		k_spin_unlock(&_sched_spinlock, key);
		return 0;
	}
	struct joint_ready_pair pair = {
		.report = {joint.remaining[0].cpu_us, joint.remaining[0].serial_us, joint.plans[0].deadline_us},
		.peer = {joint.remaining[1].cpu_us, joint.remaining[1].serial_us, joint.plans[1].deadline_us},
		.now_us = now,
		.serial_ready_us = now + serial_remaining_us,
		.frame_us = joint.frame_us,
		.report_invocations = joint.invocations[0],
		.peer_invocations = joint.invocations[1],
		.background_us = background_us,
		.reserve_margin_us = joint.reserve_margin_us,
	};
	if (meldrt_joint_report_progress_order(pair, completed, invocation_us) != 1) {
		k_spin_unlock(&_sched_spinlock, key);
		return 0;
	}
	/* The published record remains queued. Once the peer commits, CPU order
	 * is stable and the native scheduler resumes the report at this boundary.
	 */
	if (joint.serial_forecaster == joint.report) {
		joint.serial_forecaster = NULL;
		joint.serial_expected_us = 0;
		joint.serial_unpublished_us = 0;
	}
	bool changed = thread_prio_set_locked(joint.report, MELDRT_DEFERRED_PRIORITY, false);
	joint_unlock_or_reschedule(key, changed);
	return 1;
}

int meldrt_joint_preempt_at_peer_release(uint32_t epoch, uint32_t completed,
					 uint32_t serial_remaining_us, uint32_t background_us)
{
	if (k_is_in_isr() || k_is_user_context()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || epoch != joint.epoch || _current != joint.controller) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	if (!joint.incremental_results || !joint.observe_shared_cost || joint.state[0] != JOINT_RUNNING ||
	    joint.state[1] != JOINT_PENDING || joint.serial_forecaster != joint.report ||
	    joint.report->base.prio != MELDRT_REPORT_PRIORITY || joint.peer->base.prio != MELDRT_PEER_PRIORITY ||
	    completed >= joint.invocations[0]) {
		k_spin_unlock(&_sched_spinlock, key);
		return 0;
	}
	uint32_t now = joint_elapsed_locked();
	if (now >= JOINT_MAX_US || serial_remaining_us > JOINT_MAX_US - now ||
	    background_us > JOINT_MAX_US - now - serial_remaining_us) {
		k_spin_unlock(&_sched_spinlock, key);
		return 0;
	}
	struct joint_ready_pair pair = {
		.report = {joint.remaining[0].cpu_us, joint.remaining[0].serial_us, joint.plans[0].deadline_us},
		.peer = {joint.remaining[1].cpu_us, joint.remaining[1].serial_us, joint.plans[1].deadline_us},
		.now_us = now,
		.serial_ready_us = now + serial_remaining_us,
		.frame_us = joint.frame_us,
		.observed_cpu_us = MIN(joint.serial_sample_us, now),
		.report_invocations = joint.invocations[0],
		.peer_invocations = joint.invocations[1],
		.background_us = background_us,
		.reserve_margin_us = joint.reserve_margin_us,
	};
	int32_t order = meldrt_joint_peer_release_order(pair, completed, joint.serial_expected_us);
	if (order != 1) {
		joint.report_finishes_first = order == 2;
		k_spin_unlock(&_sched_spinlock, key);
		return order == 2 ? 2 : 0;
	}
	joint.serial_forecaster = NULL;
	joint.serial_expected_us = 0;
	joint.serial_unpublished_us = 0;
	bool changed = thread_prio_set_locked(joint.report, MELDRT_DEFERRED_PRIORITY, false);
	joint_unlock_or_reschedule(key, changed);
	return 1;
}

int meldrt_joint_serial_update(uint32_t epoch, uint32_t serial_remaining_us, k_tid_t queued)
{
	return meldrt_joint_serial_queue(epoch, serial_remaining_us, 0, queued);
}

static int joint_serial_expect(uint32_t epoch, uint32_t ready_in_us, uint32_t unpublished_us)
{
	if (k_is_in_isr() || k_is_user_context()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_manages_locked(_current) || !joint.observe_shared_cost ||
	    (_current->base.user_options & K_USER)) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EPERM;
	}
	uint32_t now = joint_elapsed_locked();
	unsigned role = _current == joint.peer;
	if (epoch != joint.epoch || ready_in_us == 0 || now >= JOINT_MAX_US ||
	    ready_in_us > JOINT_MAX_US - now ||
	    (unpublished_us != 0 && (!joint.incremental_results || joint.state[role] != JOINT_RUNNING ||
				   unpublished_us > joint.remaining[role].serial_us))) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	joint.serial_forecaster = _current;
	joint.serial_expected_us = now + ready_in_us;
	joint.serial_unpublished_us = unpublished_us;
	joint.serial_sample_us = ready_in_us;
	k_spin_unlock(&_sched_spinlock, key);
	return 0;
}

int meldrt_joint_serial_expect(uint32_t epoch, uint32_t ready_in_us)
{
	return joint_serial_expect(epoch, ready_in_us, 0);
}

int meldrt_joint_serial_expect_record(uint32_t epoch, uint32_t ready_in_us, uint32_t unpublished_us)
{
	return unpublished_us == 0 ? -EINVAL : joint_serial_expect(epoch, ready_in_us, unpublished_us);
}

int meldrt_joint_enable_reservation(uint32_t epoch, uint32_t margin_us)
{
	if (k_is_in_isr() || k_is_user_context()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || epoch != joint.epoch || !joint.observe_shared_cost ||
	    margin_us == 0 || margin_us > joint.frame_us || joint.state[0] != JOINT_PENDING ||
	    joint.state[1] != JOINT_PENDING) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	joint.reserve_margin_us = margin_us;
	k_spin_unlock(&_sched_spinlock, key);
	return 0;
}

int meldrt_joint_enable_incremental(uint32_t epoch)
{
	if (k_is_user_context() || k_is_in_isr()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || epoch != joint.epoch || !joint.observe_shared_cost ||
	    joint.frame_us == 0 || joint.state[0] != JOINT_PENDING || joint.state[1] != JOINT_PENDING) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	joint.incremental_results = true;
	k_spin_unlock(&_sched_spinlock, key);
	return 0;
}

int meldrt_joint_set_peer_released(uint32_t epoch, bool released)
{
	if (k_is_in_isr() || k_is_user_context()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || epoch != joint.epoch || _current != joint.controller ||
	    !joint.timed_arrival || joint.state[1] != JOINT_PENDING ||
	    (!released && joint.state[0] != JOINT_PENDING)) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	joint.peer_released = released;
	k_spin_unlock(&_sched_spinlock, key);
	return 0;
}

static int joint_enable_early_peer(uint32_t epoch, uint32_t prefix_us, bool branch_lookahead)
{
	if (k_is_user_context() || k_is_in_isr()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	const struct meldrt_joint_plan *plan = &joint.plans[0];
	uint32_t tail = MAX(plan->branch[0].cpu_us, plan->branch[1].cpu_us);
	if (!joint_active_locked() || epoch != joint.epoch || !joint.observe_shared_cost ||
	    !joint.timed_arrival || joint.prefix_budget_us || !prefix_us ||
	    prefix_us > plan->initial.cpu_us - tail ||
	    joint.state[0] != JOINT_PENDING || joint.state[1] != JOINT_PENDING) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	joint.prefix_budget_us = prefix_us;
	joint.branch_lookahead = branch_lookahead;
	k_spin_unlock(&_sched_spinlock, key);
	return 0;
}

int meldrt_joint_enable_early_peer(uint32_t epoch, uint32_t prefix_us)
{
	return joint_enable_early_peer(epoch, prefix_us, false);
}

int meldrt_joint_enable_branch_lookahead(uint32_t epoch, uint32_t prefix_us)
{
	return joint_enable_early_peer(epoch, prefix_us, true);
}

int meldrt_joint_commit_early_peer(uint32_t epoch)
{
	if (k_is_user_context() || k_is_in_isr()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || epoch != joint.epoch || _current != joint.peer ||
	    !joint.early_peer_selected || joint.state[0] != JOINT_PENDING ||
	    joint.state[1] != JOINT_QUEUED || joint.report->base.prio != MELDRT_DEFERRED_PRIORITY) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	/* The trusted driver has committed the peer packet before restoring the report. */
	bool changed = thread_prio_set_locked(joint.report, MELDRT_REPORT_PRIORITY, false);
	joint_unlock_or_reschedule(key, changed);
	return 0;
}

int meldrt_joint_resume_report_prefix(uint32_t epoch, uint32_t queued_wire_us, uint32_t invocation_us)
{
	if (k_is_user_context() || k_is_in_isr()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || epoch != joint.epoch || _current != joint.peer ||
	    !joint.observe_shared_cost) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	if (!joint.incremental_results || !joint.early_peer_selected || joint.prefix_resumed ||
	    joint.state[0] != JOINT_PENDING || joint.state[1] != JOINT_RUNNING ||
	    joint.report->base.prio != MELDRT_DEFERRED_PRIORITY ||
	    queued_wire_us > joint.remaining[1].serial_us ||
	    !meldrt_joint_prefix_fits_queued_wire(queued_wire_us, joint.prefix_budget_us,
						 invocation_us, joint.reserve_margin_us)) {
		k_spin_unlock(&_sched_spinlock, key);
		return 0;
	}
	joint.prefix_resumed = true;
	bool changed = thread_prio_set_locked(joint.report, MELDRT_REPORT_PRIORITY, false);
	joint_unlock_or_reschedule(key, changed);
	return 1;
}

static int joint_successor(uint32_t epoch, struct meldrt_joint_checkpoint checkpoint,
			   uint32_t invocation_us, bool release_callback, bool compare_completion)
{
	if (k_is_user_context() || k_is_in_isr()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || _current != (release_callback ? joint.controller : joint.report) ||
	    !joint.observe_shared_cost) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EPERM;
	}
	if (epoch != joint.epoch || epoch == UINT32_MAX || checkpoint.successor != epoch + 1 ||
	    !joint.timed_arrival || joint.state[0] != JOINT_RUNNING ||
	    joint.state[1] != JOINT_QUEUED || handoff.successor ||
	    checkpoint.report_left_us > joint.remaining[0].cpu_us) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	uint32_t now = joint_elapsed_locked();
	if (now >= JOINT_MAX_US || checkpoint.wire_remaining_us > JOINT_MAX_US - now) {
		k_spin_unlock(&_sched_spinlock, key);
		return 0;
	}
	const struct joint_ready_pair pair = {
		.report = {checkpoint.report_left_us, joint.remaining[0].serial_us, joint.plans[0].deadline_us},
		.peer = {checkpoint.peer_cpu_us, checkpoint.peer_wire_us, checkpoint.peer_due_us},
		.now_us = now,
		.serial_ready_us = now + checkpoint.wire_remaining_us,
		.frame_us = joint.frame_us,
		.background_us = checkpoint.background_us,
	};
	if (invocation_us != 0) {
		int reserve = meldrt_joint_reserve_checkpoint_pair(pair, checkpoint.release_us, invocation_us);
		k_spin_unlock(&_sched_spinlock, key);
		return reserve;
	}
	int grant = compare_completion ? meldrt_joint_released_checkpoint_pair(pair, checkpoint.release_us) :
				       meldrt_joint_checkpoint_pair(pair, checkpoint.release_us);
	if (grant) {
		handoff.peer = joint.peer;
		handoff.successor = checkpoint.successor;
		handoff.committed = false;
	}
	k_spin_unlock(&_sched_spinlock, key);
	return grant;
}

int meldrt_joint_grant_successor(uint32_t epoch, struct meldrt_joint_checkpoint checkpoint)
{
	return joint_successor(epoch, checkpoint, 0, false, false);
}

int meldrt_joint_grant_released_successor(uint32_t epoch, struct meldrt_joint_checkpoint checkpoint,
					  bool compare_completion)
{
	return joint_successor(epoch, checkpoint, 0, true, compare_completion);
}

int meldrt_joint_reserve_successor(uint32_t epoch, struct meldrt_joint_checkpoint checkpoint,
				   uint32_t invocation_us)
{
	if (invocation_us == 0) {
		return -EINVAL;
	}
	return joint_successor(epoch, checkpoint, invocation_us, false, false);
}

int meldrt_joint_commit_successor(uint32_t epoch, uint32_t successor)
{
	if (k_is_user_context() || k_is_in_isr()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || _current != joint.peer || _current != handoff.peer) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EPERM;
	}
	if (epoch != joint.epoch || successor == 0 || successor != handoff.successor ||
	    handoff.committed || joint.state[1] != JOINT_QUEUED) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	handoff.committed = true;
	k_spin_unlock(&_sched_spinlock, key);
	return 0;
}

int meldrt_joint_arrival_lag(uint32_t epoch, uint32_t lag_us)
{
	if (k_is_in_isr() || k_is_user_context()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || epoch != joint.epoch || !joint.observe_shared_cost ||
	    joint.timed_arrival || lag_us >= JOINT_MAX_US || joint.state[0] != JOINT_PENDING ||
	    (joint.state[1] != JOINT_PENDING && joint.state[1] != JOINT_QUEUED)) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	joint.arrival_lag_us = lag_us;
	joint.timed_arrival = true;
	k_spin_unlock(&_sched_spinlock, key);
	return 0;
}

int meldrt_joint_observe_prefix(uint32_t epoch, uint32_t service_us)
{
	if (k_is_user_context() || k_is_in_isr()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || _current != joint.report || !joint.observe_shared_cost ||
	    (_current->base.user_options & K_USER)) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EPERM;
	}
	uint32_t now = joint_elapsed_locked();
	if (epoch != joint.epoch || !joint.timed_arrival || now == 0 || service_us == 0 ||
	    service_us >= JOINT_MAX_US || joint.state[0] != JOINT_PENDING ||
	    joint.observed_cpu_us != 0) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	joint.observed_cpu_us = MIN(service_us, now);
	k_spin_unlock(&_sched_spinlock, key);
	return 0;
}

static uint32_t joint_frame_delay(uint32_t epoch, unsigned selected, uint32_t service_us, bool foreground_gap)
{
	if (!k_is_in_isr() && k_is_user_context()) {
		return 0;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	unsigned urgent = joint.serial_forecaster == joint.peer;
	uint32_t delay = 0;
	if (joint_active_locked() && epoch == joint.epoch && joint.reserve_margin_us &&
	    joint.serial_forecaster != NULL && joint.state[urgent] == JOINT_RUNNING &&
	    service_us <= joint.frame_us && selected <= 2 &&
	    (selected == 2 || joint.plans[urgent].deadline_us < joint.plans[selected].deadline_us)) {
		uint32_t service = joint.serial_unpublished_us != 0 ? joint.serial_unpublished_us :
				   joint.remaining[urgent].serial_us;
		uint32_t now = joint_elapsed_locked();
		delay = meldrt_joint_serial_reserve(now, service_us,
			joint.serial_expected_us, joint.plans[urgent].deadline_us,
			service, joint.reserve_margin_us);
		if (!delay && selected == 2 && foreground_gap && !joint.used_foreground_gap) {
			delay = meldrt_joint_foreground_gap(now, service_us,
				joint.serial_expected_us, joint.plans[urgent].deadline_us,
				service, joint.reserve_margin_us);
			joint.used_foreground_gap = delay != 0;
		}
	}
	k_spin_unlock(&_sched_spinlock, key);
	return delay;
}

uint32_t meldrt_joint_frame_delay(uint32_t epoch, unsigned selected, uint32_t service_us)
{
	return joint_frame_delay(epoch, selected, service_us, false);
}

uint32_t meldrt_joint_latency_frame_delay(uint32_t epoch, unsigned selected, uint32_t service_us)
{
	return joint_frame_delay(epoch, selected, service_us, true);
}

static uint32_t joint_first_result_delay(uint32_t epoch, uint32_t frame_us, uint32_t until_next_us,
					 uint32_t queued_wire_us, bool use_prefix)
{
	if ((!k_is_in_isr() && k_is_user_context()) || until_next_us == 0) {
		return 0;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	uint32_t delay = 0;
	unsigned role = joint.serial_forecaster == joint.peer;
	bool prefix = use_prefix && role == 0 && joint.state[0] == JOINT_PENDING &&
		      joint.prefix_budget_us != 0 && joint.plans[0].branch[0].cpu_us == 0;
	if (joint_active_locked() && epoch == joint.epoch && joint.incremental_results &&
	    joint.serial_forecaster != NULL && (joint.state[role] == JOINT_RUNNING || prefix) &&
	    frame_us <= joint.frame_us && !joint.used_foreground_gap) {
		uint32_t service = prefix ? joint.plans[0].branch[0].serial_us : joint.serial_unpublished_us;
		uint32_t foreground = joint.plans[0].initial.serial_us + joint.plans[1].initial.serial_us;
		uint32_t now = joint_elapsed_locked();
		if (use_prefix && service != 0) {
			delay = meldrt_joint_first_ready_gap(now, frame_us, joint.serial_expected_us,
				joint.plans[role].deadline_us, service, joint.reserve_margin_us,
				until_next_us, foreground, queued_wire_us, prefix);
		} else if (!use_prefix) {
			delay = meldrt_joint_foreground_start_gap(now, frame_us, joint.serial_expected_us,
				joint.plans[role].deadline_us, service, joint.reserve_margin_us,
				until_next_us, foreground);
		}
		joint.used_foreground_gap = delay != 0;
	}
	k_spin_unlock(&_sched_spinlock, key);
	return delay;
}

uint32_t meldrt_joint_first_result_delay(uint32_t epoch, uint32_t frame_us, uint32_t until_next_us)
{
	return joint_first_result_delay(epoch, frame_us, until_next_us, 0, false);
}

uint32_t meldrt_joint_first_ready_delay(uint32_t epoch, uint32_t frame_us, uint32_t until_next_us,
				       uint32_t queued_wire_us)
{
	return joint_first_result_delay(epoch, frame_us, until_next_us, queued_wire_us, true);
}

uint32_t meldrt_joint_previous_frame_delay(uint32_t epoch, uint32_t service_us,
					 uint32_t queued_due_us, uint32_t queued_service_us)
{
	if ((!k_is_in_isr() && k_is_user_context()) || service_us == 0 ||
	    queued_due_us > JOINT_MAX_US || queued_service_us < service_us) {
		return 0;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	unsigned urgent = joint.serial_forecaster == joint.peer;
	uint32_t delay = 0;
	if (joint_active_locked() && epoch == joint.epoch && joint.timed_arrival && joint.reserve_margin_us &&
	    joint.serial_forecaster != NULL && joint.state[urgent] == JOINT_RUNNING && service_us <= joint.frame_us) {
		delay = meldrt_joint_serial_reserve_across_batch(joint_elapsed_locked(), service_us,
			joint.serial_expected_us, joint.plans[urgent].deadline_us, joint.remaining[urgent].serial_us,
			joint.reserve_margin_us, queued_due_us, queued_service_us);
	}
	k_spin_unlock(&_sched_spinlock, key);
	return delay;
}

uint32_t meldrt_joint_background_window(uint32_t epoch, uint32_t frame_us)
{
	if (!k_is_in_isr() && k_is_user_context()) {
		return 0;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	uint32_t window = 0;
	unsigned int role = joint.serial_forecaster == joint.peer;
	if (joint_active_locked() && epoch == joint.epoch && joint.reserve_margin_us &&
	    joint.serial_forecaster != NULL && joint.state[role] == JOINT_RUNNING &&
	    frame_us <= joint.frame_us) {
		window = meldrt_joint_serial_hold(joint_elapsed_locked(), joint.serial_expected_us, frame_us);
	}
	k_spin_unlock(&_sched_spinlock, key);
	return window;
}

int meldrt_joint_pick_frame(uint32_t epoch, uint32_t pending, uint32_t *retry_us)
{
	if (!k_is_in_isr() && k_is_user_context()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (retry_us != NULL) {
		*retry_us = 0;
	}
	int selected = -EINVAL;
	if (joint_active_locked() && epoch == joint.epoch && pending && pending <= 7 &&
	    (!(pending & 1u) || joint.state[0] == JOINT_QUEUED) &&
	    (!(pending & 2u) || joint.state[1] == JOINT_QUEUED)) {
		selected = meldrt_joint_serial_frame(pending, joint.plans[0].deadline_us,
						      joint.plans[1].deadline_us);
		if (retry_us != NULL && pending == 4 && joint.serial_expected_us != 0 &&
		    joint.reserve_margin_us == 0) {
			*retry_us = meldrt_joint_serial_hold(joint_elapsed_locked(), joint.serial_expected_us,
							  joint.frame_us);
		}
	}
	k_spin_unlock(&_sched_spinlock, key);
	return selected;
}

int meldrt_joint_pick_stream_frame(struct meldrt_joint_frame_set frames)
{
	if (!k_is_in_isr() && k_is_user_context()) {
		return -EPERM;
	}
	return meldrt_joint_serial_stream(frames);
}

int meldrt_joint_pick_feasible_stream_frame(struct meldrt_joint_frame_set frames,
					    struct meldrt_joint_wire_costs costs)
{
	if (!k_is_in_isr() && k_is_user_context()) {
		return -EPERM;
	}
	return meldrt_joint_feasible_stream(frames, costs);
}

int meldrt_joint_pick_slack_stream_frame(struct meldrt_joint_frame_set frames, struct meldrt_joint_wire_costs costs,
					 uint32_t finishable, uint32_t guard_us)
{
	if (!k_is_in_isr() && k_is_user_context()) {
		return -EPERM;
	}
	return meldrt_joint_slack_stream(frames, costs, finishable, guard_us);
}

int meldrt_joint_pick_record_stream_frame(struct meldrt_joint_frame_set frames,
					 struct meldrt_joint_wire_costs costs, uint32_t guard_us)
{
	if (!k_is_in_isr() && k_is_user_context()) {
		return -EPERM;
	}
	return meldrt_joint_record_stream(frames, costs, guard_us);
}

uint32_t meldrt_joint_uart_burst_count(uint32_t complete_frames, uint32_t frame_us, uint32_t until_release_us,
				     uint32_t selected_due, uint32_t unseen_due)
{
	if (!k_is_in_isr() && k_is_user_context()) {
		return 1;
	}
	return meldrt_joint_serial_burst_count(complete_frames, frame_us, until_release_us, selected_due, unseen_due);
}

int z_impl_k_meldrt_joint_stage(uint32_t epoch, uint32_t branch)
{
	if (k_is_in_isr()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_manages_locked(_current)) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EPERM;
	}
	unsigned int role = _current == joint.peer;
	if (role == 1 && !joint.peer_released) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EAGAIN;
	}
	uint32_t now = joint_elapsed_locked();
	/* A trusted, late arrival must still produce its output for verification. */
	uint32_t publication = joint.timed_arrival ? 0 : now;
	int status = joint_step_locked(role, JOINT_PUBLISH, epoch, branch, publication);
	if (status) {
		k_spin_unlock(&_sched_spinlock, key);
		return status;
	}
	joint.remaining[role] = joint.plans[role].branch[branch];
	joint.invocations[role] = joint.plans[role].invocations[branch];
	if (role == 0 && joint.incremental_results && joint.serial_forecaster == _current &&
	    joint.serial_unpublished_us == 0) {
		joint.serial_forecaster = NULL;
		joint.serial_expected_us = 0;
	}
	if (role == 0 && joint.observe_shared_cost && joint.observed_cpu_us == 0 &&
	    !(_current->base.user_options & K_USER)) {
		/* The interrupted prefix's wall time includes peer execution. */
		joint.observed_cpu_us = joint.early_peer_selected
			? joint.prefix_budget_us : now - joint.arrival_lag_us;
	}
	bool changed = role == 0 && branch != 0 && joint.prefix_resumed && joint.state[1] == JOINT_RUNNING
		? thread_prio_set_locked(_current, MELDRT_DEFERRED_PRIORITY, false)
		: joint_refresh_locked();
	joint_unlock_or_reschedule(key, changed);
	return 0;
}

int z_impl_k_meldrt_joint_begin(uint32_t epoch)
{
	if (k_is_in_isr()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_manages_locked(_current)) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EPERM;
	}
	/* Late continuations can still run. Record the start without
	 * granting priority over any task outside the admitted pair.
	 */
	int status = joint_step_locked(_current == joint.peer, JOINT_BEGIN, epoch, 0, 0);
	k_spin_unlock(&_sched_spinlock, key);
	return status;
}

#ifdef CONFIG_USERSPACE
static inline int z_vrfy_k_meldrt_joint_stage(uint32_t epoch, uint32_t branch)
{
	return z_impl_k_meldrt_joint_stage(epoch, branch);
}
#include <zephyr/syscalls/k_meldrt_joint_stage_mrsh.c>
static inline int z_vrfy_k_meldrt_joint_begin(uint32_t epoch)
{
	return z_impl_k_meldrt_joint_begin(epoch);
}
#include <zephyr/syscalls/k_meldrt_joint_begin_mrsh.c>
#endif

int meldrt_joint_finish(uint32_t epoch)
{
	if (k_is_user_context() || k_is_in_isr()) {
		return -EPERM;
	}
	k_spinlock_key_t key = k_spin_lock(&_sched_spinlock);
	if (!joint_active_locked() || epoch != joint.epoch) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EINVAL;
	}
	if (handoff.successor && !handoff.committed) {
		k_spin_unlock(&_sched_spinlock, key);
		return -EBUSY;
	}
	k_tid_t report = joint.report;
	joint.report = NULL;
	joint.peer = NULL;
	bool changed = report->base.prio == MELDRT_DEFERRED_PRIORITY &&
		       thread_prio_set_locked(report, MELDRT_REPORT_PRIORITY, false);
	joint_unlock_or_reschedule(key, changed);
	return 0;
}
