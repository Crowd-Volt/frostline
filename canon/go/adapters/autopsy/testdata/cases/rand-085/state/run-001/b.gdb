darling: abort-reason kind=abort ns=23 code=0x3 flags=0x0 reason=Disconnect with invalid receive port
SIG15 t=1 sender_pid=101 sender_tid=1 sender_comm=app x target_pid=102 target_comm=app code=-2
linux-display daemon-spawn tag=app pid=102
linux-display real-child pid=100 waited=100 status=0006
darling: abort-reason kind=abort ns=21 code=0x6 flags=0x0 reason=
frostline-abort pid=104 caller=0x77a948b9
frostline-abort pid=101 caller=libsystem_kernel.dylib+0x3a224 frames=0xb76fa245
linux-display daemon-spawn tag=DisplayHost pid=106
linux-display real-child pid=106 waited=106 status=007f
SIG9 t=1 sender_pid=106 sender_tid=1 sender_comm=darlingserver x target_pid=107 target_comm=notifyd code=-2
linux-display real-child pid=103 waited=103 status=0086
linux-display real-child pid=107 waited=107 status=0100
frostline-abort pid=105 caller=libdispatch.dylib+0x31523 frames=0xa6ba8072
frostline-abort pid=102 caller=UIKitCore+0x1c39b
linux-display daemon-spawn tag=DisplayHost pid=101
