ENTRY(Reset_Handler)
MEMORY {
  RAM (rwx) : ORIGIN = 0x20004000, LENGTH = 112K
  CCM (rw) : ORIGIN = 0x10000000, LENGTH = 64K
}
_stack_top = ORIGIN(RAM) + LENGTH(RAM);
SECTIONS
{
  .vectors : { KEEP(*(.vectors)) } > RAM
  .text : { *(.text*) *(.rodata*) *(.ARM.extab*) } > RAM
  .ARM.exidx : { *(.ARM.exidx*) } > RAM
  .data : { *(.data*) } > RAM
  .bss (NOLOAD) : {
    . = ALIGN(8); _bss_begin = .; *(.bss*) *(COMMON)
    . = ALIGN(8); _bss_end = .;
  } > RAM
  .request (NOLOAD) : { KEEP(*(.request)) } > RAM
  ASSERT(. < _stack_top - 4096, "SRAM image exceeds stack boundary")
  .model_workspace (NOLOAD) : { *(.model_workspace) } > CCM
}
