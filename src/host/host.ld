ENTRY(extension_boot)
SECTIONS {
    . = 0x12498300;
    .extension : { *(.text .text.*) *(.rodata .rodata.*) . = ALIGN(4); }
    /DISCARD/ : { *(.ARM.exidx*) *(.ARM.extab*) *(.comment*) }
}
