.text
.p2align 2
.globl _call_cpu_with_live_x1
_call_cpu_with_live_x1:
    // x0 is the API output. x1 is an unrelated valid live pointer, as an ordinary
    // caller may leave it. The one-argument pthread API must not write through x1.
    b _pthread_cpu_number_np
