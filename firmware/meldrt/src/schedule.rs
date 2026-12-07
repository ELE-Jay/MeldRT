//! Fixed-priority, single-core scheduling using bounded slot indices.
#![forbid(unsafe_code)]

use core::num::NonZeroU16;

pub const TASK_CAPACITY: usize = 8;
const PRIORITIES: usize = 32;
const MAILBOX_CAPACITY: usize = 8;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Priority(u8);

impl Priority {
    pub const IDLE: Self = Self(31);

    pub const fn new(level: u8) -> Option<Self> {
        if (level as usize) < PRIORITIES { Some(Self(level)) } else { None }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct TaskId(u8);

impl TaskId {
    pub fn index(self) -> usize {
        usize::from(self.0)
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    TasksFull,
    NoRunningTask,
    DelayOutOfRange,
    SemaphoreFull,
    MailboxFull,
    #[cfg(feature = "task-notify")]
    InvalidTask,
    #[cfg(feature = "task-notify")]
    NotificationFull,
    #[cfg(feature = "task-notify")]
    NotWaitingForNotification,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Wait<T> {
    Complete(T),
    Blocked,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum State {
    Ready,
    Running,
    Sleeping(u32),
    Semaphore,
    Mailbox,
    #[cfg(feature = "task-notify")]
    Notification,
    Finished,
}

#[derive(Clone, Copy)]
struct Task {
    priority: Priority,
    quantum: NonZeroU16,
    remaining: u16,
    state: State,
    next: Option<TaskId>,
    wait_order: u64,
    message: Option<u32>,
    #[cfg(feature = "task-notify")]
    notifications: u8,
}

#[derive(Clone, Copy, Default)]
struct ReadyQueue {
    head: Option<TaskId>,
    tail: Option<TaskId>,
}

pub struct Kernel {
    tasks: [Option<Task>; TASK_CAPACITY],
    ready: [ReadyQueue; PRIORITIES],
    nonempty: u32,
    current: Option<TaskId>,
    rotate: bool,
    ticks: u32,
    wait_order: u64,
    semaphore: u8,
    mailbox: [u32; MAILBOX_CAPACITY],
    mailbox_head: usize,
    mailbox_len: usize,
}

impl Kernel {
    pub const fn new() -> Self {
        Self {
            tasks: [None; TASK_CAPACITY],
            ready: [ReadyQueue { head: None, tail: None }; PRIORITIES],
            nonempty: 0,
            current: None,
            rotate: false,
            ticks: 0,
            wait_order: 0,
            semaphore: 0,
            mailbox: [0; MAILBOX_CAPACITY],
            mailbox_head: 0,
            mailbox_len: 0,
        }
    }

    pub fn create(&mut self, priority: Priority, quantum: NonZeroU16) -> Result<TaskId, Error> {
        let index = self.tasks.iter().position(Option::is_none).ok_or(Error::TasksFull)?;
        let id = TaskId(index as u8);
        self.tasks[index] = Some(Task {
            priority,
            quantum,
            remaining: quantum.get(),
            state: State::Ready,
            next: None,
            wait_order: 0,
            message: None,
            #[cfg(feature = "task-notify")]
            notifications: 0,
        });
        self.enqueue(id, true);
        Ok(id)
    }

    pub fn current(&self) -> Option<TaskId> {
        self.current
    }

    #[cfg(feature = "task-notify")]
    pub fn is_running(&self, id: TaskId) -> bool {
        self.running() == Ok(id)
    }

    fn running(&self) -> Result<TaskId, Error> {
        self.current.filter(|&id| self.task(id).state == State::Running).ok_or(Error::NoRunningTask)
    }

    fn task(&self, id: TaskId) -> &Task {
        self.tasks[id.index()].as_ref().expect("unallocated task slot")
    }

    fn task_mut(&mut self, id: TaskId) -> &mut Task {
        self.tasks[id.index()].as_mut().expect("unallocated task slot")
    }

    fn enqueue(&mut self, id: TaskId, at_front: bool) {
        let priority = usize::from(self.task(id).priority.0);
        let mut queue = self.ready[priority];
        if at_front {
            self.task_mut(id).next = queue.head;
            queue.head = Some(id);
            queue.tail = queue.tail.or(Some(id));
        } else {
            self.task_mut(id).next = None;
            if let Some(tail) = queue.tail {
                self.task_mut(tail).next = Some(id);
            } else {
                queue.head = Some(id);
            }
            queue.tail = Some(id);
        }
        self.ready[priority] = queue;
        self.nonempty |= 1 << priority;
    }

    fn highest_ready(&self) -> Option<usize> {
        (self.nonempty != 0).then(|| self.nonempty.trailing_zeros() as usize)
    }

    fn dequeue_highest(&mut self) -> Option<TaskId> {
        let priority = self.highest_ready()?;
        let id = self.ready[priority].head.expect("empty ready queue");
        let next = self.task_mut(id).next.take();
        self.ready[priority].head = next;
        if next.is_none() {
            self.ready[priority].tail = None;
            self.nonempty &= !(1 << priority);
        }
        Some(id)
    }

    pub fn needs_schedule(&self) -> bool {
        let Ok(current) = self.running() else { return true };
        let priority = usize::from(self.task(current).priority.0);
        self.highest_ready().is_some_and(|ready| ready < priority || (ready == priority && self.rotate))
    }

    pub fn schedule(&mut self) -> Option<TaskId> {
        if !self.needs_schedule() {
            self.rotate = false;
            return self.current;
        }
        if let Ok(current) = self.running() {
            self.task_mut(current).state = State::Ready;
            // Higher-priority preemption preserves the current task's place and quantum.
            self.enqueue(current, !self.rotate);
        }
        self.rotate = false;
        self.current = self.dequeue_highest();
        if let Some(id) = self.current {
            self.task_mut(id).state = State::Running;
        }
        self.current
    }

    pub fn yield_now(&mut self) -> Result<(), Error> {
        let id = self.running()?;
        let task = self.task_mut(id);
        task.remaining = task.quantum.get();
        self.rotate = true;
        Ok(())
    }

    pub fn sleep(&mut self, delay: u32) -> Result<(), Error> {
        if delay == 0 {
            return self.yield_now();
        }
        if delay > i32::MAX as u32 {
            return Err(Error::DelayOutOfRange);
        }
        let id = self.running()?;
        self.task_mut(id).state = State::Sleeping(self.ticks.wrapping_add(delay));
        Ok(())
    }

    /// Complete a timed wait early after a peripheral interrupt.
    pub fn wake_sleeping(&mut self, id: TaskId) -> bool {
        if let Some(Task { state: State::Sleeping(_), .. }) = self.tasks[id.index()] {
            self.wake(id);
            true
        } else {
            false
        }
    }

    pub fn tick(&mut self) -> bool {
        self.ticks = self.ticks.wrapping_add(1);
        for index in 0..TASK_CAPACITY {
            if let Some(Task { state: State::Sleeping(due), .. }) = self.tasks[index] {
                if (self.ticks.wrapping_sub(due) as i32) >= 0 {
                    self.wake(TaskId(index as u8));
                }
            }
        }
        if let Ok(id) = self.running() {
            let task = self.task_mut(id);
            task.remaining -= 1;
            if task.remaining == 0 {
                task.remaining = task.quantum.get();
                self.rotate = true;
            }
        }
        let changed = self.needs_schedule();
        if !changed {
            self.rotate = false;
        }
        changed
    }

    pub fn finish(&mut self) -> Result<(), Error> {
        let id = self.running()?;
        self.task_mut(id).state = State::Finished;
        Ok(())
    }

    fn block(&mut self, id: TaskId, state: State) {
        self.wait_order = self.wait_order.wrapping_add(1);
        let order = self.wait_order;
        let task = self.task_mut(id);
        task.wait_order = order;
        task.state = state;
    }

    fn waiter(&self, state: State) -> Option<TaskId> {
        self.tasks.iter().enumerate().filter_map(|(index, slot)| {
            slot.as_ref().filter(|task| task.state == state).map(|task| (index, task))
        }).min_by_key(|(_, task)| {
            (task.priority.0, u64::MAX - self.wait_order.wrapping_sub(task.wait_order))
        }).map(|(index, _)| TaskId(index as u8))
    }

    fn wake(&mut self, id: TaskId) {
        self.task_mut(id).state = State::Ready;
        self.enqueue(id, true);
    }

    pub fn semaphore_take(&mut self) -> Result<Wait<()>, Error> {
        let id = self.running()?;
        if self.semaphore != 0 {
            self.semaphore -= 1;
            return Ok(Wait::Complete(()));
        }
        self.block(id, State::Semaphore);
        Ok(Wait::Blocked)
    }

    pub fn semaphore_give(&mut self) -> Result<(), Error> {
        if let Some(id) = self.waiter(State::Semaphore) {
            self.wake(id);
        } else {
            self.semaphore = self.semaphore.checked_add(1).ok_or(Error::SemaphoreFull)?;
        }
        Ok(())
    }

    #[cfg(feature = "task-notify")]
    pub fn take_notification(&mut self) -> Result<Wait<()>, Error> {
        let id = self.running()?;
        let task = self.task_mut(id);
        if task.notifications != 0 {
            task.notifications -= 1;
            return Ok(Wait::Complete(()));
        }
        self.block(id, State::Notification);
        Ok(Wait::Blocked)
    }

    #[cfg(feature = "task-notify")]
    pub fn notify(&mut self, id: TaskId) -> Result<(), Error> {
        let task = self.tasks[id.index()].as_mut().ok_or(Error::InvalidTask)?;
        if task.state == State::Finished {
            return Err(Error::InvalidTask);
        }
        if task.state == State::Notification {
            self.wake(id);
        } else {
            task.notifications = task.notifications.checked_add(1).ok_or(Error::NotificationFull)?;
        }
        Ok(())
    }

    #[cfg(feature = "task-notify")]
    pub fn notify_at_priority(&mut self, id: TaskId, priority: Priority) -> Result<(), Error> {
        let task = self.tasks[id.index()].as_mut().ok_or(Error::InvalidTask)?;
        if task.state != State::Notification {
            return Err(Error::NotWaitingForNotification);
        }
        task.priority = priority;
        self.wake(id);
        Ok(())
    }

    pub fn mailbox_receive(&mut self) -> Result<Wait<u32>, Error> {
        let id = self.running()?;
        if let Some(value) = self.task_mut(id).message.take() {
            return Ok(Wait::Complete(value));
        }
        if self.mailbox_len == 0 {
            self.block(id, State::Mailbox);
            return Ok(Wait::Blocked);
        }
        let value = self.mailbox[self.mailbox_head];
        self.mailbox_head = (self.mailbox_head + 1) % MAILBOX_CAPACITY;
        self.mailbox_len -= 1;
        Ok(Wait::Complete(value))
    }

    pub fn mailbox_send(&mut self, value: u32) -> Result<(), Error> {
        if let Some(id) = self.waiter(State::Mailbox) {
            self.task_mut(id).message = Some(value);
            self.wake(id);
        } else {
            if self.mailbox_len == MAILBOX_CAPACITY {
                return Err(Error::MailboxFull);
            }
            let tail = (self.mailbox_head + self.mailbox_len) % MAILBOX_CAPACITY;
            self.mailbox[tail] = value;
            self.mailbox_len += 1;
        }
        Ok(())
    }
}

impl Default for Kernel {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn task(kernel: &mut Kernel, level: u8, ticks: u16) -> TaskId {
        kernel.create(Priority::new(level).unwrap(), NonZeroU16::new(ticks).unwrap()).unwrap()
    }

    #[test]
    fn higher_priority_preempts_without_losing_the_current_quantum() {
        let mut kernel = Kernel::new();
        let peer = task(&mut kernel, 5, 2);
        let low = task(&mut kernel, 5, 2);
        assert_eq!(kernel.schedule(), Some(low));
        assert!(!kernel.tick());
        let high = task(&mut kernel, 1, 2);
        assert!(kernel.needs_schedule());
        assert_eq!(kernel.schedule(), Some(high));
        kernel.sleep(5).unwrap();
        assert_eq!(kernel.schedule(), Some(low));
        assert!(kernel.tick());
        assert_eq!(kernel.schedule(), Some(peer));
    }

    #[test]
    fn equal_priority_rotates_and_lower_priority_runs_only_after_blocking() {
        let mut kernel = Kernel::new();
        let idle = task(&mut kernel, 31, 1);
        let a = task(&mut kernel, 5, 2);
        let b = task(&mut kernel, 5, 2);
        assert_eq!(kernel.schedule(), Some(b));
        assert!(!kernel.tick());
        assert!(kernel.tick());
        assert_eq!(kernel.schedule(), Some(a));
        assert!(!kernel.tick());
        kernel.yield_now().unwrap();
        assert_eq!(kernel.schedule(), Some(b));
        assert!(!kernel.tick());
        kernel.sleep(4).unwrap();
        assert_eq!(kernel.schedule(), Some(a));
        assert!(!kernel.tick());
        kernel.sleep(2).unwrap();
        assert_eq!(kernel.schedule(), Some(idle));
        assert!(!kernel.tick());
        assert!(kernel.tick());
        assert_eq!(kernel.schedule(), Some(a));
    }

    #[test]
    fn sleep_wraps_at_u32_and_rejects_ambiguous_delays() {
        let mut kernel = Kernel::new();
        let idle = task(&mut kernel, 31, 1);
        let high = task(&mut kernel, 1, 1);
        kernel.ticks = u32::MAX - 1;
        assert_eq!(kernel.schedule(), Some(high));
        assert_eq!(kernel.sleep(u32::MAX), Err(Error::DelayOutOfRange));
        kernel.sleep(3).unwrap();
        assert_eq!(kernel.schedule(), Some(idle));
        assert!(!kernel.tick());
        assert!(!kernel.tick());
        assert!(kernel.tick());
        assert_eq!(kernel.schedule(), Some(high));
    }

    #[test]
    fn peripheral_wakeup_does_not_leave_a_second_tick_wakeup() {
        let mut kernel = Kernel::new();
        let waiter = task(&mut kernel, 1, 1);
        let low = task(&mut kernel, 2, 1);
        assert_eq!(kernel.schedule(), Some(waiter));
        kernel.sleep(2).unwrap();
        assert_eq!(kernel.schedule(), Some(low));
        assert!(kernel.wake_sleeping(waiter));
        assert!(!kernel.wake_sleeping(waiter));
        assert!(!kernel.wake_sleeping(low));
        assert_eq!(kernel.schedule(), Some(waiter));
        kernel.finish().unwrap();
        assert_eq!(kernel.schedule(), Some(low));
        assert!(!kernel.tick());
        assert!(!kernel.tick());
        assert!(!kernel.wake_sleeping(waiter));
    }

    #[test]
    fn semaphore_delivers_the_oldest_waiter_at_the_best_priority() {
        let mut kernel = Kernel::new();
        let idle = task(&mut kernel, 31, 1);
        let b = task(&mut kernel, 5, 1);
        let a = task(&mut kernel, 5, 1);
        let high = task(&mut kernel, 1, 1);
        for expected in [high, a, b] {
            assert_eq!(kernel.schedule(), Some(expected));
            assert_eq!(kernel.semaphore_take().unwrap(), Wait::Blocked);
        }
        assert_eq!(kernel.schedule(), Some(idle));
        for expected in [high, a, b] {
            kernel.semaphore_give().unwrap();
            assert_eq!(kernel.schedule(), Some(expected));
            kernel.finish().unwrap();
            assert_eq!(kernel.schedule(), Some(idle));
        }
        for _ in 0..u8::MAX {
            kernel.semaphore_give().unwrap();
        }
        assert_eq!(kernel.semaphore_give(), Err(Error::SemaphoreFull));
        assert_eq!(kernel.semaphore_take().unwrap(), Wait::Complete(()));
        kernel.semaphore_give().unwrap();
    }

    #[test]
    fn mailbox_reserves_delivery_then_preserves_fifo_when_full() {
        let mut kernel = Kernel::new();
        let low = task(&mut kernel, 5, 1);
        let high = task(&mut kernel, 1, 1);
        assert_eq!(kernel.schedule(), Some(high));
        assert_eq!(kernel.mailbox_receive().unwrap(), Wait::Blocked);
        assert_eq!(kernel.schedule(), Some(low));
        kernel.mailbox_send(11).unwrap();
        kernel.mailbox_send(22).unwrap();
        assert_eq!(kernel.schedule(), Some(high));
        assert_eq!(kernel.mailbox_receive().unwrap(), Wait::Complete(11));
        assert_eq!(kernel.mailbox_receive().unwrap(), Wait::Complete(22));
        for value in 0..MAILBOX_CAPACITY as u32 {
            kernel.mailbox_send(value).unwrap();
        }
        assert_eq!(kernel.mailbox_send(100), Err(Error::MailboxFull));
        for value in 0..MAILBOX_CAPACITY as u32 {
            assert_eq!(kernel.mailbox_receive().unwrap(), Wait::Complete(value));
        }
    }

    #[test]
    fn task_slots_remain_bounded_and_finished_slots_are_not_reassigned() {
        let mut kernel = Kernel::new();
        let quantum = NonZeroU16::new(1).unwrap();
        assert_eq!(Priority::new(32), None);
        for _ in 0..TASK_CAPACITY {
            task(&mut kernel, 2, 1);
        }
        for _ in 0..TASK_CAPACITY {
            assert!(kernel.schedule().is_some());
            kernel.finish().unwrap();
        }
        assert_eq!(kernel.schedule(), None);
        assert_eq!(kernel.create(Priority::IDLE, quantum), Err(Error::TasksFull));
    }

    #[cfg(feature = "task-notify")]
    #[test]
    fn notifications_wake_only_the_addressed_task_and_preserve_queued_events() {
        let mut kernel = Kernel::new();
        let idle = task(&mut kernel, 31, 1);
        let a = task(&mut kernel, 1, 1);
        let b = task(&mut kernel, 2, 1);
        for expected in [a, b] {
            assert_eq!(kernel.schedule(), Some(expected));
            assert_eq!(kernel.take_notification(), Ok(Wait::Blocked));
        }
        assert_eq!(kernel.schedule(), Some(idle));
        kernel.notify(b).unwrap();
        assert_eq!(kernel.schedule(), Some(b));
        kernel.notify(a).unwrap();
        kernel.notify(a).unwrap();
        assert_eq!(kernel.schedule(), Some(a));
        assert_eq!(kernel.take_notification(), Ok(Wait::Complete(())));
        assert_eq!(kernel.take_notification(), Ok(Wait::Blocked));
        assert_eq!(kernel.schedule(), Some(b));
    }

    #[cfg(feature = "task-notify")]
    #[test]
    fn notification_dispatches_a_waiter_at_its_request_priority() {
        let mut kernel = Kernel::new();
        let a = task(&mut kernel, 1, 1);
        let b = task(&mut kernel, 2, 1);
        assert_eq!(kernel.schedule(), Some(a));
        assert_eq!(kernel.take_notification(), Ok(Wait::Blocked));
        assert_eq!(kernel.schedule(), Some(b));
        kernel.notify_at_priority(a, Priority::new(3).unwrap()).unwrap();
        assert_eq!(kernel.schedule(), Some(b));
        assert_eq!(kernel.notify_at_priority(a, Priority::new(0).unwrap()), Err(Error::NotWaitingForNotification));
        kernel.sleep(1).unwrap();
        assert_eq!(kernel.schedule(), Some(a));
    }
}
