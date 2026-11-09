.text
.p2align 4
.globl _cv19_tls_blob,_cv19_tls_end,_cv19_tls_back,_cv19_tls_fn
_cv19_tls_blob:
sub sp,sp,#288
stp x0,x1,[sp,#0]
stp x2,x3,[sp,#16]
stp x4,x5,[sp,#32]
stp x6,x7,[sp,#48]
stp x8,x9,[sp,#64]
stp x10,x11,[sp,#80]
stp x12,x13,[sp,#96]
stp x14,x15,[sp,#112]
stp x16,x18,[sp,#128]
str x30,[sp,#144]
mrs x9,nzcv
str x9,[sp,#152]
stp q0,q1,[sp,#160]
stp q2,q3,[sp,#192]
stp q4,q5,[sp,#224]
stp q6,q7,[sp,#256]
mov x0,x16
ldr x16,_cv19_tls_fn
blr x16
mov x17,x0
ldp q0,q1,[sp,#160]
ldp q2,q3,[sp,#192]
ldp q4,q5,[sp,#224]
ldp q6,q7,[sp,#256]
ldr x9,[sp,#152]
msr nzcv,x9
ldp x0,x1,[sp,#0]
ldp x2,x3,[sp,#16]
ldp x4,x5,[sp,#32]
ldp x6,x7,[sp,#48]
ldp x8,x9,[sp,#64]
ldp x10,x11,[sp,#80]
ldp x12,x13,[sp,#96]
ldp x14,x15,[sp,#112]
ldp x16,x18,[sp,#128]
ldr x30,[sp,#144]
add sp,sp,#288
_cv19_tls_back:
b _cv19_tls_back
.p2align 3
_cv19_tls_fn:
.quad 0
_cv19_tls_end:
