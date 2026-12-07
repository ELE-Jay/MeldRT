//! Single-core scheduling policy for the native RT-Thread scheduler.
#![no_std]
#![deny(unsafe_code)]

use core::sync::atomic::{AtomicU32, Ordering::Relaxed};

const EMPTY: u32 = 0x100;
const KEEP: u32 = 0x200;
const REQUEUE: u32 = 0x400;

struct ReadyPriorities {
    words: [AtomicU32; 8],
}

impl ReadyPriorities {
    const fn new() -> Self {
        Self { words: [const { AtomicU32::new(0) }; 8] }
    }

    fn clear_all(&self) {
        for word in &self.words {
            word.store(0, Relaxed);
        }
    }

    fn set(&self, priority: u32, present: bool) {
        if let Some(word) = self.words.get((priority / 32) as usize) {
            let bit = 1u32 << (priority % 32);
            let old = word.load(Relaxed);
            word.store(if present { old | bit } else { old & !bit }, Relaxed);
        }
    }

    fn highest(&self) -> Option<u32> {
        self.words.iter().enumerate().find_map(|(index, word)| {
            let bits = word.load(Relaxed);
            (bits != 0).then(|| index as u32 * 32 + bits.trailing_zeros())
        })
    }

    fn pick(&self, current: u32, running: bool, yielded: bool) -> u32 {
        let Some(ready) = self.highest() else { return EMPTY };
        if !running {
            return ready;
        }
        if current < ready || (current == ready && !yielded) {
            return ready | KEEP;
        }
        ready | REQUEUE
    }
}

// The original RT-Thread UP entry points mask interrupts around each update
// and selection. Relaxed atomics provide safe scalar storage in Rust.
#[allow(unsafe_code)]
mod abi {
    use super::ReadyPriorities;

    static READY: ReadyPriorities = ReadyPriorities::new();

    #[no_mangle]
    extern "C" fn rt_meldrt_sched_init() {
        READY.clear_all();
    }

    #[no_mangle]
    extern "C" fn rt_meldrt_sched_enqueue(priority: u32, yielded: u32) -> u32 {
        READY.set(priority, true);
        u32::from(yielded != 0)
    }

    #[no_mangle]
    extern "C" fn rt_meldrt_sched_clear(priority: u32) {
        READY.set(priority, false);
    }

    #[no_mangle]
    extern "C" fn rt_meldrt_sched_pick(current: u32, running: u32, yielded: u32) -> u32 {
        READY.pick(current, running != 0, yielded != 0)
    }

    #[no_mangle]
    extern "C" fn rt_meldrt_sched_remaining(remaining: u32, elapsed: u32) -> u32 {
        remaining.saturating_sub(elapsed)
    }
}

#[cfg(not(test))]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    loop {
        core::hint::spin_loop();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn priority_selection_handles_empty_buckets_and_yield() {
        let ready = ReadyPriorities::new();
        assert_eq!(ready.pick(31, true, false), EMPTY);
        for priority in [255, 32, 31] {
            ready.set(priority, true);
        }
        assert_eq!(ready.pick(31, true, false), 31 | KEEP);
        assert_eq!(ready.pick(31, true, true), 31 | REQUEUE);
        assert_eq!(ready.pick(33, true, false), 31 | REQUEUE);
        assert_eq!(ready.pick(1, false, true), 31);
        ready.set(31, false);
        assert_eq!(ready.highest(), Some(32));
        ready.set(32, false);
        assert_eq!(ready.highest(), Some(255));
        ready.set(256, true);
        assert_eq!(ready.highest(), Some(255));
        ready.clear_all();
        assert_eq!(ready.highest(), None);
    }
}
