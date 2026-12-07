#![no_std]
#![no_main]
#![feature(asm_experimental_arch)]

// Espressif provides the reset and exception frames. MeldRT owns every thread
// slot and scheduling decision on PRO CPU. The application CPU stays parked.

use core::arch::asm;
use core::cell::UnsafeCell;
use core::ffi::{c_char, c_void};
use core::num::NonZeroU16;
use core::panic::PanicInfo;
use core::ptr::{addr_of_mut, read_volatile, write_volatile};

use esp_hal::clock::{Clocks, CpuClock};
use esp_hal::trapframe::TrapFrame;
use esp_hal::interrupt::InterruptConfigurable;
use esp_hal::uart::{Config as UartConfig, Uart, UartInterrupt};
use esp_hal::xtensa_lx::{interrupt, timer};
use esp_hal::Blocking;
use meldrt::schedule::{Kernel, Priority, TaskId, Wait, TASK_CAPACITY};

const CPU_HZ: u32 = 240_000_000;
const TICK_HZ: u32 = 1000;
const TICK_CYCLES: u32 = CPU_HZ / TICK_HZ;
const TIMER0: u32 = 1 << 6;
// Both sources run at level 1, so a switch cannot preempt a tick handler.
const SOFTWARE0: u32 = 1 << 7;
const STACK_WORDS: usize = 20 * 1024 / 4;
const STACK_GUARD: u32 = 0x4d45_4c44;
const WINDOWED_CALL4: u32 = (1 << 18) | (1 << 16);
const UART_TX_TIMEOUT_TICKS: u32 = 20;

type Entry = extern "C" fn(*mut c_void);

extern "C" {
    fn ets_printf(format: *const c_char, ...) -> core::ffi::c_int;
    fn meldrt_esp_prepare_app() -> core::ffi::c_int;
    fn meldrt_esp_trace(handle: *const c_void);
}

struct Slot {
    id: Option<TaskId>,
    frame: Option<TrapFrame>,
    bottom: usize,
    top: usize,
}

impl Slot {
    const EMPTY: Self = Self { id: None, frame: None, bottom: 0, top: 0 };

    fn handle(&self) -> *const c_void {
        (self as *const Self).cast()
    }

    fn check_stack(&self, frame: &TrapFrame) {
        let sp = frame.A1 as usize;
        if sp < self.bottom + 256 || sp > self.top || sp % 16 != 0 ||
            unsafe { read_volatile(self.bottom as *const u32) } != STACK_GUARD {
            abort(5);
        }
    }
}

struct Port {
    kernel: Kernel,
    tasks: [Slot; TASK_CAPACITY],
    stack_words: usize,
    next_tick: u32,
    started: bool,
    uart: Option<Uart<'static, Blocking>>,
    uart_waiter: Option<TaskId>,
    tx_done_irqs: u32,
}

struct ProCpu<T>(UnsafeCell<T>);
// The application core never enters this image. Access masks CPU interrupts,
// apart from the disjoint stack ranges owned by individual threads.
unsafe impl<T> Sync for ProCpu<T> {}

#[repr(align(16))]
struct StackArena([u32; STACK_WORDS]);

static PORT: ProCpu<Port> = ProCpu(UnsafeCell::new(Port {
    kernel: Kernel::new(),
    tasks: [const { Slot::EMPTY }; TASK_CAPACITY],
    stack_words: 0,
    next_tick: 0,
    started: false,
    uart: None,
    uart_waiter: None,
    tx_done_irqs: 0,
}));
static STACKS: ProCpu<StackArena> = ProCpu(UnsafeCell::new(StackArena([0; STACK_WORDS])));

fn masked<T>(operation: impl FnOnce() -> T) -> T {
    let ps: u32;
    unsafe { asm!("rsil {0}, 15", out(reg) ps, options(nostack)) };
    let result = operation();
    unsafe { asm!("wsr.ps {0}", "rsync", in(reg) ps, options(nostack)) };
    result
}

fn with_port<T>(operation: impl FnOnce(&mut Port) -> T) -> T {
    masked(|| unsafe { operation(&mut *PORT.0.get()) })
}

fn abort(code: u32) -> ! {
    unsafe { ets_printf(c"MELDRT FAIL %u\n".as_ptr(), code) };
    loop {
        core::hint::spin_loop();
    }
}

#[panic_handler]
fn panic(_: &PanicInfo<'_>) -> ! {
    abort(255)
}

