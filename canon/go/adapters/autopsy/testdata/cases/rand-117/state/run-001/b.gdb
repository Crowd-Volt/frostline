* thread #1, tid = 0xb7442
frostline-limit-hit name=scene-layers lane=canon pid=104 proc=app value=55 limit=49 real=unbounded action= n=5 t_us=5
errno 38
frostline-limit-hit name=scene-layers lane=canon pid=104 proc=DisplayHost value=43 limit=90 real=unbounded action=hit n=8 t_us=5
SIG15 t=1 sender_pid=106 sender_tid=1 sender_comm=tccd x target_pid=107 target_comm=tccd code=128
frostline-limit-hit name=unit-memory lane=canon pid=108 proc=tccd value=46 limit=16 real=unbounded action=hit n=4 t_us=5
ENOSYSx
* thread #1, tid = 0xbe9f2, stop reason = EXC_BAD_ACCESS (code=1)
sig timeout 0x10 time
* thread #2, name = 'main', stop reason = EXC_BAD_ACCESS (code=1)
SIG9 t=1 sender_pid=104 sender_tid=1 sender_comm=tccd x target_pid=105 target_comm=darlingserver code=-2
Program received signal SIGSEGV, Segmentation fault.
darling: native-fault-frame tid=4 frame=2 fp=0x47015077 lr=0x1e015ab3
* thread #3, stop reason = EXC_BREAKPOINT
frostline-limit-hit name=unit-memory lane=canon pid=105 proc=app value=46 limit=58 real=unbounded action=high-water n=3 t_us=5
Program received signal SIGSEGV, Segmentation fault.
darling: native-fault-frame tid=8 frame=2 fp=0x6164d3ef lr=0x50c7ddf0
Program received signal SIGABRT, Aborted.
SIG15 t=1 sender_pid=105 sender_tid=1 sender_comm=lsd x target_pid=106 target_comm=DemoApp code=-2
Program received signal SIGABRT, Aborted.
darling: native-fault-frame tid=3 frame=4 fp=0x903a10c lr=0x3c34666a
frostline-limit-hit name=bogus-limit lane=canon pid=108 proc=tccd value=33 limit=74 real=unbounded action= n=7 t_us=5
SIG15 t=1 sender_pid=107 sender_tid=1 sender_comm=app x target_pid=108 target_comm=notifyd code=-2
SIG15 t=1 sender_pid=104 sender_tid=1 sender_comm=lsd x target_pid=105 target_comm=DemoApp code=128
errno 38
* thread #1, tid = 0x1e40, stop reason = EXC_BAD_ACCESS (code=1)
SIG15 t=1 sender_pid=108 sender_tid=1 sender_comm=app x target_pid=109 target_comm=lsd code=128
Program received signal SIGABRT, Aborted.
Program received signal SIGSEGV, Segmentation fault.
Terminating app due to uncaught exception 'NSInvalidArgumentException', reason: 'x'
frostline-limit-hit name=scene-layers lane=canon pid=102 proc=darlingserver value=31 limit=91 real=unbounded action=hit n=2 t_us=5
Function not implemented here
frostline-limit-hit name=scene-layers lane=canon pid=109 proc=DemoApp value=34 limit=98 real=unbounded action=high-water n=4 t_us=5
xENOSYS
#3  0x760fa12f in raise () from /lib/-
* thread #3, name = 'main', stop reason = EXC_BREAKPOINT
frostline-limit-hit name=bogus-limit lane=canon pid=101 proc=darlingserver value=39 limit=93 real=unbounded action= n=4 t_us=5
darling: native-fault-frame tid=4 frame=3 fp=0x7d1e3f04 lr=0xfa2b4c52
* thread #1
Program received signal SIGABRT, Aborted.
* thread #2
errno 38
Program received signal SIGSEGV, Segmentation fault.
* thread #2, name = 'main', stop reason = signal SIGABRT
darling: native-fault-frame tid=1 frame=0 fp=0xc173be3d lr=0x77eabfa8
frostline-limit-hit name=unit-pids lane=canon pid=107 proc=notifyd value=43 limit=35 real=unbounded action=high-water n=8 t_us=5
Function not implemented here
Program received signal SIGABRT, Aborted.
SIG6 t=1 sender_pid=104 sender_tid=1 sender_comm=DisplayHost x target_pid=105 target_comm=lsd code=-2
SIG6 t=1 sender_pid=105 sender_tid=1 sender_comm=notifyd x target_pid=106 target_comm=lsd code=-2
SIG15 t=1 sender_pid=109 sender_tid=1 sender_comm=lsd x target_pid=110 target_comm=app code=0
* thread #2
darling: native-fault-frame tid=4 frame=1 fp=0x22412a4a lr=0xa330739
* thread #1, tid = 0x8d59d, stop reason = EXC_BAD_ACCESS (code=1)
frostline-limit-hit name=bogus-limit lane=canon pid=102 proc=DemoApp value=45 limit=60 real=unbounded action=high-water n=7 t_us=5
