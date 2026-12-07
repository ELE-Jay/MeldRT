//! Cortex-M4F exception and C application boundary.
//!
//! The ready queues and IPC are safe Rust. Only this port owns stack addresses,
//! memory-mapped registers and the single-core interrupt exclusion invariant.

use core::arch::{asm, global_asm};
use core::cell::UnsafeCell;
use core::ffi::c_void;
use core::num::NonZeroU16;
use core::panic::PanicInfo;
use core::ptr::{addr_of_mut, read_volatile, write_volatile};

use crate::schedule::{Kernel, Priority, TaskId, Wait, TASK_CAPACITY};

global_asm!(include_str!("cortex_m4.S"), options(raw));

const STACK_WORDS: usize = 2048;
const STACK_GUARD: u32 = 0xc01d_f00d;
#[cfg(feature = "task-notify")]
const STACK_UNUSED: u32 = 0xa5a5_a5a5;
const INITIAL_FRAME_WORDS: usize = 17;
const CPU_HZ: u32 = 168_000_000;
const TICK_HZ: u32 = 1000;
const ICSR: *mut u32 = 0xe000_ed04 as *mut u32;
const TICK_CONTROL: *mut u32 = 0xe000_e010 as *mut u32;
const THREAD_PSP: u32 = 0xffff_fffd;
const THREAD_PSP_FPU: u32 = 0xffff_ffed;
const OP_SLEEP: u32 = 1;
const OP_TAKE: u32 = 2;
const OP_RECEIVE: u32 = 3;
const OP_EXIT: u32 = 4;
#[cfg(feature = "task-notify")]
const OP_NOTIFY_WAIT: u32 = 5;

type Entry = extern "C" fn(*mut c_void);

extern "C" {
    fn sample_task_switch(opaque_thread: *const c_void);
}

#[derive(Clone, Copy)]
struct Context {
    bottom: usize,
    top: usize,
    saved: usize,
    #[cfg(feature = "task-notify")]
    task: Option<TaskId>,
}

impl Context {
    const EMPTY: Self = Self {
        bottom: 0, top: 0, saved: 0,
        #[cfg(feature = "task-notify")]
        task: None,
    };
}

struct Cpu {
    kernel: Kernel,
    contexts: [Context; TASK_CAPACITY],
    stack_used: usize,
    started: bool,
}

struct SingleCore<T>(UnsafeCell<T>);

// Kernel service entry masks normal interrupts before borrowing this cell.
// NMI and fault handlers never borrow it. This port runs on one CPU.
unsafe impl<T> Sync for SingleCore<T> {}

#[repr(align(8))]
struct StackArena([u32; STACK_WORDS]);

static CPU: SingleCore<Cpu> = SingleCore(UnsafeCell::new(Cpu {
    kernel: Kernel::new(),
    contexts: [Context::EMPTY; TASK_CAPACITY],
    stack_used: 0,
    started: false,
}));
static STACK: SingleCore<StackArena> = SingleCore(UnsafeCell::new(StackArena([0; STACK_WORDS])));

#[no_mangle]
static mut meldrt_fault_code: u32 = 0;

fn with_cpu<T>(f: impl FnOnce(&mut Cpu) -> T) -> T {
    let previous: u32;
    // No caller borrows CPU recursively or runs a callback inside this closure.
    unsafe {
        asm!("mrs {mask}, PRIMASK", "cpsid i", mask = out(reg) previous);
        let result = f(&mut *CPU.0.get());
        asm!("msr PRIMASK, {mask}", mask = in(reg) previous);
        result
    }
}

fn abort(code: u32) -> ! {
    unsafe {
        asm!("cpsid i");
        write_volatile(addr_of_mut!(meldrt_fault_code), code);
        asm!("dsb", "bkpt #0");
    }
    loop {
        core::hint::spin_loop();
    }
}

#[panic_handler]
fn panic(_: &PanicInfo<'_>) -> ! {
    abort(0xff)
}

impl Cpu {
    fn handle(&self, id: TaskId) -> *const c_void {
        (&self.contexts[id.index()] as *const Context).cast()
    }

    #[cfg(feature = "task-notify")]
    fn lookup(&self, handle: *const c_void) -> Option<TaskId> {
        self.contexts.iter().filter_map(|context| context.task).find(|&id| self.handle(id) == handle)
    }

