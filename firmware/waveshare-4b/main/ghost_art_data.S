/* Ghost's pictures, straight into flash. LVGL wants them word aligned. */
    .section .rodata.ghost_art, "a"
    .global ghost_art
    .balign 16
ghost_art:
    .incbin "ghost_art.bin"
    .balign 4
    .section .note.GNU-stack, "", %progbits
