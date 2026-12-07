#![no_std]

pub mod schedule;

#[cfg(all(target_arch = "arm", target_os = "none", feature = "cortex-m4"))]
mod cortex_m4;
