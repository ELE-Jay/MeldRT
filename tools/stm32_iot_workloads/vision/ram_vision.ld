ENTRY(Reset_Handler)
MEMORY {
  CODE (rwx) : ORIGIN = 0x20000000, LENGTH = 128K
  CCM (rw) : ORIGIN = 0x10000000, LENGTH = 64K
}
_stack_top = ORIGIN(CCM) + LENGTH(CCM);
SECTIONS {
  .vectors : { KEEP(*(.vectors)) } > CODE
  .text : { *(.text*) *(.rodata*) *(.ARM.extab*) } > CODE
  .ARM.exidx : { *(.ARM.exidx*) } > CCM
  .data : { *(.data*) } > CCM
  .bss (NOLOAD) : {
    . = ALIGN(8); _bss_begin = .; *(.bss*) *(COMMON)
    . = ALIGN(8); _bss_end = .;
  } > CCM
  .request (NOLOAD) : { KEEP(*(.request)) } > CCM
  end = ALIGN(8);
  ASSERT(end + 4096 < _stack_top, "Vision data exceed the CCM stack boundary")
}