impl Port {
    fn spawn(&mut self, entry: Entry, argument: *mut c_void, priority: Priority, bytes: usize)
        -> Option<*const c_void>
    {
        if self.started || bytes < 512 || bytes % 16 != 0 {
            return None;
        }
        let end = self.stack_words.checked_add(bytes / 4)?;
        if end > STACK_WORDS {
            return None;
        }
        let id = self.kernel.create(priority, NonZeroU16::new(1).unwrap()).ok()?;
        let (bottom, top) = unsafe {
            let base = addr_of_mut!((*STACKS.0.get()).0).cast::<u32>();
            let bottom = base.add(self.stack_words);
            let top = base.add(end);
            write_volatile(bottom, STACK_GUARD);
            // Initial window spill area for a synthetic call4.
            top.sub(4).write(0);
            top.sub(3).write(top as u32);
            top.sub(2).write(0);
            top.sub(1).write(0);
            (bottom as usize, top as usize)
        };
        let frame = TrapFrame {
            PC: thread_entry as usize as u32,
            PS: WINDOWED_CALL4,
            A1: top as u32,
            A6: entry as usize as u32,
            A7: argument as u32,
            ..Default::default()
        };
        self.tasks[id.index()] = Slot { id: Some(id), frame: Some(frame), bottom, top };
        self.stack_words = end;
        Some(self.tasks[id.index()].handle())
    }
}

fn request_dispatch() {
    unsafe { interrupt::set(SOFTWARE0) };
}

fn current(port: &Port) -> TaskId {
    port.kernel.current().unwrap_or_else(|| abort(6))
}

fn await_dispatch(id: TaskId) {
    // INTSET may be observed just after restoring PS. A blocked service can
    // finish only when this very thread is marked running again.
    while !with_port(|port| port.kernel.is_running(id)) {
        core::hint::spin_loop();
    }
}

extern "C" fn idle(_: *mut c_void) {
    loop {
        unsafe { asm!("waiti 0", options(nostack)) };
    }
}

extern "C" fn thread_entry(entry: Entry, argument: *mut c_void) -> ! {
    entry(argument);
    with_port(|port| {
        if port.kernel.finish().is_err() {
            abort(7);
        }
        request_dispatch();
    });
    loop {
        core::hint::spin_loop();
    }
}

#[esp_hal::ram]
#[export_name = "Software0"]
extern "C" fn reschedule(_: u32, trapped: &mut TrapFrame) {
    unsafe { interrupt::clear(SOFTWARE0) };
    let selected = with_port(|port| {
        let old = port.kernel.current();
        let new = port.kernel.schedule().unwrap_or_else(|| abort(8));
        if old == Some(new) {
            return None;
        }
        if let Some(old) = old {
            let slot = &mut port.tasks[old.index()];
            slot.check_stack(trapped);
            slot.frame = Some(*trapped);
        }
        let next = &port.tasks[new.index()];
        *trapped = next.frame.unwrap_or_else(|| abort(9));
        next.check_stack(trapped);
        Some(next.handle())
    });
    if let Some(handle) = selected {
        unsafe { meldrt_esp_trace(handle) };
    }
}

#[esp_hal::ram]
#[export_name = "Timer0"]
extern "C" fn tick(_: u32, _: &mut TrapFrame) {
    with_port(|port| {
        let delta = timer::get_cycle_count().wrapping_sub(port.next_tick);
        let count = delta / TICK_CYCLES + 1;
        if count > 16 {
            abort(10);
        }
        port.next_tick = port.next_tick.wrapping_add(count * TICK_CYCLES);
        timer::set_ccompare0(port.next_tick);
        let mut dispatch = false;
        for _ in 0..count {
            dispatch |= port.kernel.tick();
        }
        if dispatch {
            request_dispatch();
        }
    });
}

#[no_mangle]
extern "C" fn meldrt_esp_cycle() -> u32 {
    timer::get_cycle_count()
}

#[no_mangle]
extern "C" fn meldrt_esp_spawn(entry: Option<Entry>, argument: *mut c_void, level: u32, stack: usize)
    -> *const c_void
{
    let priority = u8::try_from(level).ok().filter(|p| *p < 31).and_then(Priority::new);
    match (entry, priority) {
        (Some(entry), Some(priority)) => with_port(|port| {
            port.spawn(entry, argument, priority, stack).unwrap_or(core::ptr::null())
        }),
        _ => core::ptr::null(),
    }
}

#[no_mangle]
extern "C" fn meldrt_esp_sleep(milliseconds: u32) {
    let id = with_port(|port| {
        let id = current(port);
        if port.kernel.sleep(milliseconds).is_err() {
            abort(11);
        }
        request_dispatch();
        id
    });
    await_dispatch(id);
}

#[no_mangle]
extern "C" fn meldrt_esp_notify(handle: *const c_void) {
    with_port(|port| {
        let id = port.tasks.iter().find(|slot| slot.handle() == handle)
            .and_then(|slot| slot.id).unwrap_or_else(|| abort(12));
        if port.kernel.notify(id).is_err() {
            abort(13);
        }
        if port.kernel.needs_schedule() {
            request_dispatch();
        }
    });
}

