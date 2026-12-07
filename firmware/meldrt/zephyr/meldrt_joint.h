#ifndef ZEPHYR_INCLUDE_MELDRT_JOINT_H_
#define ZEPHYR_INCLUDE_MELDRT_JOINT_H_

#include <zephyr/kernel.h>

#define MELDRT_JOINT_MAX_INVOCATIONS 8u
#define MELDRT_JOINT_FRAME_SLOTS 9u
#define MELDRT_JOINT_MAX_BURST_FRAMES 4u

struct meldrt_joint_cost {
	uint32_t cpu_us;
	uint32_t serial_us;
};

struct meldrt_joint_plan {
	uint32_t deadline_us;
	struct meldrt_joint_cost initial;
	struct meldrt_joint_cost branch[2];
	/* Zero preserves the legacy single-invocation estimate. */
	uint32_t invocations[2];
};

/* Deadlines share the same stream origin. UINT32_MAX denotes background. */
struct meldrt_joint_frame_set {
	uint32_t ready;
	uint32_t due_us[MELDRT_JOINT_FRAME_SLOTS];
	uint32_t ticket[MELDRT_JOINT_FRAME_SLOTS];
};

struct meldrt_joint_wire_costs {
	uint32_t now_us;
	uint32_t remaining_us[MELDRT_JOINT_FRAME_SLOTS];
};

/* Costs are supplied at a completed inference invocation. Relative times
 * share the currently admitted epoch's planned arrival.
 */
struct meldrt_joint_checkpoint {
	uint32_t successor, release_us, peer_due_us;
	uint32_t report_left_us, peer_cpu_us, peer_wire_us;
	uint32_t wire_remaining_us, background_us;
};

/* Deadlines and all costs are admitted by a trusted controller. Each on-wire
 * frame is nonpreemptive. The driver can arbitrate again at its boundary.
 * Finish before either registered thread object is reclaimed or reused.
 * Observe the first report stage only for trusted workers whose subsequent
 * nonempty stages execute the same inference. The observation guides ordering.
 */
int meldrt_joint_admit(k_tid_t report, k_tid_t peer, uint32_t epoch,
		       const struct meldrt_joint_plan *report_plan,
		       const struct meldrt_joint_plan *peer_plan,
		       uint32_t serial_remaining_us, uint32_t frame_us, bool observe_shared_cost);
int meldrt_joint_finish(uint32_t epoch);

/* Supervisor or device IRQ supplies the service remaining in the serial
 * queue, including outstanding DMA and the final byte on the wire. If a
 * registered worker's packet has been queued, pass that worker once here.
 */
int meldrt_joint_serial_update(uint32_t epoch, uint32_t serial_remaining_us, k_tid_t queued);

/* Time to send queued background, after the currently active frame. */
int meldrt_joint_serial_queue(uint32_t epoch, uint32_t serial_remaining_us,
			      uint32_t background_us, k_tid_t queued);

/* Only timer/driver backlog updates can skip sampling after CPU order commits.
 * Worker state transitions and explicitly requested observations still publish.
 */
bool meldrt_joint_serial_needs_backlog(uint32_t epoch);

/* A trusted report worker can offer a handoff after it has published a record.
 * Returns 1 if the native scheduler grants the peer precedence, or 0 to continue.
 */
int meldrt_joint_report_progress(uint32_t epoch, uint32_t completed, uint32_t invocation_us,
				 uint32_t serial_remaining_us, uint32_t background_us);
/* Called by the controller before waking the peer. The engine port must use
 * independent model state and scratch space for the two workers.
 * Returns 1 for an immediate peer handoff, 2 to finish the report first,
 * or 0 to leave the next decision to the record boundary.
 */
int meldrt_joint_preempt_at_peer_release(uint32_t epoch, uint32_t completed,
					 uint32_t serial_remaining_us, uint32_t background_us);

/* A trusted worker can forecast its next result for the duration of its model stage. */
int meldrt_joint_serial_expect(uint32_t epoch, uint32_t ready_in_us);

/* Forecast the next record and the service of the records still unpublished. */
int meldrt_joint_serial_expect_record(uint32_t epoch, uint32_t ready_in_us, uint32_t unpublished_us);

/* A supervisor may enable bounded idle time before either worker starts. */
int meldrt_joint_enable_reservation(uint32_t epoch, uint32_t margin_us);

/* Supervisor enables incremental result projection before releasing workers. */
int meldrt_joint_enable_incremental(uint32_t epoch);

