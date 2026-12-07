.syntax unified
.thumb
.fpu fpv4-sp-d16
.section .text.meldrt_exceptions,"ax",%progbits
.align 2

.global SVC_Handler
.type SVC_Handler,%function
.thumb_func
SVC_Handler:
    cpsid i
    tst lr, #4
    beq .Lstart
    mrs r0, psp
    mov r1, lr
    push {r2, lr}
    bl meldrt_service
    pop {r2, lr}
    cpsie i
    bx lr
.Lstart:
    bl meldrt_first_context
    // The boot thread used MSP. Discard its frames before the first PSP return.
    ldr r1, =_stack_top
    msr msp, r1
    b .Lrestore
.size SVC_Handler, .-SVC_Handler

.global PendSV_Handler
.type PendSV_Handler,%function
.thumb_func
PendSV_Handler:
    cpsid i
    mrs r0, psp
    mov r1, lr
    push {r0, lr}
    bl meldrt_stack_check
    pop {r0, lr}
    tst lr, #0x10
    it eq
    vstmdbeq r0!, {s16-s31}
    stmdb r0!, {r4-r11, lr}
    bl meldrt_switch
.Lrestore:
    ldmia r0!, {r4-r11, lr}
    tst lr, #0x10
    it eq
    vldmiaeq r0!, {s16-s31}
    msr psp, r0
    isb
    cpsie i
    bx lr
.size PendSV_Handler, .-PendSV_Handler
