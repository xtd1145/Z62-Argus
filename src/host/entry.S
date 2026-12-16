/* SPDX-License-Identifier: MIT */
/* Z 6II C 1.70 AUTOOP init hook at 0x1045063c (10-byte window)
 * and JPEG pre-process gate for 0x102C3D36 (14-byte window).
 */
.syntax unified
.thumb
.section .text.entry,"ax",%progbits
.global extension_init_hook
.thumb_func
extension_init_hook:
    push {r4, lr}
    ldr r0, =0xc1819b04
    ldr r1, =0x10450784
    ldr r3, =0x1035d32b
    blx r3
    bl extension_boot
    pop.w {r4, lr}
    ldr pc, =0x1045064b

.global z62_jpeg_pre_gate
.thumb_func
z62_jpeg_pre_gate:
    sub sp, #4
    push {r0-r4, r12, lr}
    movw r12, #:lower16:0xc18aedb4
    movt r12, #:upper16:0xc18aedb4
    ldr r12, [r12]
    cmp r12, #0
    beq 1f
    dmb sy
    str r12, [sp, #0x14]
    mov r0, sp
    mov r1, r4
    blx r12
1:
    pop {r0-r4, r12, lr}
    add sp, #4
    cmp r0, #0
    beq 2f
    ldr.w r0, [r4, #0x4f4]
    ldr.w r1, [r0, #0xe0]
    cmp r1, #1
    bne 3f
2:
    /* LDR pc interworks. Both original continuations are Thumb-2. */
    ldr pc, =0x102c3e09
3:
    ldr pc, =0x102c3d45
.ltorg