/* The controller closes a timed peer's gate before dispatch and opens it
 * at the release event. A thread completing its prior epoch is still ready.
 */
int meldrt_joint_set_peer_released(uint32_t epoch, bool released);

/* Trusted fixed-priority workers can allow a separately released peer
 * to preempt the report's first inference while it is still running.
 */
int meldrt_joint_enable_early_peer(uint32_t epoch, uint32_t prefix_us);
int meldrt_joint_enable_branch_lookahead(uint32_t epoch, uint32_t prefix_us);

/* The admitted peer calls this after handing its packet to the driver. */
int meldrt_joint_commit_early_peer(uint32_t epoch);
/* A registered peer can yield one bounded prefix while its ready records transmit. */
int meldrt_joint_resume_report_prefix(uint32_t epoch, uint32_t queued_wire_us, uint32_t invocation_us);

int meldrt_joint_grant_successor(uint32_t epoch, struct meldrt_joint_checkpoint checkpoint);
/* The admitted controller may loan the idle peer at the next alarm's release. */
int meldrt_joint_grant_released_successor(uint32_t epoch, struct meldrt_joint_checkpoint checkpoint,
					  bool compare_completion);
int meldrt_joint_reserve_successor(uint32_t epoch, struct meldrt_joint_checkpoint checkpoint,
				   uint32_t invocation_us);
int meldrt_joint_commit_successor(uint32_t epoch, uint32_t successor);

/* Include already accumulated dispatch delay in the original deadline clock. */
int meldrt_joint_arrival_lag(uint32_t epoch, uint32_t lag_us);

/* The registered supervisor report worker can carry over a measured prefix
 * completed while the previous batch's UART was draining.
 */
int meldrt_joint_observe_prefix(uint32_t epoch, uint32_t service_us);

/* Check the actual duration of the next frame before putting it on the wire. */
uint32_t meldrt_joint_frame_delay(uint32_t epoch, unsigned selected, uint32_t service_us);
uint32_t meldrt_joint_latency_frame_delay(uint32_t epoch, unsigned selected, uint32_t service_us);
uint32_t meldrt_joint_first_result_delay(uint32_t epoch, uint32_t frame_us, uint32_t until_next_us);
uint32_t meldrt_joint_first_ready_delay(uint32_t epoch, uint32_t frame_us, uint32_t until_next_us,
				       uint32_t queued_wire_us);
uint32_t meldrt_joint_previous_frame_delay(uint32_t epoch, uint32_t service_us,
					 uint32_t queued_due_us, uint32_t queued_service_us);
uint32_t meldrt_joint_fit_serial_frame(uint32_t bytes, uint32_t frames, uint32_t available_us);
uint32_t meldrt_joint_background_window(uint32_t epoch, uint32_t frame_us);

/* A trusted driver selects at frame boundaries. Bits 0 and 1 refer to the
 * registered result streams, bit 2 to background work. If the background
 * frame crosses an upcoming release, retry_us receives a bounded delay.
 */
int meldrt_joint_pick_frame(uint32_t epoch, uint32_t pending, uint32_t *retry_us);
int meldrt_joint_pick_stream_frame(struct meldrt_joint_frame_set frames);
int meldrt_joint_pick_feasible_stream_frame(struct meldrt_joint_frame_set frames,
					    struct meldrt_joint_wire_costs costs);
int meldrt_joint_pick_slack_stream_frame(struct meldrt_joint_frame_set frames, struct meldrt_joint_wire_costs costs,
					 uint32_t finishable, uint32_t guard_us);
/* A return value of slot + MELDRT_JOINT_FRAME_SLOTS grants exactly one frame. */
int meldrt_joint_pick_record_stream_frame(struct meldrt_joint_frame_set frames,
					 struct meldrt_joint_wire_costs costs, uint32_t guard_us);
uint32_t meldrt_joint_uart_burst_count(uint32_t complete_frames, uint32_t frame_us, uint32_t until_release_us,
				     uint32_t selected_due, uint32_t unseen_due);

/* A worker can publish only its own current job's branch, once per epoch. */
__syscall int k_meldrt_joint_stage(uint32_t epoch, uint32_t branch);

/* Commit execution of a continuation at its native scheduling boundary. */
__syscall int k_meldrt_joint_begin(uint32_t epoch);

#include <zephyr/syscalls/meldrt_joint.h>
#endif