    fn spawn(&mut self, entry: Entry, priority: Priority, bytes: usize) -> Option<TaskId> {
        if self.started || bytes < 256 || bytes % 8 != 0 {
            return None;
        }
        let words = bytes / 4;
        let end = self.stack_used.checked_add(words)?;
        if end > STACK_WORDS {
            return None;
        }
        let id = self.kernel.create(priority, NonZeroU16::new(1).unwrap()).ok()?;
        // Each aligned range is assigned once and exclusively owned by one task.
        // The Cortex-M basic exception frame follows the software-saved registers.
        unsafe {
            let base = addr_of_mut!((*STACK.0.get()).0).cast::<u32>();
            let bottom = base.add(self.stack_used);
            let top = base.add(end);
            let saved = top.sub(INITIAL_FRAME_WORDS);
            bottom.write_volatile(STACK_GUARD);
            #[cfg(feature = "task-notify")]
            for index in 1..words - INITIAL_FRAME_WORDS {
                bottom.add(index).write_volatile(STACK_UNUSED);
            }
            for index in 0..INITIAL_FRAME_WORDS {
                saved.add(index).write(0);
            }
            saved.add(8).write(THREAD_PSP);
            saved.add(14).write(thread_exit as usize as u32 | 1);
            saved.add(15).write(entry as usize as u32 & !1);
            saved.add(16).write(1 << 24);
            self.contexts[id.index()] = Context {
                bottom: bottom as usize, top: top as usize, saved: saved as usize,
                #[cfg(feature = "task-notify")]
                task: Some(id),
            };
        }
        self.stack_used = end;
        Some(id)
    }
}

fn pend_switch() {
    unsafe {
        write_volatile(ICSR, 1 << 28);
        asm!("dsb", "isb");
    }
}

extern "C" fn idle(_: *mut c_void) {
    loop {
        unsafe { asm!("wfi", options(nomem, nostack)) };
    }
}

extern "C" fn thread_exit() -> ! {
    syscall(OP_EXIT, 0);
    abort(7)
}

fn syscall(operation: u32, argument: u32) -> (u32, u32) {
    let (mut code, mut value) = (operation, argument);
    // SVC writes the return values to r0 and r1 in the current thread's frame.
    unsafe { asm!("svc 0", inout("r0") code, inout("r1") value) };
    (code, value)
}

#[no_mangle]
extern "C" fn meldrt_spawn(entry: Option<Entry>, level: u32, stack_bytes: usize) -> *const c_void {
    let Some(entry) = entry else { return core::ptr::null() };
    let Some(priority) = u8::try_from(level).ok().filter(|&p| p < 31).and_then(Priority::new) else {
        return core::ptr::null();
    };
    with_cpu(|cpu| cpu.spawn(entry, priority, stack_bytes).map_or(core::ptr::null(), |id| cpu.handle(id)))
}

#[no_mangle]
extern "C" fn meldrt_start() -> ! {
    if with_cpu(|cpu| cpu.spawn(idle, Priority::IDLE, 512)).is_none() {
        abort(1);
    }
    // PendSV must run below SysTick, SVC and all benchmark device interrupts.
    unsafe {
        let ccr = 0xe000_ed14 as *mut u32;
        write_volatile(ccr, read_volatile(ccr) | (1 << 9));
        write_volatile(0xe000_ed1f as *mut u8, 0x80);
        write_volatile(0xe000_ed22 as *mut u8, 0xff);
        write_volatile(0xe000_ed23 as *mut u8, 0xe0);
        asm!("cpsie i", "svc 0", "udf #0", options(noreturn));
    }
}

#[no_mangle]
extern "C" fn meldrt_first_context() -> usize {
    let saved = with_cpu(|cpu| {
        if cpu.started {
            abort(2);
        }
        let id = cpu.kernel.schedule().unwrap_or_else(|| abort(3));
        cpu.started = true;
        cpu.contexts[id.index()].saved
    });
    unsafe {
        write_volatile(TICK_CONTROL.add(1), CPU_HZ / TICK_HZ - 1);
        write_volatile(TICK_CONTROL.add(2), 0);
        write_volatile(TICK_CONTROL, 7);
    }
    saved
}

fn validate_stack(context: Context, frame: usize, exception_return: u32) {
    let (extra, hardware) = match exception_return {
        THREAD_PSP => (0, 8),
        THREAD_PSP_FPU => (16, 26),
        _ => abort(4),
    };
    if frame < context.bottom + (1 + 9 + extra) * 4 ||
        frame > context.top - hardware * 4 || frame % 8 != 0 ||
        unsafe { read_volatile(context.bottom as *const u32) } != STACK_GUARD {
        abort(5);
    }
}

#[no_mangle]
extern "C" fn meldrt_stack_check(frame: usize, exception_return: u32) {
    with_cpu(|cpu| {
        let id = cpu.kernel.current().unwrap_or_else(|| abort(3));
        validate_stack(cpu.contexts[id.index()], frame, exception_return);
    });
}

#[no_mangle]
extern "C" fn meldrt_switch(saved: usize) -> usize {
    let (next_sp, switched) = with_cpu(|cpu| {
        let old = cpu.kernel.current().unwrap_or_else(|| abort(3));
        cpu.contexts[old.index()].saved = saved;
        let new = cpu.kernel.schedule().unwrap_or_else(|| abort(3));
        let switch = (old != new).then(|| cpu.handle(new));
        (cpu.contexts[new.index()].saved, switch)
    });
    if let Some(handle) = switched {
        // Callback observes the task chosen for the exception return.
        unsafe { sample_task_switch(handle) };
    }
    next_sp
}

