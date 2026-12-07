ENTRY(Reset_Handler)
MEMORY {
  FLASH (rx) : ORIGIN = 0x08000000, LENGTH = 1024K
  RAM (rwx) : ORIGIN = 0x20000000, LENGTH = 128K
  CCM (rw) : ORIGIN = 0x10000000, LENGTH = 64K
}
_stack_top = ORIGIN(RAM) + LENGTH(RAM);
SECTIONS {
  .vectors : { KEEP(*(.vectors)) } > FLASH
  .text : { *(.text*) *(.rodata*) *(.ARM.extab*) } > FLASH
  .ARM.exidx : { *(.ARM.exidx*) } > FLASH
  .data : {
    . = ALIGN(4); _data_begin = .; *(.data*) . = ALIGN(4); _data_end = .;
  } > RAM AT > FLASH
  _data_load = LOADADDR(.data);
  .ramfunc : {
    . = ALIGN(4); _ramfunc_begin = .; *(.ramfunc .ramfunc.*) . = ALIGN(4); _ramfunc_end = .;
  } > RAM AT > FLASH
  _ramfunc_load = LOADADDR(.ramfunc);
  .bss (NOLOAD) : {
    . = ALIGN(8); _bss_begin = .; *(.bss*) *(COMMON)
    . = ALIGN(8); _bss_end = .;
  } > RAM
  .noinit (NOLOAD) : { KEEP(*(.noinit)) } > RAM
  end = ALIGN(8);
  .ccm_noinit (NOLOAD) : { *(.ccm_noinit .ccm_noinit.*) } > CCM
  ASSERT(end + 4096 < _stack_top, "Workload data overlap the main stack")
}