#[no_mangle]
extern "C" fn meldrt_esp_wait() {
    let blocked = with_port(|port| match port.kernel.take_notification() {
        Ok(Wait::Complete(())) => None,
        Ok(Wait::Blocked) => {
            request_dispatch();
            Some(current(port))
        }
        Err(_) => abort(14),
    });
    if let Some(id) = blocked {
        await_dispatch(id);
    }
}

#[no_mangle]
extern "C" fn meldrt_esp_complete() {
    with_port(|port| {
        if port.kernel.semaphore_give().is_err() {
            abort(15);
        }
        if port.kernel.needs_schedule() {
            request_dispatch();
        }
    });
}

#[no_mangle]
extern "C" fn meldrt_esp_wait_done() {
    let blocked = with_port(|port| match port.kernel.semaphore_take() {
        Ok(Wait::Complete(())) => None,
        Ok(Wait::Blocked) => {
            request_dispatch();
            Some(current(port))
        }
        Err(_) => abort(16),
    });
    if let Some(id) = blocked {
        await_dispatch(id);
    }
}

#[no_mangle]
unsafe extern "C" fn meldrt_esp_write(data: *const u8, len: usize) {
    // Copy a single frame into idle hardware while registering the waiter.
    if data.is_null() || len == 0 || len > 128 {
        abort(17);
    }
    let bytes = unsafe { core::slice::from_raw_parts(data, len) };
    let id = with_port(|port| {
        let id = current(port);
        let uart = port.uart.as_mut().unwrap_or_else(|| abort(17));
        if port.uart_waiter.is_some() || uart.flush().is_err() {
            abort(17);
        }
        uart.clear_interrupts(UartInterrupt::TxDone.into());
        if uart.write_bytes(bytes).ok() != Some(len) ||
            port.kernel.sleep(UART_TX_TIMEOUT_TICKS).is_err() {
            abort(18);
        }
        port.uart_waiter = Some(id);
        uart.listen(UartInterrupt::TxDone);
        request_dispatch();
        id
    });
    await_dispatch(id);
    with_port(|port| {
        let uart = port.uart.as_mut().unwrap_or_else(|| abort(17));
        if port.uart_waiter.is_some() || uart.flush().is_err() {
            abort(19);
        }
    });
}

#[esp_hal::handler]
fn uart0_tx_done() {
    with_port(|port| {
        let uart = port.uart.as_mut().unwrap_or_else(|| abort(17));
        if !uart.interrupts().contains(UartInterrupt::TxDone) {
            return;
        }
        uart.unlisten(UartInterrupt::TxDone);
        uart.clear_interrupts(UartInterrupt::TxDone.into());
        if let Some(id) = port.uart_waiter.take() {
            if !port.kernel.wake_sleeping(id) {
                abort(19);
            }
            port.tx_done_irqs += 1;
            if port.kernel.needs_schedule() {
                request_dispatch();
            }
        }
    });
}

#[no_mangle]
extern "C" fn meldrt_esp_uart_interrupts() -> u32 {
    with_port(|port| port.tx_done_irqs)
}

#[esp_hal::main]
fn main() -> ! {
    let peripherals = esp_hal::init(esp_hal::Config::default().with_cpu_clock(CpuClock::max()));
    let prid: u32;
    unsafe { asm!("rsr.prid {0}", out(reg) prid, options(nostack)) };
    if prid & (1 << 13) != 0 || Clocks::get().cpu_clock.to_Hz() != CPU_HZ {
        abort(20);
    }
    let uart = Uart::new(peripherals.UART0, UartConfig::default())
        .unwrap_or_else(|_| abort(21)).with_tx(peripherals.GPIO1);
    with_port(|port| {
        port.uart.insert(uart).set_interrupt_handler(uart0_tx_done);
    });
    unsafe {
        ets_printf(c"MELDRT CONFIG 1 %u %u\n".as_ptr(), CPU_HZ, TICK_HZ);
        if meldrt_esp_prepare_app() != 1 {
            abort(22);
        }
    }
    with_port(|port| {
        if port.spawn(idle, core::ptr::null_mut(), Priority::IDLE, 1024).is_none() {
            abort(23);
        }
        port.started = true;
        port.next_tick = timer::get_cycle_count().wrapping_add(TICK_CYCLES);
        timer::set_ccompare0(port.next_tick);
        unsafe { interrupt::enable_mask(TIMER0 | SOFTWARE0) };
        request_dispatch();
    });
    idle(core::ptr::null_mut());
    unreachable!()
}