#[no_mangle]
extern "C" fn SysTick_Handler() {
    if with_cpu(|cpu| cpu.kernel.tick()) {
        pend_switch();
    }
}

#[no_mangle]
extern "C" fn meldrt_service(frame: *mut u32, exception_return: u32) {
    with_cpu(|cpu| {
        let id = cpu.kernel.current().unwrap_or_else(|| abort(3));
        validate_stack(cpu.contexts[id.index()], frame as usize, exception_return);
        // The checked frame belongs to the suspended calling thread. Its first
        // two words are r0 and r1 in basic and extended Cortex-M frames.
        let (operation, argument) = unsafe { (frame.read(), frame.add(1).read()) };
        let result = match operation {
            OP_SLEEP => (u32::from(cpu.kernel.sleep(argument).is_ok()), 0),
            OP_TAKE => (u32::from(cpu.kernel.semaphore_take().is_ok()), 0),
            OP_RECEIVE => match cpu.kernel.mailbox_receive() {
                Ok(Wait::Complete(value)) => (1, value),
                Ok(Wait::Blocked) => (0, 0),
                Err(_) => abort(6),
            },
            OP_EXIT => (u32::from(cpu.kernel.finish().is_ok()), 0),
            #[cfg(feature = "task-notify")]
            OP_NOTIFY_WAIT => (u32::from(cpu.kernel.take_notification().is_ok()), 0),
            _ => abort(6),
        };
        unsafe {
            frame.write(result.0);
            frame.add(1).write(result.1);
        }
        if cpu.kernel.needs_schedule() {
            pend_switch();
        }
    });
}

#[no_mangle]
extern "C" fn meldrt_sleep(ticks: u32) -> u32 {
    syscall(OP_SLEEP, ticks).0
}

#[no_mangle]
extern "C" fn meldrt_take() -> u32 {
    syscall(OP_TAKE, 0).0
}

#[no_mangle]
extern "C" fn meldrt_receive() -> u32 {
    loop {
        let (ready, value) = syscall(OP_RECEIVE, 0);
        if ready != 0 {
            return value;
        }
    }
}

#[no_mangle]
extern "C" fn meldrt_give() -> u32 {
    with_cpu(|cpu| {
        let success = cpu.kernel.semaphore_give().is_ok();
        if cpu.started && cpu.kernel.needs_schedule() {
            pend_switch();
        }
        u32::from(success)
    })
}

#[cfg(feature = "task-notify")]
#[no_mangle]
extern "C" fn meldrt_wait_notification() -> u32 {
    syscall(OP_NOTIFY_WAIT, 0).0
}

#[cfg(feature = "task-notify")]
#[no_mangle]
extern "C" fn meldrt_notify_task(handle: *const c_void) -> u32 {
    with_cpu(|cpu| {
        let success = cpu.lookup(handle).is_some_and(|id| cpu.kernel.notify(id).is_ok());
        if success && cpu.started && cpu.kernel.needs_schedule() {
            pend_switch();
        }
        u32::from(success)
    })
}

#[cfg(feature = "task-notify")]
#[no_mangle]
extern "C" fn meldrt_notify_at_priority(handle: *const c_void, level: u32) -> u32 {
    let Some(priority) = u8::try_from(level).ok().filter(|&p| p < 31).and_then(Priority::new) else {
        return 0;
    };
    with_cpu(|cpu| {
        let success = cpu.lookup(handle).is_some_and(|id| cpu.kernel.notify_at_priority(id, priority).is_ok());
        if success && cpu.started && cpu.kernel.needs_schedule() {
            pend_switch();
        }
        u32::from(success)
    })
}

#[cfg(feature = "task-notify")]
#[no_mangle]
extern "C" fn meldrt_current_task() -> *const c_void {
    with_cpu(|cpu| cpu.kernel.current().map_or(core::ptr::null(), |id| cpu.handle(id)))
}

#[cfg(feature = "task-notify")]
#[no_mangle]
extern "C" fn meldrt_stack_free_words(handle: *const c_void) -> usize {
    with_cpu(|cpu| {
        let Some(id) = cpu.lookup(handle) else { return 0 };
        let context = cpu.contexts[id.index()];
        let first = context.bottom + 4;
        (first..context.top).step_by(4)
            .take_while(|&word| unsafe { read_volatile(word as *const u32) == STACK_UNUSED })
            .count()
    })
}

#[no_mangle]
extern "C" fn meldrt_send(value: u32) -> u32 {
    with_cpu(|cpu| {
        let success = cpu.kernel.mailbox_send(value).is_ok();
        if cpu.started && cpu.kernel.needs_schedule() {
            pend_switch();
        }
        u32::from(success)
    })
}
