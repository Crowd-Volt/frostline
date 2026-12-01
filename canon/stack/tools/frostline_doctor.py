#!/usr/bin/env python3
"""frostline-doctor: one compatibility report per Frostline app run.

Reads the artifacts a run already left behind (app stderr/stdout, daemon stderr, the
monitor timeline, driver logs, samplers, signal traces, thread dumps, /proc maps
snapshots) and ranks what is missing or broken in Frostline's emulation, and where.

  frostline-doctor RUN_DIR [RUN_DIR ...] [-o OUT] [--extra PATH ...]
  frostline-doctor live-spec            # the `frostline up --doctor` probe plan (JSON)
  frostline-doctor --list-parsers

Python 3 stdlib only. Read-only on its inputs: it writes only OUT/doctor.json and
OUT/doctor.md (OUT defaults to ./doctor-out/<run>). Every parser is isolated: an unknown
or malformed file is recorded under `parser_notes`, never fatal. Prints one JSON summary
object on stdout (the `frostline` CLI convention) and exits 0, 1 (error) or 2 (usage).

Plugging into `frostline` (stack/tools/frostline.py):
    spec = importlib.util.spec_from_file_location('fl_doctor', '/usr/local/bin/frostline-doctor')
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    rc = mod.main(['RUN_DIR', '-o', 'RUN_DIR/doctor'])      # or mod.analyze(paths) -> dict
"""
import argparse, bisect, collections, datetime, glob, gzip, hashlib, io, json, math, os, re, shutil
import subprocess, sys, time

import frostline_markers as MK   # log prefixes the kit's shipped extensions name as the app's own

VERSION = '1.1.2'

# ---------------------------------------------------------------------------------------------
# Static tables
# ---------------------------------------------------------------------------------------------
# Generated from the canon Darling tree (xnu bsd/kern/syscalls.master, osfmk/kern/syscall_sw.c,
# libsystem_kernel emulation bsd_syscall_table.c) on the main lab, 2026-11-05.

_BSD_SYSCALLS = """
1:exit 2:fork 3:read 4:write 5:open 6:sys_close 7:wait4 9:link 10:unlink 12:chdir 13:fchdir 14:mknod 15:chmod 16:chown
18:getfsstat 20:getpid 23:setuid 24:getuid 25:geteuid 26:ptrace 27:recvmsg 28:sendmsg 29:recvfrom 30:accept
31:getpeername 32:getsockname 33:access 34:chflags 35:fchflags 36:sync 37:kill 39:getppid 41:sys_dup 42:pipe
43:getegid 46:sigaction 47:getgid 48:sigprocmask 49:getlogin 50:setlogin 51:acct 52:sigpending 53:sigaltstack 54:ioctl
55:reboot 56:revoke 57:symlink 58:readlink 59:execve 60:umask 61:chroot 65:msync 66:vfork 73:munmap 74:mprotect
75:madvise 78:mincore 79:getgroups 80:setgroups 81:getpgrp 82:setpgid 83:setitimer 85:swapon 86:getitimer
89:sys_getdtablesize 90:sys_dup2 92:sys_fcntl 93:select 95:fsync 96:setpriority 97:socket 98:connect 100:getpriority
104:bind 105:setsockopt 106:listen 111:sigsuspend 116:gettimeofday 117:getrusage 118:getsockopt 120:readv 121:writev
122:settimeofday 123:fchown 124:fchmod 126:setreuid 127:setregid 128:rename 131:sys_flock 132:mkfifo 133:sendto
134:shutdown 135:socketpair 136:mkdir 137:rmdir 138:utimes 139:futimes 140:adjtime 142:gethostuuid 147:setsid
151:getpgid 152:setprivexec 153:pread 154:pwrite 155:nfssvc 157:statfs 158:fstatfs 159:unmount 161:getfh 165:quotactl
167:mount 169:csops 170:csops_audittoken 173:waitid 177:kdebug_typefilter 178:kdebug_trace_string 179:kdebug_trace64
180:kdebug_trace 181:setgid 182:setegid 183:seteuid 184:sigreturn 186:thread_selfcounts 187:fdatasync 188:stat
189:sys_fstat 190:lstat 191:pathconf 192:sys_fpathconf 194:getrlimit 195:setrlimit 196:getdirentries 197:mmap
199:lseek 200:truncate 201:ftruncate 202:sysctl 203:mlock 204:munlock 205:undelete 216:open_dprotected_np
217:fsgetpath_ext 220:getattrlist 221:setattrlist 222:getdirentriesattr 223:exchangedata 225:searchfs 226:delete
227:copyfile 228:fgetattrlist 229:fsetattrlist 230:poll 234:getxattr 235:fgetxattr 236:setxattr 237:fsetxattr
238:removexattr 239:fremovexattr 240:listxattr 241:flistxattr 242:fsctl 243:initgroups 244:posix_spawn 245:ffsctl
247:nfsclnt 248:fhopen 250:minherit 251:semsys 252:msgsys 253:shmsys 254:semctl 255:semget 256:semop 258:msgctl
259:msgget 260:msgsnd 261:msgrcv 262:shmat 263:shmctl 264:shmdt 265:shmget 266:shm_open 267:shm_unlink 268:sem_open
269:sem_close 270:sem_unlink 271:sem_wait 272:sem_trywait 273:sem_post 274:sys_sysctlbyname 277:open_extended
278:umask_extended 279:stat_extended 280:lstat_extended 281:sys_fstat_extended 282:chmod_extended 283:fchmod_extended
284:access_extended 285:settid 286:gettid 287:setsgroups 288:getsgroups 289:setwgroups 290:getwgroups
291:mkfifo_extended 292:mkdir_extended 293:identitysvc 294:shared_region_check_np 296:vm_pressure_monitor
297:psynch_rw_longrdlock 298:psynch_rw_yieldwrlock 299:psynch_rw_downgrade 300:psynch_rw_upgrade 301:psynch_mutexwait
302:psynch_mutexdrop 303:psynch_cvbroad 304:psynch_cvsignal 305:psynch_cvwait 306:psynch_rw_rdlock
307:psynch_rw_wrlock 308:psynch_rw_unlock 309:psynch_rw_unlock2 310:getsid 311:settid_with_pid 312:psynch_cvclrprepost
313:aio_fsync 314:aio_return 315:aio_suspend 316:aio_cancel 317:aio_error 318:aio_read 319:aio_write 320:lio_listio
322:iopolicysys 323:process_policy 324:mlockall 325:munlockall 327:issetugid 328:__pthread_kill 329:__pthread_sigmask
330:__sigwait 331:__disable_threadsignal 332:__pthread_markcancel 333:__pthread_canceled 334:__semwait_signal
336:proc_info 337:sendfile 338:stat64 339:sys_fstat64 340:lstat64 341:stat64_extended 342:lstat64_extended
343:sys_fstat64_extended 344:getdirentries64 345:statfs64 346:fstatfs64 347:getfsstat64 348:__pthread_chdir
349:__pthread_fchdir 350:audit 351:auditon 353:getauid 354:setauid 357:getaudit_addr 358:setaudit_addr 359:auditctl
360:bsdthread_create 361:bsdthread_terminate 362:kqueue 363:kevent 364:lchown 366:bsdthread_register 367:workq_open
368:workq_kernreturn 369:kevent64 370:__old_semwait_signal 371:__old_semwait_signal_nocancel 372:thread_selfid
373:ledger 374:kevent_qos 375:kevent_id 380:__mac_execve 381:__mac_syscall 382:__mac_get_file 383:__mac_set_file
384:__mac_get_link 385:__mac_set_link 386:__mac_get_proc 387:__mac_set_proc 388:__mac_get_fd 389:__mac_set_fd
390:__mac_get_pid 394:pselect 395:pselect_nocancel 396:read_nocancel 397:write_nocancel 398:open_nocancel
399:sys_close_nocancel 400:wait4_nocancel 401:recvmsg_nocancel 402:sendmsg_nocancel 403:recvfrom_nocancel
404:accept_nocancel 405:msync_nocancel 406:sys_fcntl_nocancel 407:select_nocancel 408:fsync_nocancel
409:connect_nocancel 410:sigsuspend_nocancel 411:readv_nocancel 412:writev_nocancel 413:sendto_nocancel
414:pread_nocancel 415:pwrite_nocancel 416:waitid_nocancel 417:poll_nocancel 418:msgsnd_nocancel 419:msgrcv_nocancel
420:sem_wait_nocancel 421:aio_suspend_nocancel 422:__sigwait_nocancel 423:__semwait_signal_nocancel 424:__mac_mount
425:__mac_get_mount 426:__mac_getfsstat 427:fsgetpath 428:audit_session_self 429:audit_session_join
430:sys_fileport_makeport 431:sys_fileport_makefd 432:audit_session_port 433:pid_suspend 434:pid_resume
435:pid_hibernate 436:pid_shutdown_sockets 438:shared_region_map_and_slide_np 439:kas_info 440:memorystatus_control
441:guarded_open_np 442:guarded_close_np 443:guarded_kqueue_np 444:change_fdguard_np 445:usrctl
446:proc_rlimit_control 447:connectx 448:disconnectx 449:peeloff 450:socket_delegate 451:telemetry
452:proc_uuid_policy 453:memorystatus_get_level 454:system_override 455:vfs_purge 456:sfi_ctl 457:sfi_pidctl
458:coalition 459:coalition_info 460:necp_match_policy 461:getattrlistbulk 462:clonefileat 463:openat
464:openat_nocancel 465:renameat 466:faccessat 467:fchmodat 468:fchownat 469:fstatat 470:fstatat64 471:linkat
472:unlinkat 473:readlinkat 474:symlinkat 475:mkdirat 476:getattrlistat 477:proc_trace_log 478:bsdthread_ctl
479:openbyid_np 480:recvmsg_x 481:sendmsg_x 482:thread_selfusage 483:csrctl 484:guarded_open_dprotected_np
485:guarded_write_np 486:guarded_pwrite_np 487:guarded_writev_np 488:renameatx_np 489:mremap_encrypted
490:netagent_trigger 491:stack_snapshot_with_config 492:microstackshot 493:grab_pgo_data 494:persona
496:mach_eventlink_signal 497:mach_eventlink_wait_until 498:mach_eventlink_signal_wait_until 499:work_interval_ctl
500:getentropy 501:necp_open 502:necp_client_action 515:ulock_wait 516:ulock_wake 517:fclonefileat 518:fs_snapshot
520:terminate_with_payload 521:abort_with_payload 522:necp_session_open 523:necp_session_action 524:setattrlistat
525:net_qos_guideline 526:fmount 527:ntp_adjtime 528:ntp_gettime 529:os_fault_with_payload 530:kqueue_workloop_ctl
531:__mach_bridge_remote_time 532:coalition_ledger 533:log_data 534:memorystatus_available_memory
536:shared_region_map_and_slide_2_np 537:pivot_root 538:task_inspect_for_pid 539:task_read_for_pid 540:sys_preadv
541:sys_pwritev 542:sys_preadv_nocancel 543:sys_pwritev_nocancel 544:ulock_wait2 545:proc_info_extended_id
"""

_MACH_TRAPS = """
10:_kernelrpc_mach_vm_allocate_trap 12:_kernelrpc_mach_vm_deallocate_trap 13:task_dyld_process_info_notify_get_trap
14:_kernelrpc_mach_vm_protect_trap 15:_kernelrpc_mach_vm_map_trap 16:_kernelrpc_mach_port_allocate_trap
18:_kernelrpc_mach_port_deallocate_trap 19:_kernelrpc_mach_port_mod_refs_trap 20:_kernelrpc_mach_port_move_member_trap
21:_kernelrpc_mach_port_insert_right_trap 22:_kernelrpc_mach_port_insert_member_trap
23:_kernelrpc_mach_port_extract_member_trap 24:_kernelrpc_mach_port_construct_trap
25:_kernelrpc_mach_port_destruct_trap 26:mach_reply_port 27:thread_self_trap 28:task_self_trap 29:host_self_trap
31:mach_msg_trap 32:mach_msg_overwrite_trap 33:semaphore_signal_trap 34:semaphore_signal_all_trap
35:semaphore_signal_thread_trap 36:semaphore_wait_trap 37:semaphore_wait_signal_trap 38:semaphore_timedwait_trap
39:semaphore_timedwait_signal_trap 41:_kernelrpc_mach_port_guard_trap 42:_kernelrpc_mach_port_unguard_trap
43:mach_generate_activity_id 44:task_name_for_pid 45:task_for_pid 46:pid_for_task 48:macx_swapon 49:macx_swapoff
50:thread_get_special_reply_port 51:macx_triggers 52:macx_backing_store_suspend 53:macx_backing_store_recovery
58:pfz_exit 59:swtch_pri 60:swtch 61:thread_switch 62:clock_sleep_trap 70:host_create_mach_voucher_trap
72:mach_voucher_extract_attr_recipe_trap 76:_kernelrpc_mach_port_type_trap
77:_kernelrpc_mach_port_request_notification_trap 89:mach_timebase_info_trap 90:mach_wait_until_trap
91:mk_timer_create_trap 92:mk_timer_destroy_trap 93:mk_timer_arm_trap 94:mk_timer_cancel_trap
96:debug_control_port_for_pid 100:iokit_user_client_trap
"""

_DARLING_BSD_IMPLEMENTED = """
0 1 2 3 4 5 6 7 9 10 12 13 14 15 16 18 20 23 24 25 26 27 28 29 30 31 32 33 34 35 36 37 39 41 42 43 46 47 48 49 50 52
53 54 55 57 58 59 60 61 65 66 73 74 75 78 79 80 81 82 83 86 89 90 92 93 95 96 97 98 100 104 105 106 111 116 117 118
120 121 123 124 128 131 132 133 134 135 136 137 138 139 142 147 151 153 154 157 158 159 169 170 173 181 182 183 184
187 188 189 190 191 192 194 195 196 197 199 200 201 202 203 204 216 217 218 219 220 221 222 223 225 226 227 228 229
230 234 235 236 237 238 239 240 241 243 244 245 254 255 256 266 267 268 269 270 271 272 273 274 282 283 285 286 294
301 302 303 304 305 306 307 308 310 312 322 327 328 329 330 331 332 333 334 336 338 339 340 341 342 343 344 345 346
347 348 349 357 358 360 361 362 363 364 366 367 368 369 372 374 375 381 394 395 396 397 398 399 400 401 402 403 404
405 406 407 408 409 410 411 412 413 414 415 417 420 422 423 427 428 429 430 431 432 441 442 443 461 462 463 464 465
466 467 468 469 470 471 472 473 474 475 476 478 483 488 489 499 500 515 516 517 520 521 524 600
"""


def _parse_table(s):
    out = {}
    for tok in s.split():
        n, _, name = tok.partition(':')
        out[int(n)] = name
    return out

BSD_SYSCALLS = _parse_table(_BSD_SYSCALLS)
MACH_TRAPS = _parse_table(_MACH_TRAPS)
DARLING_BSD_IMPLEMENTED = set(int(x) for x in _DARLING_BSD_IMPLEMENTED.split())

ERRNO = {1: 'EPERM', 2: 'ENOENT', 3: 'ESRCH', 4: 'EINTR', 5: 'EIO', 6: 'ENXIO', 7: 'E2BIG', 9: 'EBADF',
         10: 'ECHILD', 11: 'EDEADLK', 12: 'ENOMEM', 13: 'EACCES', 14: 'EFAULT', 16: 'EBUSY', 17: 'EEXIST',
         20: 'ENOTDIR', 21: 'EISDIR', 22: 'EINVAL', 23: 'ENFILE', 24: 'EMFILE', 25: 'ENOTTY', 28: 'ENOSPC',
         32: 'EPIPE', 35: 'EAGAIN', 36: 'EINPROGRESS', 38: 'ENOTSOCK', 45: 'ENOTSUP', 48: 'EADDRINUSE',
         54: 'ECONNRESET', 57: 'ENOTCONN', 60: 'ETIMEDOUT', 61: 'ECONNREFUSED', 62: 'ELOOP', 63: 'ENAMETOOLONG',
         70: 'ESTALE', 78: 'ENOSYS', 89: 'ECANCELED', 102: 'EOPNOTSUPP'}
EVFILT = {-1: 'EVFILT_READ', -2: 'EVFILT_WRITE', -3: 'EVFILT_AIO', -4: 'EVFILT_VNODE', -5: 'EVFILT_PROC',
          -6: 'EVFILT_SIGNAL', -7: 'EVFILT_TIMER', -8: 'EVFILT_MACHPORT', -9: 'EVFILT_FS', -10: 'EVFILT_USER',
          -12: 'EVFILT_VM', -13: 'EVFILT_SOCK', -14: 'EVFILT_MEMORYSTATUS', -15: 'EVFILT_EXCEPT',
          -17: 'EVFILT_WORKLOOP'}
SIGNALS = {1: 'SIGHUP', 2: 'SIGINT', 3: 'SIGQUIT', 4: 'SIGILL', 5: 'SIGTRAP', 6: 'SIGABRT', 7: 'SIGBUS',
           8: 'SIGFPE', 9: 'SIGKILL', 10: 'SIGUSR1', 11: 'SIGSEGV', 12: 'SIGUSR2', 13: 'SIGPIPE', 14: 'SIGALRM',
           15: 'SIGTERM', 17: 'SIGCHLD', 19: 'SIGSTOP'}
LINUX_SYSCALLS_ARM64 = {22: 'epoll_pwait', 63: 'read', 72: 'pselect6', 64: 'write', 73: 'ppoll', 98: 'futex', 101: 'nanosleep',
                        115: 'clock_nanosleep', 203: 'connect', 207: 'recvfrom', 211: 'sendmsg', 212: 'recvmsg',
                        260: 'wait4', 281: 'execveat'}
IORETURN = {0xe00002bc: 'kIOReturnError', 0xe00002c2: 'kIOReturnBadArgument', 0xe00002c7: 'kIOReturnUnsupported'}
OSSTATUS = {-25300: 'errSecItemNotFound', -25299: 'errSecDuplicateItem', -34018: 'errSecMissingEntitlement',
            -25291: 'errSecNotAvailable', -25308: 'errSecInteractionNotAllowed', -25293: 'errSecAuthFailed',
            -26276: 'errSecInternalComponent', -25243: 'errSecNoAccessForItem', -50: 'errSecParam',
            -128: 'errSecUserCanceled', -4: 'errSecUnimplemented', -67808: 'errSecCSReqFailed'}
NSURL_ERR = {-1001: 'timed out', -1003: 'cannot find host', -1004: 'could not connect', -1005: 'connection lost',
             -1009: 'offline', -1022: 'ATS blocked', -1200: 'TLS failed', -1202: 'untrusted certificate'}
# Darwin ioctl (group, number) -> name, for commands libsystem_kernel passes through unhandled.
IOCTLS = {('i', 17): 'SIOCGIFFLAGS', ('i', 51): 'SIOCGIFMTU', ('t', 19): 'TIOCGETA', ('t', 104): 'TIOCGWINSZ'}

# Linux errno names (ioctl-passthru ret= is the Linux return, negative errno).
LINUX_ERRNO = {1: 'EPERM', 2: 'ENOENT', 5: 'EIO', 6: 'ENXIO', 9: 'EBADF', 11: 'EAGAIN', 12: 'ENOMEM', 13: 'EACCES',
               14: 'EFAULT', 16: 'EBUSY', 17: 'EEXIST', 19: 'ENODEV', 20: 'ENOTDIR', 22: 'EINVAL', 24: 'EMFILE',
               25: 'ENOTTY', 32: 'EPIPE', 38: 'ENOSYS', 61: 'ENODATA', 71: 'EPROTO', 88: 'ENOTSOCK', 95: 'EOPNOTSUPP',
               97: 'EAFNOSUPPORT', 99: 'EADDRNOTAVAIL', 104: 'ECONNRESET', 107: 'ENOTCONN', 110: 'ETIMEDOUT',
               111: 'ECONNREFUSED', 115: 'EINPROGRESS'}
# mach_msg_return_t (xnu osfmk/mach/message.h). The MACH_MSG_{IPC,VM}_{SPACE,KERNEL} bits (0x3c00) are stripped first.
MACH_MSG_RETURN = {
    0x10000001: 'MACH_SEND_IN_PROGRESS', 0x10000002: 'MACH_SEND_INVALID_DATA', 0x10000003: 'MACH_SEND_INVALID_DEST',
    0x10000004: 'MACH_SEND_TIMED_OUT', 0x10000005: 'MACH_SEND_INVALID_VOUCHER', 0x10000007: 'MACH_SEND_INTERRUPTED',
    0x10000008: 'MACH_SEND_MSG_TOO_SMALL', 0x10000009: 'MACH_SEND_INVALID_REPLY', 0x1000000a: 'MACH_SEND_INVALID_RIGHT',
    0x1000000b: 'MACH_SEND_INVALID_NOTIFY', 0x1000000c: 'MACH_SEND_INVALID_MEMORY', 0x1000000d: 'MACH_SEND_NO_BUFFER',
    0x1000000e: 'MACH_SEND_TOO_LARGE', 0x1000000f: 'MACH_SEND_INVALID_TYPE', 0x10000010: 'MACH_SEND_INVALID_HEADER',
    0x10000011: 'MACH_SEND_INVALID_TRAILER', 0x10000012: 'MACH_SEND_INVALID_CONTEXT',
    0x10000013: 'MACH_SEND_INVALID_OPTIONS', 0x10000015: 'MACH_SEND_INVALID_RT_OOL_SIZE',
    0x10000016: 'MACH_SEND_NO_GRANT_DEST', 0x10000017: 'MACH_SEND_MSG_FILTERED',
    0x10004001: 'MACH_RCV_IN_PROGRESS', 0x10004002: 'MACH_RCV_INVALID_NAME', 0x10004003: 'MACH_RCV_TIMED_OUT',
    0x10004004: 'MACH_RCV_TOO_LARGE', 0x10004005: 'MACH_RCV_INTERRUPTED', 0x10004006: 'MACH_RCV_PORT_CHANGED',
    0x10004007: 'MACH_RCV_INVALID_NOTIFY', 0x10004008: 'MACH_RCV_INVALID_DATA', 0x10004009: 'MACH_RCV_PORT_DIED',
    0x1000400a: 'MACH_RCV_IN_SET', 0x1000400b: 'MACH_RCV_HEADER_ERROR', 0x1000400c: 'MACH_RCV_BODY_ERROR',
    0x1000400d: 'MACH_RCV_INVALID_TYPE', 0x1000400e: 'MACH_RCV_SCATTER_SMALL', 0x1000400f: 'MACH_RCV_INVALID_TRAILER',
    0x10004011: 'MACH_RCV_IN_PROGRESS_TIMED', 0x10004012: 'MACH_RCV_INVALID_REPLY',
    0x10004013: 'MACH_RCV_INVALID_ARGUMENTS',
    # kern_return_t / MIG codes that also come back from mach_msg paths
    1: 'KERN_INVALID_ADDRESS', 4: 'KERN_INVALID_ARGUMENT', 5: 'KERN_FAILURE', 14: 'KERN_ABORTED',
    15: 'KERN_INVALID_NAME', 16: 'KERN_INVALID_TASK', 17: 'KERN_INVALID_RIGHT', 18: 'KERN_INVALID_VALUE',
    -300 & 0xffffffff: 'MIG_TYPE_ERROR', -301 & 0xffffffff: 'MIG_REPLY_MISMATCH', -302 & 0xffffffff: 'MIG_REMOTE_ERROR',
    -303 & 0xffffffff: 'MIG_BAD_ID', -304 & 0xffffffff: 'MIG_BAD_ARGUMENTS', -305 & 0xffffffff: 'MIG_NO_REPLY',
    -306 & 0xffffffff: 'MIG_EXCEPTION', -307 & 0xffffffff: 'MIG_ARRAY_TOO_LARGE', -308 & 0xffffffff: 'MIG_SERVER_DIED',
}
# msgh_id: exact ids, then MIG subsystem bases (request ids base..base+99; replies are +100).
MSGH_IDS = {0x10000000: 'libxpc/dispatch message id (XPC/dispatch mach channel; not MIG)',
            65: 'MACH_NOTIFY_PORT_DELETED', 66: 'MACH_NOTIFY_SEND_POSSIBLE', 69: 'MACH_NOTIFY_PORT_DESTROYED',
            70: 'MACH_NOTIFY_NO_SENDERS', 71: 'MACH_NOTIFY_SEND_ONCE', 72: 'MACH_NOTIFY_DEAD_NAME',
            3603: 'thread_act routine 3: thread_get_state (INFERRED from thread_act.defs order)',
            2401: 'exc: exception_raise', 2405: 'mach_exc: mach_exception_raise'}
MIG_SUBSYSTEMS = [(200, 'mach_host'), (400, 'host_priv'), (600, 'host_security'), (1000, 'clock'), (1200, 'clock_priv'),
                  (2400, 'exc/mach_exc'), (2800, 'iokit'), (3000, 'processor'), (3200, 'mach_port'), (3400, 'task'),
                  (3600, 'thread_act'), (3800, 'vm_map'), (4000, 'processor_set'), (4800, 'mach_vm'),
                  (4900, 'memory_entry'), (5400, 'mach_voucher')]
# xnu sys/reason.h OS_REASON_* namespaces (abort_with_payload / terminate_with_payload ns=)
OS_REASON_NS = {0: 'INVALID', 1: 'JETSAM', 2: 'SIGNAL', 3: 'CODESIGNING', 4: 'HANGTRACER', 5: 'TEST', 6: 'DYLD',
                7: 'LIBXPC', 8: 'OBJC', 9: 'EXEC', 10: 'SPRINGBOARD', 11: 'TCC', 12: 'REPORTCRASH',
                13: 'COREANIMATION', 14: 'AGGREGATED', 15: 'RUNNINGBOARD', 16: 'SKYWALK', 17: 'SETTINGS',
                18: 'LIBSYSTEM', 19: 'FOUNDATION', 20: 'WATCHDOG', 21: 'METAL'}

# Bootstrap/XPC services the lab deliberately does not provide (expected-missing, ranked as info).
EXPECTED_MISSING_SERVICES = {'com.apple.logd', 'com.apple.diagnosticd', 'com.apple.logd.events',
                             'com.apple.analyticsd', 'com.apple.osanalytics.osanalyticshelper'}
# Service name -> the daemon that would provide it (for "likely missing daemon").
SERVICE_DAEMON = [
    ('com.apple.system.notification_center', 'notifyd'), ('com.apple.runningboard', 'runningboardd'),
    ('com.apple.IOSurface', 'IOSurface (GPU surfaces)'), ('com.apple.CARenderServer', 'CA render server'),
    ('com.apple.securityd', 'securityd'), ('com.apple.trustd', 'trustd'), ('com.apple.logd', 'logd'),
    ('com.apple.diagnosticd', 'diagnosticd'), ('com.apple.cfprefsd', 'cfprefsd'),
    ('com.apple.lsd', 'lsd (LaunchServices)'), ('com.apple.mobile.keybagd', 'keybagd'),
    ('com.apple.accountsd', 'accountsd'), ('com.apple.nsurlsessiond', 'nsurlsessiond'),
    ('com.apple.UIKit.KeyboardManagement', 'keyboard arbiter'), ('com.apple.backboard', 'backboardd'),
    ('com.apple.frontboard', 'FrontBoard services'), ('com.apple.iohideventsystem', 'IOHID event system'),
    ('com.apple.SystemConfiguration', 'configd'), ('com.apple.mDNSResponder', 'mDNSResponder'),
    ('com.apple.locationd', 'locationd'), ('com.apple.coreservices', 'coreservicesd'),
    ('com.apple.tccd', 'tccd'), ('com.apple.usernoted', 'usernoted'), ('com.apple.apsd', 'apsd'),
]

# Known native-fault / abort sites: (image basename, offset) -> (symbol, signature id). Offsets are
# image-relative (address - lowest mapping of the image), exactly what lab 3's symbolize.py prints.
KNOWN_SITES = {
    ('libxpc.dylib', 0x34f44): ('_xpc_connection_handle_disconnect_event.cold.1', 'libxpc-invalid-recv-port'),
    ('AttributeGraph', 0x2bd64): ('AG::precondition_failure (abort call return)', 'attributegraph-precondition'),
    # canon3 verdict 3.8 (main lab, MEASURED): c3-28 SIGTRAP at this site = "Invalid wlh state"
    ('libdispatch.dylib', 0x38adc): ('_dispatch_root_queue_drain_deferred_wlh.cold.1', 'libdispatch-invalid-wlh'),
    # canon4.6 c4.6-s60 (main lab, MEASURED site; cause from the canon4.7 D37 verdict): SIGSEGV in the EV_ERROR/ESTALE
    # branch reading a workloop that the emulated WQOPS_THREAD_WORKLOOP_RETURN had already let go
    ('libdispatch.dylib', 0x273e4): ('_dispatch_kevent_workloop_poke_drain+0x11c', 'libdispatch-workloop-return-uaf'),
}
SIG_BY_SYMBOL = [
    (re.compile(r'_dispatch_kevent_workloop_poke_drain'), 'libdispatch-workloop-return-uaf'),
    (re.compile(r'_xpc_connection_handle_disconnect_event|Disconnect with invalid receive port'), 'libxpc-invalid-recv-port'),
    (re.compile(r'_dispatch_root_queue_drain_deferred_wlh|Invalid wlh state'), 'libdispatch-invalid-wlh'),
    (re.compile(r'precondition_failure|AttributeGraph'), 'attributegraph-precondition'),
    (re.compile(r'__simple_abort|abort_with_payload'), 'simple-abort'),
]

OWNERS = ('darlingserver', 'libsystem_kernel', 'runtime additions', 'DisplayHost', 'FrontBoard host', 'app',
          'harness')
SEV_NAME = {5: 'fatal', 4: 'hang', 3: 'broken', 2: 'degraded', 1: 'info'}
SEV_WEIGHT = {5: 1000.0, 4: 300.0, 3: 60.0, 2: 10.0, 1: 1.0}

# Signature database: id -> title, owner, severity, known root cause, next step.
SIGNATURES = {
    'libxpc-invalid-recv-port': dict(
        title='libxpc trap: "Disconnect with invalid receive port" (_xpc_connection_handle_disconnect_event.cold.1)',
        owner='libsystem_kernel', sev=5,
        cause='A refused reply-port registration (EVFILT_MACHPORT EV_ADD|EV_DISPATCH|EV_ONESHOT|EV_VANISHED, err=EBADF) '
              'makes libdispatch deliver DISCONNECTED with the reply port as the local port; libxpc traps on it '
              '(lab 3 verdict20, INFERRED cause, MEASURED signature).',
        next='Find why the workloop shim refuses the reply-port EV_ADD (wl-native-refused filter=-8 err=9 just before '
             'the trap); log the refusing branch and the port right state at refusal.'),
    'libdispatch-invalid-wlh': dict(
        title='libdispatch trap: "Invalid wlh state" (_dispatch_root_queue_drain_deferred_wlh.cold.1)',
        owner='libsystem_kernel', sev=5,
        cause='Workloop handle state disagrees with what the kqueue/workloop emulation returned.',
        next='Capture workloop state (wl-pump-loop) at the trap; compare with kevent_id results for that wlh.'),
    'attributegraph-precondition': dict(
        title='AttributeGraph AG::precondition_failure abort (SwiftUI state graph)',
        owner='FrontBoard host', sev=5,
        cause='The app main thread aborts in AttributeGraph; seen while a navigation pop was pending (canon4.1). '
              'The precondition text goes to os_log only (INFERRED: emulation-side SwiftUI state break during a stuck pop).',
        next='Capture the AG message (os_log hook or one-process OS_ACTIVITY_MODE exception); check that the pending '
             'pop completes without a further input event.'),
    'libdispatch-workloop-return-uaf': dict(
        title='libdispatch SIGSEGV in _dispatch_kevent_workloop_poke_drain+0x11c (EV_ERROR/ESTALE branch): workloop '
              'use-after-free',
        owner='libsystem_kernel', sev=5,
        cause='The emulated WQOPS_THREAD_WORKLOOP_RETURN acknowledged the return before the returned changelist was '
              'applied, so libdispatch read the ESTALE word from a workloop that had already been freed (c4.6-s60; '
              'fixed in canon4.7 D37).',
        next='Check that the core has canon4.7 D37 (apply the returned changelist before acknowledging the workloop '
             'return). If it does, quote the wl-return-error lines (err=70 ESTALE) that came just before the fault.'),
    'lost-rpc-reply': dict(
        title='Lost RPC reply: DisplayHost threads in recvmsg on darlingserver while the server is idle',
        owner='darlingserver', sev=4,
        cause='DisplayHost waits for a darlingserver reply that never comes, and darlingserver has nothing in flight '
              '(lab 3 147/148, INFERRED: lost S2C/RPC reply or wakeup).',
        next='Match the waiting DisplayHost tids against the darlingserver snapshot (active/pending call per thread) '
             'and log the reply path for that call.'),
    'simple-abort': dict(
        title='__simple_abort / abort_with_payload in a runtime library', owner='libsystem_kernel', sev=5,
        cause='A Darwin library hit an internal consistency check.', next='Symbolize the aborting stack.'),
    'render-watchdog': dict(
        title='DisplayHost render watchdog SIGKILL (first-frame/render timer: 25 s on a calm host, longer under host '
              'pressure; SI_TIMER)',
        owner='darlingserver', sev=5,
        cause='No frame finished within the watchdog budget. Two known causes: the host was starved (dj-field B14, DJ '
              'pass 11-23: the app sat in disk wait, state D, for 37 s while two 30 fps takes and four Metros ran; '
              'MEASURED), or DisplayHost\'s render waited on a CA request that never got a reply (lab 2 g89: a '
              'darlingserver mach_msg receive stranded after an S2C round trip, fixed by its patch 0012).',
        next='Look for app/DisplayHost threads in state D or a `render-watchdog budget=` line (host pressure) first: '
             'run fewer devices, takes or builds at once. If the host was calm, snapshot DisplayHost threads + '
             'darlingserver microthreads at the first plan timeout to find the stranded receive.'),
    'startup-stall': dict(
        title='Startup stall: no first UI before the run bound', owner='darlingserver', sev=5,
        cause='Every process idles while the app never reaches JS evaluation/first frame (lab 3 147/148: DisplayHost '
              'threads blocked in recvmsg on darlingserver while the server idled; INFERRED lost RPC reply).',
        next='At +90 s without FIRST_UI, dump /proc/<pid>/task/*/{wchan,syscall} for app, DisplayHost and darlingserver, '
             'and darlingserver microthread states.'),
    'input-stall': dict(
        title='Input stall: injected gestures not acknowledged (plan sent, no plan done)', owner='FrontBoard host',
        sev=4, cause='The HID injector published touches the app never consumed; same class as the render-watchdog '
                     'hang when it persists (lab 3 verdict21, INFERRED).',
        next='At the first plan timeout capture DisplayHost and app thread states (wchan/syscall) before the watchdog.'),
    'frame-freeze': dict(
        title='Frame freeze: the framebuffer stopped changing while the app was alive', owner='DisplayHost', sev=4,
        cause='Render path blocked (see render watchdog / input stall).', next='Same as render watchdog.'),
    'app-killed': dict(title='App process killed', owner='harness', sev=5, cause='', next='See the signal sender.'),
}


# ---------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------
def open_text(path):
    if path.endswith('.gz'):
        return gzip.open(path, 'rt', errors='replace')
    return open(path, 'r', errors='replace')


def iter_lines(path):
    with open_text(path) as f:
        for line in f:
            yield line


def file_head(path, n=4096):
    try:
        if path.endswith('.gz'):
            with gzip.open(path, 'rb') as f:
                return f.read(n)
        with open(path, 'rb') as f:
            return f.read(n)
    except OSError:
        return b''


def norm_msg(s, n=140):
    s = re.sub(r'0x[0-9a-fA-F]+', '0x_', s)
    s = re.sub(r'\b[0-9A-Fa-f]{8,}\b', '_', s)
    s = re.sub(r'\d+', 'N', s)
    s = re.sub(r'(/[\w.\-@+]+){2,}/([\w.\-@+]+)', r'…/\2', s)
    return s.strip()[:n]


def wait_status(hexstr):
    """linux-display prints wait(2) statuses with %x."""
    try:
        st = int(hexstr, 16)
    except ValueError:
        return {'raw': hexstr}
    if st & 0x7f == 0:
        return {'raw': hexstr, 'exit': (st >> 8) & 0xff}
    if st & 0xff == 0x7f:
        return {'raw': hexstr, 'stopped': (st >> 8) & 0xff}
    sig = st & 0x7f
    return {'raw': hexstr, 'signal': sig, 'signame': SIGNALS.get(sig, 'SIG%d' % sig), 'core': bool(st & 0x80)}


def exit_status_dec(n):
    """darling: exit-trace status is decimal 128+signal or an exit code."""
    n = int(n)
    if n > 128:
        return {'raw': n, 'signal': n - 128, 'signame': SIGNALS.get(n - 128, 'SIG%d' % (n - 128))}
    return {'raw': n, 'exit': n}


def errname(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return str(n)
    return '%s(%d)' % (ERRNO.get(n, 'errno'), n)


def ioctl_name(cmd):
    grp, num, size = chr((cmd >> 8) & 0xff), cmd & 0xff, (cmd >> 16) & 0x1fff
    d = {0x20000000: '_IO', 0x40000000: '_IOR', 0x80000000: '_IOW', 0xc0000000: '_IOWR'}.get(cmd & 0xe0000000, '_IOC')
    name = IOCTLS.get((grp, num))
    return "%s%s('%s', %d, %d)" % (name + ' = ' if name else '', d, grp, num, size)


def linux_errname(ret):
    """ioctl-passthru ret=: the Linux return (0 or a negative errno)."""
    try:
        r = int(ret)
    except (TypeError, ValueError):
        return str(ret)
    if r >= 0:
        return 'ok(%d)' % r
    return '%s(%d)' % (LINUX_ERRNO.get(-r, 'errno'), -r)


def mach_msg_name(mr):
    try:
        v = int(mr, 16) if isinstance(mr, str) else int(mr)
    except ValueError:
        return str(mr)
    base = v & ~0x3c00 & 0xffffffff
    name = MACH_MSG_RETURN.get(base, 'mach_msg_return 0x%x' % base)
    bits = [b for m, b in ((0x2000, 'IPC_SPACE'), (0x1000, 'VM_SPACE'), (0x800, 'IPC_KERNEL'), (0x400, 'VM_KERNEL'))
            if v & m and base != v]
    return name + ('|' + '|'.join(bits) if bits else '')


def msgh_id_name(i):
    if i in MSGH_IDS:
        return MSGH_IDS[i]
    bases = {b for b, _ in MIG_SUBSYSTEMS}
    for b, name in MIG_SUBSYSTEMS:
        if b <= i < b + 100:
            return '%s routine %d (MIG subsystem %d, INFERRED)' % (name, i - b, b)
        if b + 100 <= i < b + 200 and (b + 100) not in bases:
            return '%s reply to routine %d (MIG subsystem %d, INFERRED)' % (name, i - b - 100, b)
    return None


SITE_RX = re.compile(r'^(\S+?)\+0x([0-9A-Fa-f]+)$')


def split_site(s):
    """'libdispatch.dylib+0x273E4' -> ('libdispatch.dylib', 0x273e4); raw '0xADDR' or '?' -> None."""
    m = SITE_RX.match(s or '')
    if not m:
        return None
    return m.group(1), int(m.group(2), 16)


def site_str(s, run=None):
    """Normalize IMG+0xOFF to lower-case hex and add the known-site symbol (or the --symbolizer name when the image
    path can be found in the run's maps snapshots; hook image names are truncated, e.g. CoreFoundation.fram)."""
    sp = split_site(s)
    if not sp:
        return s
    sym = KNOWN_SITES.get(sp, (None, None))[0]
    if sym is None and run is not None and run.symbolizer:
        path = resolve_image_path(run, sp[0])
        if path:
            sym = run.symbolizer(path, sp[1])
    return '%s+0x%x%s' % (sp[0], sp[1], ' (%s)' % sym if sym else '')


def resolve_image_path(run, name):
    cache = run.__dict__.setdefault('_img_paths', {})
    if name in cache:
        return cache[name]
    path = None
    for lo, hi, p, base, srcf in build_maps_index(run, 'app'):
        b = os.path.basename(p)
        if b == name or (len(name) >= 12 and b.startswith(name.split('.fram')[0]) and
                         (b + '.framework').startswith(name)):
            path = p
            break
    cache[name] = path
    return path


def known_sid(frames):
    """First signature named by a frame list (IMG+0xOFF strings): known sites, then symbol regexes."""
    for fr in frames:
        sp = split_site(fr.split(' ')[0])
        if sp and sp in KNOWN_SITES:
            return KNOWN_SITES[sp][1]
    joined = ' '.join(frames)
    return next((sid for rx, sid in SIG_BY_SYMBOL if rx.search(joined)), None)


def basename_image(path):
    b = os.path.basename(path.rstrip('/'))
    return b


def fmt_t(t):
    return '-' if t is None else '%.1f s' % t


# ---------------------------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------------------------
class Finding:
    __slots__ = ('key', 'cat', 'title', 'owner', 'sev', 'count', 'first_t', 't_src', 'first_src', 'examples',
                 'callers', 'details', 'next', 'evidence', 'measured')

    def __init__(self, key, cat, title, owner, sev, nxt=''):
        self.key, self.cat, self.title, self.owner, self.sev = key, cat, title, owner, sev
        self.count, self.first_t, self.t_src, self.first_src = 0, None, None, None
        self.examples, self.callers, self.details = [], collections.Counter(), {}
        self.next, self.evidence, self.measured = nxt, [], True

    def impact(self):
        return SEV_WEIGHT[self.sev] * (1.0 + math.log10(max(self.count, 1)))

    def to_json(self):
        return {'key': self.key, 'category': self.cat, 'title': self.title, 'owner': self.owner,
                'severity': SEV_NAME[self.sev], 'severity_rank': self.sev, 'count': self.count,
                'impact': round(self.impact(), 1), 'first_seen_s': None if self.first_t is None else round(self.first_t, 2),
                'first_seen_clock': self.t_src, 'first_source': self.first_src, 'examples': self.examples,
                'callers': [{'caller': c, 'count': n} for c, n in self.callers.most_common(8)],
                'details': self.details, 'next_step': self.next, 'evidence': self.evidence[:12],
                'claim': 'MEASURED' if self.measured else 'INFERRED', 'known_noise': known_noise(self)}


class Run:
    """All state for one run: files, clocks, findings, series, events."""

    def __init__(self, root, label=None):
        self.root = os.path.abspath(root)
        self.label = label or os.path.basename(self.root.rstrip('/'))
        self.files = []            # [(path, parser)]
        self.findings = {}
        self.notes = []            # parser notes: unknown formats, errors
        self.t0_wall = None        # monitor-start wall clock (t = 0 of the report)
        self.launch_wall = None    # phases launch-start
        self.end_t = None
        self.byte_clocks = {}      # role -> sorted [(bytes, t)]
        self.series = collections.defaultdict(list)   # (proc, metric) -> [(t, value)]
        self.limits = {}           # (proc, metric) -> limit
        self.perf = {}
        self.events = []           # terminal / notable events: dict(kind, t, ...)
        self.maps_files = []
        self.maps_index = None
        self.frames = []           # (t, changed:bool) from any frame sampler
        self.frame_sources = set()
        self.plans = {}            # (source, plan id) -> dict(sent, done, timeout, label)
        self.thread_dumps = []
        self.cpu = collections.defaultdict(list)    # comm -> [(t, user+sys)]
        self.timeline = {}
        self.pid_tags = {}         # pid -> tag (daemon/app/displayhost)
        self.stderr_ring = collections.deque(maxlen=60)
        self.faults = []           # native faults with frames
        self.signal_events = []
        self.summary_metrics = {}
        self.services = collections.Counter()   # bootstrap replies: (service, error) -> n
        self.seen_hashes = set()
        self.symbolizer = None
        self.mono_offset = None    # wall - CLOCK_MONOTONIC, from any sampler that logs both
        self.inputs = []           # (t, label) of injected input (driver steps / plans), run clock
        # canon4.7 hooks
        self.mono_pair = None      # (mono seconds, t) from timeline clock-pair: t = (mono_us/1e6 - mono) + t_pair
        self.time_segments = []    # (n, host_mono_ns, app_mono_ns) of a live device clock, from result.json
        self.sampled = {}          # finding key -> {sub key: [stream maxima]} for lines logged at 1,2,4.. / 1,10,100..
        self.hooks = collections.Counter()   # canon4.7 hook line families seen (for gaps / before-after)
        self.oslog = []            # frostline-oslog rows: dict(t, type, image, msg, src, cls)
        self.aborts = []           # frostline-abort rows
        self.abort_reasons = []    # darling: abort-reason rows
        self.diag_hooks = None     # frostline-diag-hooks enabled/images/slots
        self.ds_snapshots = []     # darlingserver snapshot-begin..end summaries
        self.stallsnaps = []       # RUN/stallsnap/<n>-<trigger>/summary.json
        self.gen_markers = []      # frostline-relaunch generation=N (stderr), with line numbers
        self.generations = []      # result.json launch.generations
        self.relaunch_requests = []  # frostline-relaunch-*.taken/.req names
        self.relaunch_records = {}   # generation -> relaunches.jsonl row (agent CLI)
        self.harness_stops = []    # SIGKILL/SIGTERM from the harness (frostline down / relaunch) per signal trace
        self.sigtrace_foreign = None
        self.relaunch_gens = []

    # -- findings ---------------------------------------------------------------------------
    def add(self, key, cat, title, owner, sev, t=None, t_src=None, src=None, example=None, caller=None, nxt='',
            details=None, inc=1, measured=True):
        f = self.findings.get(key)
        if f is None:
            f = self.findings[key] = Finding(key, cat, title, owner, sev, nxt)
            f.measured = measured
        f.count += inc
        if t is not None and (f.first_t is None or t < f.first_t):
            f.first_t, f.t_src = t, t_src
            f.first_src = src
        elif f.first_src is None:
            f.first_src = src
        if example and len(f.examples) < 3 and example not in f.examples:
            f.examples.append(example[:300])
        if caller:
            f.callers[caller] += 1
        if details:
            for k, v in details.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool) and k.endswith(('_sum', '_total')):
                    f.details[k] = f.details.get(k, 0) + v
                elif isinstance(v, (set, list)):
                    cur = f.details.setdefault(k, [])
                    for x in v:
                        if x not in cur and len(cur) < 20:
                            cur.append(x)
                else:
                    f.details.setdefault(k, v)
        return f

    def t_of_wall(self, wall):
        if wall is None or self.t0_wall is None:
            return None
        return wall - self.t0_wall

    def host_mono_us(self, us: int) -> int:
        """a DEVICE CLOCK_MONOTONIC stamp (DisplayHost's) on the host's clock, through the launch record's live segments
        (device time = a + (host - h) / n): after a freeze the device runs behind the host by the time it was held. The
        darling: and darlingserver: stamps are host time already (raw Linux clock_gettime, and a host process)."""
        found = None
        for seg in self.time_segments:
            if seg[2] <= us * 1000:
                found = seg
        if found is None:
            return us
        n, h, a = found
        return (h + (us * 1000 - a) * n) // 1000

    def t_of_mono_us(self, us):
        if us is None:
            return None, None
        if self.mono_pair:
            return (us / 1e6 - self.mono_pair[0]) + self.mono_pair[1], 'mono_us+clock-pair'
        if self.mono_offset is not None and self.t0_wall is not None:
            return self.t_of_wall(us / 1e6 + self.mono_offset), 'mono_us+sampler-pair'
        return None, None

    def add_sampled(self, key, sub, n, factor, *args, **kw):
        """A finding whose lines are printed only at n = 1, f, f^2, ... per `sub` (and the line carries n). Each n=1 (or
        an n not above any open stream) starts a new stream (another process logging the same counter); the count is
        the sum of the stream maxima, and the true count is in [count, factor * count)."""
        kw['inc'] = 0
        caller = kw.pop('caller', None)
        f = self.add(key, *args, **kw)
        if caller:
            f.callers[caller] = max(f.callers.get(caller, 0), n)
        streams = self.sampled.setdefault(key, {}).setdefault(sub, [])
        below = [i for i, x in enumerate(streams) if x < n]
        if n <= 1 or not below:
            streams.append(n)
        else:
            i = max(below, key=lambda j: streams[j])
            streams[i] = n
        lo = sum(sum(v) for v in self.sampled[key].values())
        f.count = lo
        f.details['count_range'] = [lo, factor * lo]
        f.details['count_basis'] = ('max n= per counter (lines are printed at n=1,%s; the true count is in [n, %dn)); '
                                    '%d counter stream(s)' % ('2,4,8..' if factor == 2 else '10,100..', factor,
                                                              sum(len(v) for v in self.sampled[key].values())))
        return f

    def t_of_bytes(self, role, offset):
        clk = self.byte_clocks.get(role)
        if not clk:
            return None, None
        i = bisect.bisect_left(clk, (offset, -1e18))
        if i >= len(clk):
            return None, None
        return clk[i][1], role + '-size-sampler'


# ---------------------------------------------------------------------------------------------
# Line classifier for Darwin-side text logs (app stderr/stdout, daemon stderr)
# ---------------------------------------------------------------------------------------------
APP_LOG_PREFIXES = MK.load()['app_log_prefixes']
APP_LOG_RX = re.compile(r'\[?(' + '|'.join(re.escape(p) for p in APP_LOG_PREFIXES) + ')') if APP_LOG_PREFIXES else None
RX = {
    'bs_reply': re.compile(r'bootstrap-reply routine=(\d+) service=(\S+) decoded=(\d+) error=(-?\d+) provided=(\d+)'
                           r'(?: port=\S+)?(?: rc=(-?\d+))?(?: n=(\d+))?(?: sender=(\d+))?'),
    # canon4.7 hooks (all lines may end with ` mono_us=U`, stripped before matching)
    'mono_us': re.compile(r'\s+mono_us=(\d+)\s*$'),
    'unk_sys': re.compile(r'^darling: unknown-(syscall|machdep-trap) nr=(-?\d+) n=(\d+) caller=(\S+)(?: frames=(\S+))?'),
    'ioctl_pt': re.compile(r'^darling: ioctl-passthru cmd=0x([0-9a-fA-F]+) n=(\d+) fd=(-?\d+) ret=(-?\d+) target=(.*?) '
                           r'caller=(\S+)(?: frames=(\S+))?'),
    'abort_reason': re.compile(r'^darling: abort-reason kind=(\S+)(?: pid=(\d+))? ns=(\d+) code=(\S+) flags=(\S+) '
                               r'reason=(.*)$'),
    'nf_addr': re.compile(r'^darling: native-fault-addr tid=(\d+) pid=(\d+) signal=(\d+) code=(-?\d+) addr=0x([0-9A-Fa-f]+)'
                          r'(?: exe=(\S+))?'),
    'nf_symbol': re.compile(r'^darling: native-fault-symbol tid=(\d+) what=(\S+) addr=0x([0-9A-Fa-f]+) image=(\S+) '
                            r'offset=0x([0-9A-Fa-f]+)(?: path=(.*))?$'),
    'wl_return_err': re.compile(r'^darling: wl-return-error n=(\d+) id=\S+ ident=(\S+) filter=(-?\d+) fflags=\S+ '
                                r'err=(\d+)(?: word=(\S+))?(?: round=(\d+))?'),
    'wl_retired': re.compile(r'^darling: wl-native-retired n=(\d+) marks=(\d+) idle-marks=(\d+)'),
    'oslog': re.compile(r'^frostline-oslog type=(\S+) n=(\d+) image=(\S+) msg=(.*)$'),
    'fl_abort': re.compile(r'^frostline-abort pid=(\d+) caller=(\S+)(?: frames=(\S+))?'),
    'fl_dlopen': re.compile(r'^frostline-dlopen-failed n=(\d+) caller=(\S+) path=(.*?) error=(.*)$'),
    'fl_dlsym': re.compile(r'^frostline-dlsym-failed n=(\d+) caller=(\S+) symbol=(\S+) error=(.*)$'),
    'fl_diag': re.compile(r'^frostline-diag-hooks enabled=(\d) images=(\S+) slots=(\S+)'),
    'fl_relaunch': re.compile(r'^frostline-relaunch generation=(\d+) request=(\S+)(?: wall=([\d.]+))?'),
    'ds_mach_err': re.compile(r'^darlingserver: mach-msg-error stage=(\S+) mr=(\S+) msgh_id=(-?\d+) port=(\S+) pid=(\d+) '
                              r'n=(\d+)'),
    'ds_snap_begin': re.compile(r'^darlingserver: snapshot-begin n=(\d+) threads=(\d+) processes=(\d+)'),
    'ds_snap_thread': re.compile(r'^darlingserver: snapshot-thread tid=(\d+) nstid=(\d+) pid=(\d+) suspended=(\d) '
                                 r'running=(\d) dead=(\d) terminating=(\d) active=(\S+) pending=(\S+) interrupts=(\d+) '
                                 r'pending_interrupts=(\d+)(?: defer_s2c=(\d))?'),
    'ds_snap_end': re.compile(r'^darlingserver: snapshot-end n=(\d+)'),
    'bs_unknown': re.compile(r'bootstrap-unknown-routine pid=(\d+) routine=(\d+) size=(\d+) bits=(\S+) descriptors=\d+ hex=([0-9a-f]*)'),
    'bs_daemon_unsup': re.compile(r'daemon-unsupported-bootstrap pid=(\d+) routine=(\d+) size=(\d+) bits=(\S+) replied=(\d+) error=(\d+)'),
    'bs_unsup': re.compile(r'unsupported-bootstrap id=(\d+) size=(\d+)'),
    'stage_image': re.compile(r'bootstrap-stage image pid=(\d+) waited=(-?\d+) status=([0-9a-f]+) killed=(\d+)'),
    'real_child': re.compile(r'real-child pid=(\d+) waited=(-?\d+) status=([0-9a-f]+)'),
    'daemon_reaped': re.compile(r'daemon-reaped idx=(\d+) waited=(-?\d+) status=([0-9a-f]+)'),
    'daemon_spawn': re.compile(r'daemon-spawn tag=(\S+) pid=(\d+)'),
    'launched_child': re.compile(r'launched actual-child pid=(\d+)'),
    'stage_one': re.compile(r'bootstrap-stage one registry=\d+ image=\S+ host-image=\S+ child=(\d+)'),
    'ld_fatal': re.compile(r'linux-display fatal (\S+?)(?:=(-?\d+))?\s*$'),
    'ca_reply_err': re.compile(r'ca-reply error id=(\d+) reply-id=\d+ retcode=(-?\d+)'),
    'uis_refused': re.compile(r'uis-row-counted kind=(\S*refused\S*) n=\d+ (.*)'),
    'ld_refused': re.compile(r'linux-display (\S*refused\S*|\S*-fail\S*|kb-arbiter start-failed)\b(.*)'),
    'native_fault': re.compile(r'native-fault tid=(\d+) signal=(\d+) code=(-?\d+) pc=0x([0-9A-Fa-f]+) lr=0x([0-9A-Fa-f]+)'),
    'nf_frame': re.compile(r'native-fault-frame tid=(\d+) frame=(\d+) fp=0x[0-9A-Fa-f]+ lr=0x([0-9A-Fa-f]+)'),
    'exit_trace': re.compile(r'exit-trace status=(\d+) tid=(\d+) pc=0x([0-9A-Fa-f]+)'),
    'exit_frame': re.compile(r'exit-trace-frame tid=(\d+) frame=(\d+) fp=0x[0-9A-Fa-f]+ lr=0x([0-9A-Fa-f]+)'),
    'kev_out': re.compile(r'kevent-refusal-output index=\d+ ident=(\S+) filter=(-?\d+) flags=(\S+) .*? data=(\d+)'),
    'kev_api': re.compile(r'kevent-refusal api=(\w+)'),
    'wl_refused': re.compile(r'wl-native-refused n=\d+ id=\S+ ident=(\S+) filter=(-?\d+) flags=(\S+) fflags=\S+ udata=\S+ err=(\d+)'),
    'fd_vanish': re.compile(r'fd-vanish-request-accepted ident=\S+ filter=(-?\d+) (\S+)'),
    'wl_pump': re.compile(r'wl-pump reason=(\S+) .*?wait-failures=(\d+)'),
    'tpidrro_sum': re.compile(r'tpidrro-emulation summary status=(\d+) hits=(\d+) .*?threads=(\d+) .*?emulate_ticks=(\d+) cntfrq=(\d+)'),
    'vm_remap': re.compile(r'vm-remap #\d+ (\S+) .*? kr=(-?\d+)'),
    'unimpl_sys': re.compile(r'Unimplemented syscall \((-?\d+)\)'),
    'unimpl_trap': re.compile(r'Unimplemented machdep trap \((-?\d+)\)'),
    'ioctl': re.compile(r'Passing thru unhandled ioctl 0x([0-9a-fA-F]+) on fd (\d+)'),
    'nslog': re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+) ([\w.\-]+)\[(\d+):(\d+)\] (.*)'),
    'glog': re.compile(r'^([EWFI])(\d\d)(\d\d) (\d\d:\d\d:\d\d\.\d+)\s+\d+ ([\w.\-]+):(\d+)\] (.*)'),
    'objc_dup': re.compile(r'objc\[\d+\]: Class (\S+) is implemented in both (\S+) \(0x[0-9a-f]+\) and (\S+) \(0x[0-9a-f]+\)'),
    'dyld_lib': re.compile(r'Library not loaded: (\S+)'),
    'dyld_sym': re.compile(r'Symbol not found: (\S+)'),
    'dlopen': re.compile(r'dlopen\(([^,]+), \d+\): (.*)'),
    'dyld_warn': re.compile(r'^dyld(?:\[\d+\])?: (.*)'),
    'xpc_named': re.compile(r'connection to service (?:named |with pid \d+ named )?([\w.\-]+)'),
    'cocoa_xpc': re.compile(r'NSCocoaErrorDomain Code=(409\d)'),
    'checkin': re.compile(r"Unable to bootstrap_check_in\(\) to namedDelegatePort '([^']+)'"),
    'nwi': re.compile(r'nwi_state: registration failed \((\d+)\)'),
    'notif_handler': re.compile(r'Error creating notification handler for ([^:]+): (\d+)'),
    'ioreturn': re.compile(r'(\w+) failed (e00002[0-9a-f]{2})'),
    'mig': re.compile(r'\(ipc/mig\)[^\n]*|MIG_(?:BAD_ID|SERVER_DIED|TYPE_ERROR|ARRAY_TOO_LARGE|REMOTE_ERROR)'),
    'errsec': re.compile(r'\b(errSec\w+)'),
    'osstatus': re.compile(r'NSOSStatusErrorDomain Code=(-?\d+)|OSStatus (?:error )?(-?\d+)|\berror:? (-34018|-25300|-25291|-25308|-25293|-26276)\b'),
    'nsurl': re.compile(r'NSURLErrorDomain Code=(-\d+)'),
    'gpu': re.compile(r'IOSurface not available|nil Metal device|MTLCreateSystemDefaultDevice|no Metal device|CAMetalLayer|'
                      r'[Ss]hader[^\n]{0,60}(?:fail|error)|compile failed|Failed to register|Metal API Validation|'
                      r'MTLDevice|map-no-renderer|SkiaRaster|skia-raster: INSTALLED|CLOCK fallback'),
    'fault_sig': re.compile(r'__simple_abort|abort_with_payload|Assertion failed|Invalid wlh state|BUG IN CLIENT OF LIB\w+|'
                            r'BUG IN LIBXPC|Disconnect with invalid receive port|precondition_failure|EXC_BAD_ACCESS|'
                            r'EXC_BREAKPOINT|Terminating app due to uncaught exception|libc\+\+abi: terminating|'
                            r'Fatal error: |fatal error: '),
    'resource': re.compile(r'Too many open files|\bEMFILE\b|errno=24\b|pthread_create[^\n]{0,40}(?:fail|11\b)|'
                           r'Cannot allocate memory|Resource temporarily unavailable'),
    'enosys': re.compile(r'\bENOSYS\b|Function not implemented|\bENOTTY\b|Inappropriate ioctl'),
    'sandbox': re.compile(r'[Ss]andbox[^\n]{0,40}(?:deny|denied|violation)|\bdeny\(\d|[Ee]ntitlement[^\n]{0,60}(?:missing|denied|not)'),
    'font': re.compile(r'Requested font not available'),
    'sqlite': re.compile(r'failed to open (?:read )?connection to DB|Unable to determine schema version|SQL stmnt\. is nil|'
                         r'sqlite3?[^\n]{0,40}(?:error|fail)'),
    'redbox': re.compile(r'RCTRedBox|Unhandled JS Exception|\[LogBox\]|uncaught exception|Unhandled promise rejection', re.I),
    'connect_fail': re.compile(r'Could not connect to the server|Connection refused'),
}
# lab 4 L4-0189 (dogfood 4.34 #11): the app's own error lines. A blank Skia canvas logged 400+
# "[skia] ** ERROR ** Failed to create render pipeline ..." lines, and doctor's top five were bootstrap and dlopen noise.
APP_ERROR = re.compile(r'^(?:\[([\w.+-]{1,32})\] )?\*\* (?:ERROR|CRITICAL|FATAL) \*\* (.+)')
# Runtime lines every launch prints and the app runs past (MEASURED: on every alpha dogfood app, Ice Cubes and Skia canvases alike).
# They keep their severity in doctor.json, but rank below other findings of the same severity (`known_noise` in the JSON).
KNOWN_NOISE = (
    re.compile(r'^Bootstrap lookup failed: com\.apple\.(?:system\.notification_center|runningboard) '),
    re.compile(r'^dlopen failed: \S*/(?:AccessibilityBundles/[^/]+\.axbundle/|PrivateFrameworks/AccessibilityUtilities\.framework/'
               r'|AccessibilityBundles/AccessibilitySettingsLoader\.bundle/)'),
)


def known_noise(f):
    return any(rx.search(f.title) for rx in KNOWN_NOISE)


def rank_tier(f):
    """0: the app's own errors (its `** ERROR **` lines, JS exceptions and js-exception rows), 1: everything else,
    2: KNOWN_NOISE. Ranking is (-severity, tier, -impact, first seen), so a fatal runtime fault still leads."""
    if f.key.startswith('app:error:') or (f.key.startswith('app:js:') and f.sev >= 3):
        return 0
    return 2 if known_noise(f) else 1


GC_CUT = re.compile(rb'^frostline gc: (\d+) bytes of this log were removed here, the next line is at byte (\d+) \(it was (\d+) bytes\)\n', re.M)
GC_KEEP = 8 << 20   # frostline_gc.STDERR_KEEP: a log `frostline gc` cut holds at most this much before the marker and after it


def gc_cut(path: str) -> tuple[int, int] | None:
    """(line number of the marker, the byte its next line was at in the original) for the one marker `frostline gc` left in this
    stderr.log, or None. The app owns the log and can write any line, so a marker counts only when it agrees with the file: its
    byte offset, the removed count, the original size and the bytes after it must all fit what a cut of this file would have left
    (at most 8 MiB before it and after it, the file's size exactly the original less what was removed plus the marker), and no other
    marker may fit. Anything else is an ordinary line."""
    if path.endswith('.gz'):
        return None
    try:
        if os.path.getsize(path) > 2 * GC_KEEP + 4096:
            return None   # a cut file is never longer
        with open(path, 'rb') as f:
            data = f.read()
    except OSError:
        return None
    fits = []
    for m in GC_CUT.finditer(data):
        removed, at, size = (int(g) for g in m.groups())
        off, tail = m.start(), len(data) - m.end()
        gap = at - removed   # the bytes the head held
        prefix = off - gap   # 1 when a newline was added after a head that had none
        if prefix in (0, 1) and off <= GC_KEEP + 1 and tail <= GC_KEEP and at == size - tail \
                and len(data) == size - removed + (m.end() - off) + prefix:
            before = sum(1 for _ in io.TextIOWrapper(io.BytesIO(data[:off]), errors='replace'))   # lines as parse() counts them
            fits.append((before + 1, at))
    return fits[0] if len(fits) == 1 else None
PREFILTER = re.compile(
    r'\*\* (?:ERROR|CRITICAL|FATAL) \*\*|linux-display |darling: |frostline-|MEASURED cv|Unimplemented|Passing thru|objc\[|dyld|dlopen|Library not|'
    r'Symbol not|errSec|OSStatus|NSURLErrorDomain|NSCocoaErrorDomain|bootstrap_check_in|nwi_state|notification handler|'
    r'failed|Failed|error|Error|IOSurface|Metal|MTL|[Ss]hader|abort|Assertion|BUG IN|Invalid wlh|precondition|EXC_|'
    r'Terminating|terminating|Fatal|fatal|Too many|EMFILE|errno=24|pthread_create|ENOSYS|ENOTTY|Inappropriate|[Ss]andbox|'
    r'deny|ntitlement|font not|sqlite|SQL|RedBox|LogBox|JS Exception|uncaught|Unhandled|Could not connect|refused|^[EF]\d{4} ')

SPLIT_GLUE = re.compile(r'(?<=\S)(?=linux-display |darling: |frostline-[a-z\-]+[ :]|linux-ui-observer )')


class LogParser:
    """One Darwin-side text log. `role` is 'app-stderr', 'app-stdout' or a daemon tag."""

    def __init__(self, run, path, role, proc):
        self.run, self.path, self.role, self.proc = run, path, role, proc
        self.rel = os.path.relpath(path, run.root)
        self.cur_fault = None
        self.cur_exit = None
        self.last_nf_line = None
        self.year = None
        self.cur_mono = None       # mono_us of the line being parsed (canon4.7), stripped from the text
        self.pending_nf = {}       # tid -> native-fault-addr/-symbol rows seen before their native-fault line
        self.lineno = 0

    def when(self, offset, line=None):
        if self.cur_mono is not None:
            t, src = self.run.t_of_mono_us(self.cur_mono)
            if t is not None:
                return t, src
        t, src = self.run.t_of_bytes(self.role, offset)
        if t is not None:
            return t, src
        if line is not None:
            w = line_wall(line, self.run)
            if w is not None:
                return self.run.t_of_wall(w), 'line-timestamp'
        return None, None

    def parse(self):
        run = self.run
        offset = 0
        lineno = 0
        cut = gc_cut(self.path)
        with open_text(self.path) as f:
            for raw in f:
                lineno += 1
                n = len(raw)
                line = raw.rstrip('\n')
                if cut and lineno == cut[0]:   # the one honest marker: the next line was at byte N of the original
                    offset = cut[1]
                    continue
                if not PREFILTER.search(line):
                    offset += n
                    continue
                parts = SPLIT_GLUE.split(line) if ('linux-display' in line[1:] or 'darling:' in line[1:]) else [line]
                self.lineno = lineno
                for part in parts:
                    mm = RX['mono_us'].search(part) if 'mono_us=' in part else None
                    if mm:
                        self.cur_mono = int(mm.group(1))
                        if part.startswith('linux-display '):   # DisplayHost stamps on the device clock
                            self.cur_mono = run.host_mono_us(self.cur_mono)
                        part = part[:mm.start()]
                        run.hooks['mono_us'] += 1
                    else:
                        self.cur_mono = None
                    try:
                        self.line(part, offset, lineno)
                    except Exception as e:  # never let one line kill the parser
                        run.notes.append('%s:%d: %s: %s' % (self.rel, lineno, type(e).__name__, e))
                offset += n
        self.flush()

    def flush_fault_only(self):
        if self.cur_fault:
            self.run.faults.append(self.cur_fault)
            self.cur_fault = None

    def flush(self):
        if self.cur_fault:
            self.run.faults.append(self.cur_fault)
            self.cur_fault = None
        for tid, extra in self.pending_nf.items():     # addr/symbol rows whose native-fault line never came
            if extra.get('syms') or extra.get('fault_addr') is not None:
                fl = {'kind': 'native-fault', 'tid': tid, 'signal': extra.get('signal', 0), 'code': extra.get('code', 0),
                      'pc': (extra.get('syms', {}).get('pc') or {}).get('addr', 0),
                      'lr': (extra.get('syms', {}).get('lr') or {}).get('addr', 0), 'frames': [],
                      't': extra.get('t'), 't_src': extra.get('t_src'), 'src': extra.get('src'), 'line': extra.get('line', ''),
                      'proc': self.proc, 'preceded_by': []}
                fl.update(extra)
                self.run.faults.append(fl)
        self.pending_nf = {}
        if self.cur_exit:
            self.run.events.append(self.cur_exit)
            self.cur_exit = None

    def line(self, line, off, lineno):
        run, src = self.run, '%s:%d' % (self.rel, lineno)
        if '** ' in line and self.role == 'app-stderr':   # lab 4 L4-0189: the app's own error lines
            m = APP_ERROR.match(line)
            if m:
                tag, msg = m.group(1), m.group(2)
                t, ts = self.when(off, line)
                run.add('app:error:%s:%s' % (tag or '-', norm_msg(msg, 60)), 'app',
                        'App error%s: %s' % (' [%s]' % tag if tag else '', norm_msg(msg, 110)), 'app', 3, t, ts, src, line[:240],
                        nxt='The app reported this itself: start here (frostline logs --native; frostline report for a bundle)')
                return
        if line.startswith('linux-display bootstrap-reply'):
            m = RX['bs_reply'].search(line)
            if m:
                routine, svc, decoded, err, provided = m.group(1), m.group(2), m.group(3), int(m.group(4)), m.group(5)
                rc, n, sender = m.group(6), m.group(7), m.group(8)
                if n is not None:
                    # canon4.7: printed at n=1,10,100.. per (routine, service, error) and whenever rc != 0
                    run.hooks['bootstrap-reply n='] += 1
                    streams = run.sampled.setdefault('services', {}).setdefault((routine, svc, err), [])
                    if int(n) <= 1 or not streams:
                        streams.append(int(n))
                    else:
                        streams[-1] = max(streams[-1], int(n))
                    run.services[(svc, err)] = sum(sum(v) for (r_, s_, e_), v in run.sampled['services'].items()
                                                   if s_ == svc and e_ == err)
                else:
                    run.services[(svc, err)] += 1
                if n is None and err != 0:
                    # fast path for old runs (one line per reply; c4.1-4 has 727k): an existing finding only counts
                    f = run.findings.get('bootstrap:lookup:%s:%d' % (svc, err))
                    if f is not None and int(routine) in f.details.get('routines', ()) and not sender:
                        f.count += 1
                        return
                if err != 0 or (rc not in (None, '0')):
                    t, ts = self.when(off, line)
                    expected = svc in EXPECTED_MISSING_SERVICES
                    daemon = next((d for p, d in SERVICE_DAEMON if svc.startswith(p)), None)
                    meaning = {124: 'no such service (provider policy)', 45: 'ENOTSUP: unsupported routine/shape'}.get(err, errname(err))
                    if err == 0:
                        meaning = 'reply rc=%s' % rc
                    sev = 1 if expected else (3 if svc.startswith(('com.apple.IOSurface', 'com.apple.system.notification',
                                                                   'com.apple.runningboard')) else 2)
                    who = None
                    if sender:
                        who = '%s(%s)' % (run.pid_tags.get(sender, 'pid'), sender)
                    args = ('bootstrap:lookup:%s:%d' % (svc, err), 'bootstrap',
                            'Bootstrap lookup failed: %s (%s)' % (svc, meaning),
                            'runtime additions' if err == 124 else 'FrontBoard host', sev, t, ts, src, line)
                    kw = dict(nxt=('expected: the lab disables this service by design' if expected else
                                   'Provide %s or a stub endpoint, or confirm the caller tolerates its absence'
                                   % (daemon or 'the service')),
                              details={'routines': [int(routine)], 'error': err, 'error_meaning': meaning,
                                       'likely_daemon': daemon, 'expected_missing': expected,
                                       'senders': [who] if who else [], 'rc': [int(rc)] if rc not in (None, '0') else []},
                              caller=('sender ' + who) if who else None)
                    if n is not None:
                        run.add_sampled(args[0], (routine, err), int(n), 10, *args[1:], **kw)
                    else:
                        run.add(*args, **kw)
                return
        if line.startswith('linux-display '):
            return self.ld_line(line, off, src)
        if line.startswith('darling: '):
            return self.darling_line(line, off, src)
        if line.startswith('Unimplemented syscall'):
            m = RX['unimpl_sys'].search(line)
            nr = int(m.group(1))
            t, ts = self.when(off, line)
            name = BSD_SYSCALLS.get(nr, 'unknown')
            sev = 2
            key = 'syscall:bsd:%d' % nr
            # canon4.7: stdout prints only the 1st,2nd,4th.. call; the stderr unknown-syscall n= counter is the count
            sampled = key in run.sampled
            run.add(key, 'syscall', 'Unimplemented BSD syscall %d %s() -> ENOSYS' % (nr, name),
                    'libsystem_kernel', sev, t, ts, src, line, inc=0 if sampled else 1,
                    nxt='Implement %s in libsystem_kernel emulation (bsd_syscall_table.c) or return the error Darwin '
                        'returns when unsupported%s' % (name, '' if sampled else
                                                        '; add a caller backtrace to __unknown_syscall to find the user'),
                    details={'number': nr, 'name': name, 'errno': 'ENOSYS', 'process': self.proc,
                             'stdout_rate_limited': self.cur_mono is not None})
            return
        if line.startswith('Unimplemented machdep trap'):
            m = RX['unimpl_trap'].search(line)
            nr = int(m.group(1))
            t, ts = self.when(off, line)
            key = 'syscall:machdep:%d' % nr
            run.add(key, 'syscall', 'Unimplemented machdep trap %d -> ENOSYS' % nr,
                    'libsystem_kernel', 3, t, ts, src, line, details={'number': nr, 'process': self.proc},
                    inc=0 if key in run.sampled else 1, nxt='Implement the machdep trap in libsystem_kernel')
            return
        if line.startswith('Passing thru unhandled ioctl'):
            m = RX['ioctl'].search(line)
            cmd = int(m.group(1), 16)
            t, ts = self.when(off, line)
            nm = ioctl_name(cmd)
            run.add('syscall:ioctl:%08x' % cmd, 'syscall', 'Unhandled ioctl passed through to Linux: %s' % nm,
                    'libsystem_kernel', 2, t, ts, src, line, details={'cmd': '0x%08x' % cmd, 'decoded': nm,
                                                                       'process': self.proc},
                    nxt='Translate this Darwin ioctl in libsystem_kernel (helper/ioctl); passthrough relies on Linux '
                        'having the same number and struct layout')
            return
        if line.startswith('frostline-') or line.startswith('MEASURED cv'):
            return self.frostline_line(line, off, src)
        self.generic_line(line, off, src)

    # -- linux-display (FrontBoard host + DisplayHost provider) --------------------------------
    def ld_line(self, line, off, src):
        run = self.run
        m = RX['daemon_spawn'].search(line)
        if m:
            run.pid_tags[m.group(2)] = m.group(1)
            return
        m = RX['launched_child'].search(line)
        if m:
            run.pid_tags[m.group(1)] = 'app'
            return
        m = RX['stage_one'].search(line)
        if m:
            run.pid_tags[m.group(1)] = 'DisplayHost-stage'
            return
        if 'bootstrap-unknown-routine' in line:
            m = RX['bs_unknown'].search(line)
            if m:
                names = decode_xpc_names(m.group(5))
                t, ts = self.when(off, line)
                who = run.pid_tags.get(m.group(1), 'pid ' + m.group(1))
                nm = names[0] if names else '?'
                run.add('bootstrap:unknown-routine:%s:%s' % (m.group(2), nm), 'bootstrap',
                        'Bootstrap routine %s not implemented by the FrontBoard host (%s, from %s)' % (m.group(2), nm, who),
                        'FrontBoard host', 2, t, ts, src, line[:200],
                        details={'routine': int(m.group(2)), 'names': names, 'sender': who},
                        nxt='Implement launchd routine %s (805 = check-in/endpoint) in the bootstrap provider, or '
                            'reserve the name for its daemon' % m.group(2))
            return
        if 'daemon-unsupported-bootstrap' in line:
            m = RX['bs_daemon_unsup'].search(line)
            if m:
                t, ts = self.when(off, line)
                who = run.pid_tags.get(m.group(1), 'pid ' + m.group(1))
                run.add('bootstrap:daemon-unsupported:%s:%s' % (who, m.group(2)), 'bootstrap',
                        'Daemon %s used bootstrap routine %s; provider replied ENOTSUP' % (who, m.group(2)),
                        'FrontBoard host', 2, t, ts, src, line, details={'routine': int(m.group(2)), 'daemon': who},
                        nxt='Add routine %s to the daemon bootstrap path (launcher.c)' % m.group(2))
            return
        m = RX['bs_unsup'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('bootstrap:unsupported-msg:%s' % m.group(1), 'bootstrap',
                    'Unsupported bootstrap message id %s' % m.group(1), 'FrontBoard host', 2, t, ts, src, line)
            return
        for key in ('stage_image', 'real_child', 'daemon_reaped'):
            m = RX[key].search(line)
            if m:
                ws = wait_status(m.group(3))
                t, ts = self.when(off, line)
                who = {'stage_image': 'DisplayHost provider image', 'real_child': 'app',
                       'daemon_reaped': 'daemon idx ' + m.group(1)}[key]
                ev = {'kind': 'exit', 'who': who, 'pid': m.group(1), 'status': ws, 't': t, 't_src': ts, 'src': src,
                      'line': line}
                run.events.append(ev)
                if 'signal' in ws:
                    sev = 5
                    title = '%s terminated by %s%s' % (who, ws['signame'], ' (core)' if ws.get('core') else '')
                    run.add('exit:%s:%s' % (who, ws['signame']), 'fault', title,
                            'DisplayHost' if key == 'stage_image' else 'harness', sev, t, ts, src, line,
                            details={'status': ws},
                            nxt=('SIGKILL of the provider image = the render watchdog; see the signature' if
                                 key == 'stage_image' and ws.get('signal') == 9 else 'see the root-cause signature'))
                return
        m = RX['ld_fatal'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('displayhost:fatal:%s' % m.group(1), 'fault', 'DisplayHost fatal: %s' % m.group(1), 'DisplayHost',
                    5, t, ts, src, line)
            run.events.append({'kind': 'displayhost-fatal', 'what': m.group(1), 't': t, 'src': src, 'line': line})
            return
        m = RX['ca_reply_err'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('mig:ca:%s:%s' % (m.group(1), m.group(2)), 'bootstrap',
                    'CA display MIG routine %s answered with error %s' % (m.group(1), m.group(2)), 'DisplayHost', 2,
                    t, ts, src, line, details={'msgh_id': int(m.group(1)), 'retcode': int(m.group(2))})
            return
        m = RX['uis_refused'].search(line)
        if m:
            t, ts = self.when(off, line)
            kind = m.group(1)
            errm = re.search(r'"error":"([^"]{0,140})', m.group(2))
            eno = re.search(r'"errno":(\d+)', m.group(2))
            run.add('frontboard:refused:%s' % kind, 'bootstrap', 'FrontBoard host refused: %s' % kind,
                    'FrontBoard host', 1, t, ts, src, line[:240],
                    details={'errno': errname(eno.group(1)) if eno else None,
                             'reason': errm.group(1) if errm else None})
            return
        m = RX['ld_refused'].search(line)
        if m and 'iohid-evidence' not in line:
            t, ts = self.when(off, line)
            run.add('frontboard:%s' % m.group(1), 'bootstrap', 'FrontBoard host: %s' % m.group(1), 'FrontBoard host',
                    2, t, ts, src, line)
            return

    # -- darling: (libsystem_kernel / mldr / workloop shim) ------------------------------------
    def nf_target(self, tid, off, line, src):
        """The fault record a native-fault-addr/-symbol row belongs to (the open fault, or a pending one by tid)."""
        if self.cur_fault and self.cur_fault['tid'] == tid:
            return self.cur_fault
        pend = self.pending_nf.setdefault(tid, {})
        if 't' not in pend:
            pend['t'], pend['t_src'] = self.when(off, line)
            pend['src'], pend['line'] = src, line
        return pend

    def darling_line(self, line, off, src):
        run = self.run
        if line.startswith('darling: native-fault '):
            m = RX['native_fault'].search(line)
            if m:
                if line == self.last_nf_line:
                    return           # printed twice by the handler
                self.last_nf_line = line
                self.flush_fault_only()
                t, ts = self.when(off, line)
                self.cur_fault = {'kind': 'native-fault', 'tid': m.group(1), 'signal': int(m.group(2)),
                                  'code': int(m.group(3)), 'pc': int(m.group(4), 16), 'lr': int(m.group(5), 16),
                                  'frames': [], 't': t, 't_src': ts, 'src': src, 'line': line, 'proc': self.proc,
                                  'preceded_by': [x for x in self.run.stderr_ring
                                                  if x[0] in ('refusal', 'error', 'wl-return')][-6:]}
                pend = self.pending_nf.pop(m.group(1), None)
                if pend:
                    for k in ('pid', 'exe', 'fault_addr', 'syms', 'sym_order'):
                        if k in pend:
                            self.cur_fault[k] = pend[k]
            return
        if line.startswith('darling: native-fault-frame'):
            m = RX['nf_frame'].search(line)
            if m and self.cur_fault and m.group(1) == self.cur_fault['tid']:
                self.cur_fault['frames'].append(int(m.group(3), 16))
            return
        if line.startswith('darling: native-fault-addr'):
            m = RX['nf_addr'].search(line)
            if m:
                run.hooks['native-fault-addr'] += 1
                tgt = self.nf_target(m.group(1), off, line, src)
                tgt.update({'pid': m.group(2), 'fault_addr': int(m.group(5), 16), 'exe': m.group(6)})
                tgt.setdefault('signal', int(m.group(3)))
                tgt.setdefault('code', int(m.group(4)))
            return
        if line.startswith('darling: native-fault-symbol'):
            m = RX['nf_symbol'].search(line)
            if m:
                run.hooks['native-fault-symbol'] += 1
                tgt = self.nf_target(m.group(1), off, line, src)
                path = (m.group(6) or '').strip()
                tgt.setdefault('syms', {})[m.group(2)] = {
                    'addr': int(m.group(3), 16), 'image': m.group(4), 'offset': int(m.group(5), 16),
                    'path': path if path not in ('', '-') else None}
                order = tgt.setdefault('sym_order', [])
                if m.group(2) not in order:
                    order.append(m.group(2))
            return
        if line.startswith('darling: native-fault-'):
            return
        if line.startswith('darling: unknown-'):
            m = RX['unk_sys'].search(line)
            if m:
                kind, nr, n, caller, frames = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4), m.group(5)
                run.hooks['unknown-syscall'] += 1
                t, ts = self.when(off, line)
                cal = site_str(caller, run) if caller != '?' else None
                stack = [site_str(x) for x in (frames.split(',') if frames else [])]
                if kind == 'syscall':
                    name = BSD_SYSCALLS.get(nr, 'unknown')
                    key, title, sev = ('syscall:bsd:%d' % nr, 'Unimplemented BSD syscall %d %s() -> ENOSYS' % (nr, name), 2)
                    nxt = ('Implement %s in libsystem_kernel emulation (bsd_syscall_table.c) or return the error Darwin '
                           'returns when unsupported; top caller %s' % (name, cal or '?'))
                    det = {'number': nr, 'name': name, 'errno': 'ENOSYS'}
                else:
                    key, title, sev = ('syscall:machdep:%d' % nr, 'Unimplemented machdep trap %d -> ENOSYS' % nr, 3)
                    nxt = 'Implement the machdep trap in libsystem_kernel; top caller %s' % (cal or '?')
                    det = {'number': nr}
                det['caller_stacks'] = ['%s: %s' % (cal or '?', ' <- '.join(stack[:8]))] if stack else []
                det['process'] = self.proc
                run.add_sampled(key, 'all', n, 2, 'syscall', title, 'libsystem_kernel', sev, t, ts, src, line,
                                caller=cal or 'caller=? (no frame outside libsystem_kernel)', nxt=nxt, details=det)
            return
        if line.startswith('darling: ioctl-passthru'):
            m = RX['ioctl_pt'].search(line)
            if m:
                cmd, n, fd, ret, target, caller, frames = (int(m.group(1), 16), int(m.group(2)), m.group(3),
                                                           int(m.group(4)), m.group(5), m.group(6), m.group(7))
                run.hooks['ioctl-passthru'] += 1
                t, ts = self.when(off, line)
                nm = ioctl_name(cmd)
                tkind = 'socket' if target.startswith('socket:') else ('-' if target in ('-', '') else
                                                                        ('path ' + target if target.startswith('/') else target))
                res = linux_errname(ret)
                cal = site_str(caller, run) if caller != '?' else None
                stack = [site_str(x) for x in (frames.split(',') if frames else [])]
                run.add_sampled('syscall:ioctl:%08x' % cmd, 'all', n, 2, 'syscall',
                                'Unhandled ioctl passed through to Linux: %s -> %s on %s' % (nm, res, tkind.split(':')[0]),
                                'libsystem_kernel', 2 if ret < 0 else 1, t, ts, src, line, caller=cal,
                                details={'cmd': '0x%08x' % cmd, 'decoded': nm, 'process': self.proc,
                                         'linux_ret': [res], 'targets': [tkind.split(':')[0]],
                                         'caller_stacks': ['%s: %s' % (cal or '?', ' <- '.join(stack[:8]))] if stack else []},
                                nxt=('Linux rejects this Darwin ioctl (%s): translate it in libsystem_kernel (helper/ioctl) '
                                     'to the Linux request and struct layout, or return the Darwin errno' % res)
                                if ret < 0 else 'passthrough succeeds on Linux (info)')
            return
        if line.startswith('darling: abort-reason'):
            m = RX['abort_reason'].search(line)
            if m:
                run.hooks['abort-reason'] += 1
                t, ts = self.when(off, line)
                ns = int(m.group(3))
                run.abort_reasons.append({'t': t, 't_src': ts, 'src': src, 'kind': m.group(1), 'pid': m.group(2),
                                          'ns': ns, 'ns_name': 'OS_REASON_' + OS_REASON_NS.get(ns, str(ns)),
                                          'code': m.group(4), 'flags': m.group(5), 'reason': m.group(6).strip(),
                                          'line': line, 'order': (self.rel, self.lineno)})
            return
        if line.startswith('darling: wl-return-error'):
            m = RX['wl_return_err'].search(line)
            if m:
                run.hooks['wl-return-error'] += 1
                n, filt, err = int(m.group(1)), int(m.group(3)), int(m.group(4))
                t, ts = self.when(off, line)
                fname = EVFILT.get(filt, 'filter %d' % filt)
                run.add_sampled('workloop:return-error:%d:%d' % (filt, err), 'all', n, 2, 'syscall',
                                'Workloop returned-change error: %s -> %s%s' % (fname, errname(err),
                                                                               ' (normal-ish)' if err == 70 else ''),
                                'libsystem_kernel', 1 if err == 70 else 2, t, ts, src, line,
                                details={'filter': fname, 'errno': errname(err)},
                                nxt=('ESTALE on a returned workloop change is expected after the workloop was retired; '
                                     'it matters only right before a libdispatch fault' if err == 70 else
                                     'Log why the returned change failed and return what XNU returns'))
                self.run.stderr_ring.append(('wl-return', src, line[:200]))
            return
        if line.startswith('darling: wl-native-retired'):
            m = RX['wl_retired'].search(line)
            if m:
                run.hooks['wl-native-retired'] += 1
                t, ts = self.when(off, line)
                f = run.add_sampled('workloop:native-retired', 'all', int(m.group(1)), 2, 'syscall',
                                    'Native workloops retired (info)', 'libsystem_kernel', 1, t, ts, src, line)
                f.details['marks_max'] = max(f.details.get('marks_max', 0), int(m.group(2)))
                f.details['idle_marks_max'] = max(f.details.get('idle_marks_max', 0), int(m.group(3)))
            return
        if line.startswith('darling: exit-trace '):
            m = RX['exit_trace'].search(line)
            if m:
                self.flush_fault_only()
                if self.cur_exit:
                    self.run.events.append(self.cur_exit)
                    self.cur_exit = None
                t, ts = self.when(off, line)
                self.cur_exit = {'kind': 'exit-trace', 'status': exit_status_dec(m.group(1)), 'tid': m.group(2),
                                 'pc': int(m.group(3), 16), 'frames': [], 't': t, 't_src': ts, 'src': src,
                                 'line': line, 'proc': self.proc}
            return
        if line.startswith('darling: exit-trace-frame'):
            m = RX['exit_frame'].search(line)
            if m and self.cur_exit and m.group(1) == self.cur_exit['tid']:
                self.cur_exit['frames'].append(int(m.group(3), 16))
            return
        if line.startswith('darling: kevent-refusal-output'):
            m = RX['kev_out'].search(line)
            if m:
                filt, err = int(m.group(2)), int(m.group(4))
                t, ts = self.when(off, line)
                fname = EVFILT.get(filt, 'filter %d' % filt)
                sev = 1 if (filt == -4 and err == 9 and m.group(1) == 'FFFFFFFF') else 2
                run.add('kevent:refused:%d:%d' % (filt, err), 'syscall',
                        'kevent registration refused: %s -> %s' % (fname, errname(err)), 'libsystem_kernel', sev, t, ts,
                        src, line, details={'filter': fname, 'errno': errname(err), 'process': self.proc},
                        nxt=('benign: registration on fd -1 (EBADF is the Darwin answer too)' if sev == 1 else
                             'Implement %s in the kqueue emulation or match Darwin\'s errno for it' % fname))
                self.run.stderr_ring.append(('refusal', src, line[:200]))
            return
        if line.startswith('darling: kevent-refusal'):
            return               # api=/change lines restate the -output line counted above
        if line.startswith('darling: wl-native-refused'):
            m = RX['wl_refused'].search(line)
            if m:
                filt, err = int(m.group(2)), int(m.group(4))
                t, ts = self.when(off, line)
                fname = EVFILT.get(filt, 'filter %d' % filt)
                flags = int(m.group(3), 16)
                reply_port = filt == -8 and (flags & 0x100) and err == 9
                run.add('workloop:refused:%d:%d' % (filt, err), 'syscall',
                        'Workloop native registration refused: %s -> %s%s' % (
                            fname, errname(err), ' (reply-port EV_ADD; libxpc trap precursor)' if reply_port else ''),
                        'libsystem_kernel', 3 if reply_port else 2, t, ts, src, line,
                        details={'filter': fname, 'errno': errname(err), 'flags': m.group(3)},
                        nxt='Log why the shim refuses (ident state, port right) and return what XNU returns')
                self.run.stderr_ring.append(('refusal', src, line[:200]))
            return
        if line.startswith('darling: fd-vanish-request-accepted'):
            m = RX['fd_vanish'].search(line)
            t, ts = self.when(off, line)
            run.add('kevent:vanish-unsupported', 'syscall',
                    'EV_VANISHED delivery unsupported by the pinned kqueue backend (accepted, never delivered)',
                    'libsystem_kernel', 2, t, ts, src, line, details={'filters': [EVFILT.get(int(m.group(1)), m.group(1))]} if m else None,
                    nxt='Deliver EV_VANISHED on fd close for workloop registrations')
            return
        if line.startswith('darling: tpidrro-emulation summary'):
            m = RX['tpidrro_sum'].search(line)
            if m:
                secs = int(m.group(4)) / max(int(m.group(5)), 1)
                t, ts = self.when(off, line)
                run.add('perf:tpidrro-emulation', 'perf',
                        'TPIDRRO_EL0 trap emulation (dyld_sim/libdyld TLS reads trap on Linux)', 'libsystem_kernel', 2,
                        t, ts, src, line, details={'hits_total': int(m.group(2)), 'emulate_s_total': round(secs, 3)},
                        nxt='Patch the pinned sites (e.g. __tlv_get_addr) to read TPIDR_EL0, removing the trap')
            return
        if line.startswith('darling: wl-pump '):
            m = RX['wl_pump'].search(line)
            if m and int(m.group(2)) > 0:
                t, ts = self.when(off, line)
                run.add('workloop:pump-wait-failures', 'syscall', 'Workloop pump wait failures', 'libsystem_kernel', 2,
                        t, ts, src, line)
            return
        if line.startswith('darling: vm-remap'):
            m = RX['vm_remap'].search(line)
            if m and m.group(2) != '0':
                t, ts = self.when(off, line)
                run.add('vm:remap:%s' % m.group(1), 'syscall', 'vm_remap path %s returned kr=%s' % (m.group(1), m.group(2)),
                        'darlingserver', 2, t, ts, src, line)
            return
        low = line.lower()
        if any(w in low for w in ('fail', 'error', 'refus', 'unsupported', 'unimplemented', 'abort', 'panic')):
            if any(w in low for w in ('closed-with-live', 'superseded', 'record-dropped', 'enoent-delete')):
                return
            t, ts = self.when(off, line)
            tok = line.split()[1] if len(line.split()) > 1 else 'line'
            run.add('darling:%s' % tok, 'syscall', 'darling: %s' % norm_msg(line[9:], 90), 'libsystem_kernel', 2, t, ts,
                    src, line)
            self.run.stderr_ring.append(('error', src, line[:200]))

    # -- frostline-* runtime additions/observers -----------------------------------------------
    def frostline_line(self, line, off, src):
        run = self.run
        if line.startswith('frostline-oslog '):
            m = RX['oslog'].search(line)
            if m:
                typ, n, image, msg = m.group(1), int(m.group(2)), m.group(3), m.group(4).strip()
                run.hooks['oslog'] += 1
                t, ts = self.when(off, line)
                cls, cat, owner, sev, label = classify_oslog(image, msg, typ)
                run.add_sampled('oslog:%s:%s:%s' % (cls, image, oslog_key_msg(msg)), 'all', n, 2, cat,
                                'os_log %s from %s (%s): %s' % (typ, image, label, msg[:110]), owner, sev, t, ts, src,
                                line, details={'image': image, 'type': typ, 'class': cls, 'message': msg[:300]},
                                nxt=OSLOG_NEXT.get(cls, 'Read the message; it is the reason text the app/framework logged'))
                run.oslog.append({'t': t, 't_src': ts, 'src': src, 'type': typ, 'image': image, 'msg': msg, 'cls': cls,
                                  'order': (self.rel, self.lineno)})
            return
        if line.startswith('frostline-abort '):
            m = RX['fl_abort'].search(line)
            if m:
                run.hooks['abort'] += 1
                t, ts = self.when(off, line)
                run.aborts.append({'t': t, 't_src': ts, 'src': src, 'pid': m.group(1), 'caller': m.group(2),
                                   'frames': m.group(3).split(',') if m.group(3) else [], 'line': line,
                                   'order': (self.rel, self.lineno)})
            return
        if line.startswith('frostline-dlopen-failed '):
            m = RX['fl_dlopen'].search(line)
            if m:
                run.hooks['dlopen-failed'] += 1
                t, ts = self.when(off, line)
                path = m.group(3).strip()
                run.add_sampled('dyld:dlopen:%s' % image_of(path), 'all', int(m.group(1)), 2, 'dyld',
                                'dlopen failed: %s' % path, 'runtime additions', 3, t, ts, src, line,
                                caller=site_str(m.group(2), run) if m.group(2) != '?' else None,
                                details={'reason': m.group(4)[:200], 'path': path},
                                nxt='Add the library to the runtime additions / sim runtime copy, or confirm the caller '
                                    'treats it as optional')
            return
        if line.startswith('frostline-dlsym-failed '):
            m = RX['fl_dlsym'].search(line)
            if m:
                run.hooks['dlsym-failed'] += 1
                t, ts = self.when(off, line)
                run.add_sampled('dyld:dlsym:%s' % m.group(3), 'all', int(m.group(1)), 2, 'dyld',
                                'dlsym failed: %s' % m.group(3), 'runtime additions', 2, t, ts, src, line,
                                caller=site_str(m.group(2), run) if m.group(2) != '?' else None,
                                details={'reason': m.group(4)[:200], 'symbol': m.group(3)},
                                nxt='Often a probe for an optional symbol; matters if the caller has no fallback')
            return
        if line.startswith('frostline-diag-hooks '):
            m = RX['fl_diag'].search(line)
            if m:
                run.hooks['diag-hooks'] += 1
                prev = run.diag_hooks or {}
                run.diag_hooks = {'enabled': m.group(1) == '1' or prev.get('enabled', False), 'images': m.group(2),
                                  'slots': m.group(3), 'src': src}
            return
        if line.startswith('frostline-relaunch '):
            m = RX['fl_relaunch'].search(line)
            if m:
                wall = float(m.group(3)) if m.group(3) else None
                run.gen_markers.append({'generation': int(m.group(1)), 'request': m.group(2), 'wall': wall,
                                        't': run.t_of_wall(wall), 'src': src, 'rel': self.rel, 'lineno': self.lineno})
            return
        if 'map-no-renderer' in line or 'nil Metal device' in line:
            t, ts = self.when(off, line)
            run.add('gpu:nil-mtldevice:maplibre', 'gpu', 'nil MTLDevice consumer: MapLibre renderer skipped (no Metal)',
                    'DisplayHost', 3, t, ts, src, line,
                    nxt='Map tiles never render without a Metal device; a CPU/Skia map path or MTLDevice shim is needed')
            return
        if line.startswith('frostline-skia-raster: INSTALLED'):
            t, ts = self.when(off, line)
            run.add('gpu:skia-raster-fallback', 'gpu', 'Skia drawn by the CPU raster fallback (MTLCreateSystemDefaultDevice is nil)',
                    'DisplayHost', 1, t, ts, src, line, nxt='expected on the lab: no GPU')
            return
        if 'sqlite-busy-retry' in line:
            t, ts = self.when(off, line)
            run.add('security:kcsharing-sqlite-busy', 'security', 'securityd KCSharing sqlite busy (retried)',
                    'runtime additions', 1, t, ts, src, line)
            return
        if 'frostline-plan-abort' in line or ('frostline-' in line and ' fatal' in line):
            t, ts = self.when(off, line)
            run.add('frostline:%s' % line.split()[0], 'hang', norm_msg(line, 100), 'FrontBoard host', 3, t, ts, src, line)
            return

    # -- everything else: NSLog, glog, objc, dyld, XPC, security, GPU, faults ---------------------
    def generic_line(self, line, off, src):
        run = self.run
        m = RX['objc_dup'].search(line)
        if m:
            a, b = image_of(m.group(2)), image_of(m.group(3))
            run.add('dyld:objc-dup:%s|%s' % (a, b), 'dyld', 'Duplicate ObjC classes in %s and %s' % (a, b),
                    'runtime additions', 1, None, None, src, line[:200], details={'classes': [m.group(1)]},
                    nxt='Usually benign (same class in two sim frameworks); matters only if the wrong one wins')
            return
        for k, title in (('dyld_lib', 'Library not loaded'), ('dyld_sym', 'Symbol not found')):
            m = RX[k].search(line)
            if m:
                t, ts = self.when(off, line)
                run.add('dyld:%s:%s' % (k, m.group(1)), 'dyld', '%s: %s' % (title, m.group(1)), 'runtime additions', 3,
                        t, ts, src, line, nxt='Add the framework/symbol to the runtime additions or the sim runtime copy')
                return
        m = RX['dlopen'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('dyld:dlopen:%s' % image_of(m.group(1)), 'dyld', 'dlopen failed: %s' % m.group(1), 'runtime additions',
                    3, t, ts, src, line, details={'reason': m.group(2)[:200]})
            return
        m = RX['dyld_warn'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('dyld:warn:%s' % norm_msg(m.group(1), 60), 'dyld', 'dyld: %s' % norm_msg(m.group(1), 100),
                    'runtime additions', 2, t, ts, src, line)
            return
        m = RX['fault_sig'].search(line)
        if m:
            t, ts = self.when(off, line)
            sig = next((sid for rx, sid in SIG_BY_SYMBOL if rx.search(line)), None)
            run.add('fault:text:%s' % norm_msg(m.group(0), 50), 'fault', 'Fault text: %s' % norm_msg(line, 120),
                    SIGNATURES[sig]['owner'] if sig else 'libsystem_kernel', 5 if sig else 4, t, ts, src, line,
                    details={'signature': sig})
            run.events.append({'kind': 'fault-text', 'signature': sig, 't': t, 'src': src, 'line': line})
            return
        m = RX['resource'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('resource:%s' % norm_msg(m.group(0), 40), 'resource', 'Resource error: %s' % norm_msg(line, 110),
                    'darlingserver', 3, t, ts, src, line)
            return
        m = RX['checkin'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('bootstrap:checkin:%s' % m.group(1), 'bootstrap', 'bootstrap_check_in failed for %s (%s)' % (m.group(1), self.proc),
                    'FrontBoard host', 1, t, ts, src, line, nxt='Reserve %s for its daemon if the feature matters' % m.group(1))
            return
        m = RX['xpc_named'].search(line)
        if m and ('ailed' in line or 'nvalid' in line or 'nterrupted' in line or 'Code=409' in line):
            t, ts = self.when(off, line)
            svc = m.group(1)
            code = RX['cocoa_xpc'].search(line)
            run.add('xpc:%s' % svc, 'bootstrap', 'XPC connection to %s failed%s' % (svc, ' (NSCocoaErrorDomain %s)' % code.group(1) if code else ''),
                    'runtime additions', 2, t, ts, src, line[:260],
                    nxt='Provide the %s service (daemon or stub listener) if its feature matters' % svc)
            return
        m = RX['nwi'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('bootstrap:notify:nwi', 'bootstrap', 'notify registration failed for nwi_state (%s): notifyd missing' % errname(m.group(1)),
                    'runtime additions', 2, t, ts, src, line, nxt='Provide notifyd (com.apple.system.notification_center)')
            return
        m = RX['notif_handler'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('bootstrap:notify:%s' % norm_msg(m.group(1), 50), 'bootstrap',
                    'notify handler failed: %s (status %s)' % (m.group(1), m.group(2)), 'runtime additions', 2, t, ts, src, line,
                    nxt='Provide notifyd (com.apple.system.notification_center)')
            return
        m = RX['ioreturn'].search(line)
        if m:
            t, ts = self.when(off, line)
            code = int(m.group(2), 16)
            gpu = 'IOSurface' in line
            run.add('mig:ioreturn:%s:%s' % (m.group(1), m.group(2)), 'gpu' if gpu else 'bootstrap',
                    '%s failed %s (%s)' % (m.group(1), m.group(2), IORETURN.get(code, 'IOReturn')),
                    'DisplayHost' if gpu else 'runtime additions', 2, t, ts, src, line)
            return
        m = RX['mig'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('mig:%s' % norm_msg(m.group(0), 40), 'bootstrap', 'MIG error: %s' % norm_msg(line, 110),
                    'darlingserver', 3, t, ts, src, line)
            return
        m = RX['gpu'].search(line)
        if m:
            t, ts = self.when(off, line)
            what = m.group(0)
            if what == 'IOSurface not available':
                run.add('gpu:iosurface-unavailable', 'gpu', 'IOSurface not available (no IOSurface service/GPU surfaces)',
                        'DisplayHost', 2, t, ts, src, line, nxt='Callers fall back to CPU buffers; check which feature needs IOSurface')
            elif 'compile' in what or 'register' in what or 'hader' in what:
                run.add('gpu:shader-compile', 'gpu', 'Shader compile/registration failed (no Metal device)', 'DisplayHost', 3,
                        t, ts, src, line, nxt='Each MapLibre/Metal style shader fails; route to a CPU path or stub the device')
            else:
                run.add('gpu:%s' % norm_msg(what, 40), 'gpu', 'GPU/Metal: %s' % norm_msg(line, 110), 'DisplayHost', 2, t, ts,
                        src, line)
            return
        m = RX['errsec'].search(line) or RX['osstatus'].search(line)
        if m:
            t, ts = self.when(off, line)
            code = next((g for g in m.groups() if g), m.group(0))
            try:
                name = OSSTATUS.get(int(code), code)
            except ValueError:
                name = code
            run.add('security:%s' % name, 'security', 'Security/keychain error %s' % name, 'runtime additions', 2, t, ts,
                    src, line, details={'process': self.proc},
                    nxt='Check keychain-access-groups/entitlements in the app signature and securityd configuration')
            return
        m = RX['sandbox'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('security:sandbox:%s' % norm_msg(m.group(0), 40), 'security', 'Sandbox/entitlement: %s' % norm_msg(line, 110),
                    'runtime additions', 2, t, ts, src, line)
            return
        m = RX['nsurl'].search(line)
        if m:
            t, ts = self.when(off, line)
            c = int(m.group(1))
            run.add('app:nsurl:%d' % c, 'app', 'NSURLErrorDomain %d (%s)' % (c, NSURL_ERR.get(c, '?')),
                    'runtime additions' if c in (-1200, -1202) else 'app', 3 if c in (-1200, -1202) else 2, t, ts, src, line)
            return
        m = RX['font'].search(line)
        if m:
            t, ts = self.when(off, line)
            fm = re.search(r'#postscript-name=([\w\-]+)|/([\w\-]+\.tt[cf])', line)
            run.add('resource:font', 'dyld', 'Requested font not available in the runtime', 'runtime additions', 1, t, ts,
                    src, line[:220], details={'fonts': [next(g for g in fm.groups() if g)] if fm else []},
                    nxt='Add the font file to runtime-resources')
            return
        m = RX['sqlite'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('fs:sqlite:%s' % norm_msg(m.group(0), 40), 'syscall', 'SQLite open/IO failure: %s' % norm_msg(line[line.find(']') + 1:] if ']' in line else line, 100),
                    'libsystem_kernel', 2, t, ts, src, line,
                    nxt='Check the file-system emulation for the DB path (locking/fcntl/mmap); SQLITE_CANTOPEN is 14')
            return
        m = RX['enosys'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('syscall:text:%s' % norm_msg(line, 60), 'syscall', 'Syscall error text: %s' % norm_msg(line, 110),
                    'libsystem_kernel', 2, t, ts, src, line)
            return
        m = RX['glog'].match(line)
        if m and m.group(1) in 'EF':
            t, ts = self.when(off, line)
            run.add('app:native:%s:%s' % (m.group(5), norm_msg(m.group(7), 60)), 'app',
                    'app native log %s: %s:%s %s' % ('error' if m.group(1) == 'E' else 'FATAL', m.group(5), m.group(6), norm_msg(m.group(7), 90)),
                    'app', 4 if m.group(1) == 'F' else 1, t, ts, src, line)
            return
        m = RX['redbox'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('app:redbox:%s' % norm_msg(line, 60), 'app', 'JS error surface: %s' % norm_msg(line, 110), 'app', 3, t, ts,
                    src, line)
            return
        m = RX['nslog'].match(line)
        if m:
            msg = m.group(5)
            if re.search(r'[Ee]rror|[Ff]ail|[Uu]nable|[Cc]ould not|not available|invalid', msg):
                t, ts = self.when(off, line)
                app_side = bool(APP_LOG_RX and APP_LOG_RX.match(msg))
                run.add('nslog:%s:%s' % (m.group(2), norm_msg(msg, 70)), 'app' if app_side else 'bootstrap',
                        '%s: %s' % (m.group(2), norm_msg(msg, 110)), 'app' if app_side else 'runtime additions',
                        2 if not app_side else 1, t, ts, src, line)
            return
        m = RX['connect_fail'].search(line)
        if m:
            t, ts = self.when(off, line)
            run.add('app:connect-fail', 'app', 'Network connection failures (dev build backends)', 'app', 1, t, ts, src, line)


def oslog_key_msg(msg):
    """Group os_log variants: drop connection ids ([C1.2:3]), backtrace tails, CFString wrappers and task UUIDs."""
    m = re.sub(r'\[C[\d.:]+\]\s*', '', msg)
    m = re.sub(r',?\s*(backtrace limit exceeded|dumping backtrace:).*$', '', m)
    m = re.sub(r'<CFString 0x[0-9a-fA-F]+ \[0x[0-9a-fA-F]+\]>\{contents = "([^"]*)"\}', r'\1', m)
    m = re.sub(r'Task <[0-9A-Fa-f-]+>\.<\d+>', 'Task', m)
    return norm_msg(m, 60)


OSLOG_CLASSES = [
    # (class, regex on "image msg", category, owner, severity, label)
    ('attributegraph', re.compile(r'^AttributeGraph\b|AttributeGraph|AG::|precondition failure', re.I), 'fault',
     'FrontBoard host', 3, 'AttributeGraph precondition'),
    ('security', re.compile(r'\berrSec\w+|OSStatus|NSOSStatusErrorDomain|SecItem|keychain|-34018|-25300|-25291|-25308'),
     'security', 'runtime additions', 2, 'errSec/OSStatus'),
    ('sandbox', re.compile(r'[Ss]andbox|\bdeny\(|[Ee]ntitlement'), 'security', 'runtime additions', 2, 'sandbox/entitlement'),
    ('sockopt', re.compile(r'getsockopt|setsockopt|ioctl\(|\bSIOC\w+|socket\(PF_|[Gg]uard (socket )?fd|fdguard'),
     'syscall', 'libsystem_kernel', 2, 'socket option/ioctl/fd-guard failure (emulation)'),
    ('notify', re.compile(r'notify_register|notifyd|notify token|notification_center'), 'bootstrap', 'runtime additions',
     2, 'notifyd missing'),
    ('network', re.compile(r'^(libnetwork\.dylib|Network|CFNetwork|libboringssl\.dylib|libcoretls)\b|\bnw_\w+|'
                           r'NSURLErrorDomain|\btcp_|\bquic_|boringssl|\bnecp'), 'app', 'runtime additions', 2, 'networking'),
    ('xpc', re.compile(r'XPC|\bxpc_|connection to service|NSCocoaErrorDomain Code=409|bootstrap'), 'bootstrap',
     'runtime additions', 2, 'XPC/bootstrap'),
    ('dyld', re.compile(r'dlopen|dlsym|Library not loaded|Symbol not found|\bdyld'), 'dyld', 'runtime additions', 2, 'dyld'),
    ('gpu', re.compile(r'\bMetal\b|\bMTL|IOSurface|CoreAnimation|\bCA::|QuartzCore'), 'gpu', 'DisplayHost', 2,
     'GPU/CoreAnimation'),
    ('runningboard', re.compile(r'RunningBoard|\bRBS|assertion', re.I), 'bootstrap', 'runtime additions', 2,
     'RunningBoard/assertions'),
]
OSLOG_NEXT = {
    'attributegraph': 'Quote this text in the AttributeGraph verdict; it is the precondition the abort checks',
    'security': 'Check keychain-access-groups/entitlements in the app signature and securityd configuration',
    'sandbox': 'Check the sandbox/entitlement the framework expects; the lab runs without a sandbox profile',
    'network': 'Usually dev-build backends or missing network daemons; check SIOCGIF* ioctl passthrough failures too',
    'sockopt': 'Implement the socket option/ioctl in libsystem_kernel (getsockopt SO_NREAD/TCP_INFO/TCP_CONNECTION_INFO/'
               'OUT_IF, SIOCGCONNINFO, PF_SYSTEM control sockets) or return what Darwin returns; fd guards are '
               'change_fdguard_np (444)',
    'notify': 'Provide notifyd (com.apple.system.notification_center) or a stub',
    'xpc': 'Provide the service (daemon or stub listener) if its feature matters',
    'dyld': 'Add the framework/symbol to the runtime additions',
    'gpu': 'No Metal device on the lab; route the caller to a CPU path',
    'runningboard': 'runningboardd is not provided; confirm the caller tolerates it',
}


def classify_oslog(image, msg, typ):
    text = '%s %s' % (image, msg)
    for cls, rx, cat, owner, sev, label in OSLOG_CLASSES:
        if rx.search(text):
            if cls == 'security':
                m = RX['errsec'].search(msg) or RX['osstatus'].search(msg)
                if m:
                    code = next((g for g in m.groups() if g), m.group(0))
                    try:
                        label = OSSTATUS.get(int(code), code)
                    except ValueError:
                        label = code
            return cls, cat, owner, (sev + 1 if typ == 'fault' and sev < 4 else sev), label
    return 'other', 'app', 'runtime additions', 3 if typ == 'fault' else 1, typ


def decode_xpc_names(hexstr):
    try:
        b = bytes.fromhex(hexstr[:4096] if len(hexstr) % 2 == 0 else hexstr[:-1])
    except ValueError:
        return []
    out = []
    for m in re.finditer(rb'[\x20-\x7e]{5,}', b):
        s = m.group(0).decode()
        if '.' in s and s not in out and not s.startswith(('handle', 'flags', 'name', 'type')):
            out.append(s)
    return out[:4]


def image_of(path):
    p = path.rstrip('/')
    m = re.search(r'/([^/]+)\.(?:framework|bundle|app)/[^/]+$', p)
    if m:
        return m.group(1)
    return os.path.basename(p)


NSLOG_TS = re.compile(r'^(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)(\.\d+)?')
GLOG_TS = re.compile(r'^[EWFI](\d\d)(\d\d) (\d\d):(\d\d):(\d\d)(\.\d+)')


def line_wall(line, run):
    """Wall clock of NSLog/glog lines (the labs log UTC). Rejected if outside the run."""
    m = NSLOG_TS.match(line)
    try:
        if m:
            dt = datetime.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)),
                                   int(m.group(6)), tzinfo=datetime.timezone.utc)
            w = dt.timestamp() + float(m.group(7) or 0)
        else:
            m = GLOG_TS.match(line)
            if not m or run.t0_wall is None:
                return None
            year = datetime.datetime.fromtimestamp(run.t0_wall, datetime.timezone.utc).year
            dt = datetime.datetime(year, int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)),
                                   int(m.group(5)), tzinfo=datetime.timezone.utc)
            w = dt.timestamp() + float(m.group(6))
    except ValueError:
        return None
    if run.t0_wall is not None and not (run.t0_wall - 120 <= w <= run.t0_wall + 6 * 3600):
        return None
    return w


# ---------------------------------------------------------------------------------------------
# Parsers for structured artifacts
# ---------------------------------------------------------------------------------------------
def jsonl(path, limit=None):
    with open_text(path) as f:
        for i, line in enumerate(f):
            if limit and i >= limit:
                break
            line = line.strip()
            if not line or line[0] not in '{[':
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue


def p_timeline(run, path):
    """run/timeline.jsonl from the canon monitor: t0, stderr size clock, frames, cpu, first UI."""
    stderr_clock = []
    last_frame_sha = None
    for d in jsonl(path):
        ev = d.get('event')
        t = d.get('t')
        if ev == 'monitor-start':
            run.t0_wall = d.get('wall')
            run.timeline['bound_s'] = d.get('bound')
        elif ev == 'bootstrap-count' and 'stderr_bytes' in d:
            stderr_clock.append((d['stderr_bytes'], t))
        elif ev == 'frame':
            sha = d.get('sha256')
            run.frames.append((t, sha != last_frame_sha))
            run.frame_sources.add('timeline (monitor frames)')
            last_frame_sha = sha
        elif ev == 'frame-repeat':
            run.frames.append((t, False))
        elif ev == 'cpu':
            run.cpu[(d.get('comm'), d.get('pid'))].append((t, (d.get('user') or 0) + (d.get('sys') or 0), d.get('state')))
        elif ev == 'marker' and d.get('marker') == 'evaluateJavaScript':
            run.timeline.setdefault('eval_t', t)
        elif ev == 'first-ui-frame':
            run.timeline.setdefault('first_ui_t', t)
        elif ev == 'monitor-end':
            run.timeline['end'] = d
            run.end_t = t
        elif ev == 'proc':
            run.pid_tags.setdefault(str(d.get('pid')), proc_role(d.get('comm'), d.get('cmdline')))
        elif ev == 'clock-pair' and d.get('mono') is not None and t is not None and run.mono_pair is None:
            # canon4.7: CLOCK_MONOTONIC <-> monitor t, for `mono_us=` on darling:/linux-display/darlingserver lines
            run.mono_pair = (float(d['mono']), float(t))
            if d.get('wall_now') is not None:
                run.mono_offset = float(d['wall_now']) - float(d['mono'])
            run.hooks['clock-pair'] += 1
        if t is not None:
            run.end_t = max(run.end_t or 0, t)
    if stderr_clock:
        # bytes are non-decreasing; keep the first time each size was seen
        clk, seen = [], -1
        for b, t in sorted(stderr_clock, key=lambda x: (x[1], x[0])):
            if b > seen:
                clk.append((b, t))
                seen = b
        run.byte_clocks['app-stderr'] = clk


def proc_role(comm, cmdline):
    """Role of a monitored process from its argv (mldr images all have comm 'mldr')."""
    argv0 = (cmdline or '').split(' ')[0]
    if comm == 'darlingserver' or argv0.endswith('/darlingserver'):
        return 'darlingserver'
    if argv0.endswith('/DisplayHost'):
        return 'DisplayHost-stage'
    if '.app/' in argv0:
        return 'app'
    if '/libexec/' in argv0 or argv0.endswith('d'):
        return os.path.basename(argv0) or comm
    return comm


def p_phases(run, path):
    for d in jsonl(path):
        if d.get('phase') == 'launch-start':
            run.launch_wall = d.get('t')


def p_summary(run, path):
    with open_text(path) as f:
        d = json.load(f)
    m = d.get('metrics') or {}
    run.summary_metrics = m
    for k in ('time_to_first_ui_s', 'time_to_home_s'):
        if m.get(k) is not None:
            run.perf[k] = m[k]
            run.perf[k + '_src'] = os.path.relpath(path, run.root)
    lb = m.get('logbox') or {}
    if lb:
        run.perf['logbox'] = lb
    for s in d.get('steps') or []:
        if s.get('name') == 'event-prices':
            run.perf.setdefault('event_prices_s', {k: s.get(k) for k in ('page_s', 'buy_s', 'sell_s')})


DRIVER_LINE = re.compile(r'^(\d+(?:\.\d+)?) ([A-Z][A-Z_.]+)\s?(.*)$')


def p_driver(run, path):
    """Driver transcripts: run.py/.out (main), driver.log (lab 3), driver.log/gN.stdout (lab 2)."""
    rel = os.path.relpath(path, run.root)
    driver_t0 = None
    for raw in iter_lines(path):
        m = DRIVER_LINE.match(raw.strip())
        if not m:
            mh = re.search(r'\bHOME True time_to_home_s ([\d.]+)', raw)
            if mh:
                run.perf.setdefault('time_to_home_s', float(mh.group(1)))
                run.perf.setdefault('time_to_home_s_src', rel)
            continue
        t_d, kind, rest = float(m.group(1)), m.group(2), m.group(3)
        if kind == 'FIRST_UI':
            mm = re.match(r'(\d+\.\d+)(?: launch-start (\d+\.\d+))?', rest)
            if mm:
                fw = float(mm.group(1))
                driver_t0 = fw - t_d
                lw = float(mm.group(2)) if mm.group(2) else run.launch_wall
                if lw:
                    run.perf.setdefault('time_to_first_ui_s', round(fw - lw, 1))
                    run.perf.setdefault('time_to_first_ui_s_src', rel)
            elif rest.strip() == 'None':
                run.events.append({'kind': 'no-first-ui', 't': None, 'src': rel, 'line': raw.strip()})
        elif kind == 'HOME_FRAME':
            mm = re.search(r'time_to_home_s ([\d.]+)', rest)
            if mm:
                run.perf.setdefault('time_to_home_s', float(mm.group(1)))
                run.perf.setdefault('time_to_home_s_src', rel)
            elif driver_t0 and run.launch_wall:
                run.perf.setdefault('time_to_home_s', round(driver_t0 + t_d - run.launch_wall, 1))
                run.perf.setdefault('time_to_home_s_src', rel + ' (driver clock)')
        elif kind in ('PLAN.SENT', 'PLAN.DONE', 'PLAN.TIMEOUT'):
            mm = re.match(r'(\d+) (\S+)', rest)
            if mm:
                p = run.plans.setdefault(('driver', mm.group(1)), {'label': mm.group(2)})
                wall_t = run.t_of_wall(driver_t0 + t_d) if driver_t0 else None
                p[kind.split('.')[1].lower()] = wall_t if wall_t is not None else t_d
                p.setdefault('src', '%s' % rel)
        elif kind == 'GESTURE.TIMEOUT':
            run.events.append({'kind': 'gesture-timeout', 't': run.t_of_wall(driver_t0 + t_d) if driver_t0 else None,
                               'src': rel, 'line': raw.strip()})
        elif kind == 'APP.DEAD':
            run.events.append({'kind': 'app-dead', 't': run.t_of_wall(driver_t0 + t_d) if driver_t0 else None,
                               'driver_t': t_d, 'src': rel, 'line': raw.strip()})
        elif kind == 'RUN.EXITED.WHILE.WAITING':
            run.events.append({'kind': 'run-exited-waiting', 't': None, 'src': rel, 'line': raw.strip()})
        elif kind == 'SAMPLE':
            try:
                d = json.loads(rest)
            except ValueError:
                continue
            p_lab2_sample(run, d, rel, driver_t0)


def p_lab2_sample(run, d, rel, driver_t0=None):
    t = d.get('t')
    if run.launch_wall and driver_t0 is None:
        pass
    app = d.get('app')
    if isinstance(app, dict):
        run.series[('app', 'rss_mb')].append((t, app.get('rss_mb')))
        run.series[('app', 'threads')].append((t, app.get('threads')))
    for key, proc in (('displayhost', 'DisplayHost'), ('darlingserver', 'darlingserver')):
        for i, p in enumerate(d.get(key) or []):
            if p.get('threads', 0) > 1 or key == 'darlingserver':
                run.series[(proc, 'rss_mb')].append((t, p.get('rss_mb')))
                run.series[(proc, 'threads')].append((t, p.get('threads')))
    fr = d.get('frames') or {}
    if 'since_last_change_s' in fr:
        run.perf.setdefault('_lab2_static', []).append((t, fr.get('since_last_change_s'), fr.get('distinct_changes')))
    logs = d.get('logs') or {}
    for name, role in (('stderr.log', 'app-stderr'), ('stdout.log', 'app-stdout')):
        if name in logs and t is not None:
            run.byte_clocks.setdefault(role + '-lab2', []).append((logs[name], t))


def p_lab2_samples_file(run, path):
    for d in jsonl(path):
        p_lab2_sample(run, d, os.path.relpath(path, run.root))


def p_steps(run, path):
    rel = os.path.relpath(path, run.root)
    for d in jsonl(path):
        if d.get('t') is not None and d.get('kind') == 'plan':
            run.inputs.append((d['t'], d.get('label')))
        if d.get('stuck') or d.get('plan_error'):
            run.add('hang:step-stuck', 'hang', 'Driver step made no frame change (stuck) or plan error', 'FrontBoard host', 4,
                    None, None, rel, json.dumps(d)[:200], details={'labels': [d.get('label')]})


def p_soak_drive(run, path):
    rel = os.path.relpath(path, run.root)
    base = None
    for d in jsonl(path):
        if d.get('event') == 'soak-start' and d.get('mono') and d.get('since_ui') is not None:
            fu = run.timeline.get('first_ui_t')
            if fu is not None:
                base = (d['mono'], fu + d['since_ui'])
        if d.get('event') != 'cycle':
            continue
        for s in d.get('steps') or []:
            p = run.plans.setdefault(('soak', str(s.get('plan'))), {'label': s.get('label'), 'src': rel})
            sent = s.get('sent')
            p['mono'] = sent
            if base and sent:
                sent = base[1] + (sent - base[0])
            else:
                p['clock'] = 'mono'
            p['sent'] = sent
            if s.get('timeout'):
                p['timeout'] = sent
            elif s.get('ok'):
                p['done'] = sent


def p_appwatch(run, path):
    """valtools appwatch.sh: per-pid fds/threads/vmrss/maps + cgroup pids, every 5 s."""
    for d in jsonl(path):
        t = run.t_of_wall(d.get('wall'))
        if d.get('app'):
            run.pid_tags.setdefault(str(d['app']), 'app')
        if d.get('ds'):
            run.pid_tags.setdefault(str(d['ds']), 'darlingserver')
        for role in ('app', 'ds'):
            pid = str(d.get(role))
            p = d.get(pid)
            if not isinstance(p, dict):
                continue
            proc = 'app' if role == 'app' else 'darlingserver'
            for k in ('fds', 'threads', 'vmrss_kb', 'maps', 'vmsize_kb'):
                if k in p:
                    run.series[(proc, k)].append((t, p[k]))
            try:
                run.limits[(proc, 'fds')] = int(p.get('nofile'))
            except (TypeError, ValueError):
                pass
        cg = d.get('cg') or {}
        if 'pids_current' in cg:
            run.series[('unit', 'pids')].append((t, cg['pids_current']))
            try:
                run.limits[('unit', 'pids')] = int(cg.get('pids_max'))
            except (TypeError, ValueError):
                pass
            if cg.get('pids_refused'):
                run.add('resource:pids-refused', 'resource', 'cgroup refused task creation (pids.max hit)', 'harness', 4,
                        t, 'sampler', os.path.relpath(path, run.root), json.dumps(cg))


def p_sample_main(run, path):
    """main-lab stack/tools/sample.sh (sample.jsonl): darlingserver fds/memfd/rss, app threads."""
    for d in jsonl(path):
        t = run.t_of_wall(d.get('wall')) if d.get('wall') else d.get('t')
        for k, (proc, met) in {'ds_fds': ('darlingserver', 'fds'), 'ds_memfd': ('darlingserver', 'memfd'),
                               'ds_rss_kb': ('darlingserver', 'vmrss_kb'), 'app_threads': ('app', 'threads')}.items():
            if d.get(k) is not None:
                run.series[(proc, met)].append((t, d[k]))


def p_fdsample(run, path):
    """lab 3 fdsample.sh: darlingserver fds/memfd vs its soft limit, app linux threads."""
    for d in jsonl(path):
        if not d.get('darlingserver'):
            continue
        t = d.get('t')
        if run.launch_wall and run.t0_wall:
            pass
        for k, (proc, met) in {'fds': ('darlingserver', 'fds'), 'memfd': ('darlingserver', 'memfd'),
                               'app_linux_threads': ('app', 'threads')}.items():
            if d.get(k) is not None:
                try:
                    run.series[(proc, met)].append((t, int(d[k])))
                except (TypeError, ValueError):
                    pass
        try:
            run.limits[('darlingserver', 'fds')] = int(d.get('fd_soft_limit'))
        except (TypeError, ValueError):
            pass


def p_soak21(run, path):
    """lab 3 soak21 sampler: per-process fds/fd kinds/VmRSS + fault counters every 30 s."""
    hdr_wall = None
    rel = os.path.relpath(path, run.root)
    last_counters = None
    for d in jsonl(path):
        if d.get('kind') == 'soak21-header':
            hdr_wall = d.get('wall')
            if d.get('mono') and hdr_wall:
                run.mono_offset = hdr_wall - d['mono']
            continue
        if d.get('event') == 'app-gone':
            run.events.append({'kind': 'app-gone', 't': run.t_of_wall(hdr_wall + d['t']) if hdr_wall else None, 'src': rel})
            continue
        t = run.t_of_wall(hdr_wall + d['t']) if (hdr_wall and d.get('t') is not None) else d.get('t')
        for name, p in (d.get('procs') or {}).items():
            if not isinstance(p, dict):
                continue
            proc = {'darlingserver': 'darlingserver'}.get(name, name)
            if 'fds' in p:
                run.series[(proc, 'fds')].append((t, p['fds']))
            if 'VmRSS' in p:
                run.series[(proc, 'vmrss_kb')].append((t, p['VmRSS']))
            if 'threads' in p:
                run.series[(proc, 'threads')].append((t, p['threads']))
            ep = (p.get('fd_kinds') or {}).get('anon_eventpoll')
            if ep is not None:
                run.series[(proc, 'epoll_fds')].append((t, ep))
        if d.get('counters'):
            last_counters = d['counters']
    if last_counters:
        run.perf.setdefault('soak_counters', last_counters)


def p_hash50(run, path):
    """valtools hash50.py: framebuffer CRC every 20 ms; one row per change."""
    n = 0
    for d in jsonl(path):
        if run.mono_offset is None and d.get('mono_ns') and d.get('wall'):
            run.mono_offset = d['wall'] - d['mono_ns'] / 1e9
        if 'crc' in d and d.get('wall'):
            run.frames.append((run.t_of_wall(d['wall']), True))
            n += 1
    if n:
        run.frame_sources.add('hash50 (20 ms framebuffer CRC)')


SIG_HDR_MAIN = re.compile(r'^SIG(\d+) t=(\S+) sender_pid=(\d+) sender_tid=\d+ sender_comm=(\S+) .*?target_pid=(\d+) target_comm=(\S+) code=(-?\d+)')
SIG_HDR_L3 = re.compile(r'^SIG sig=(\d+) target=(\d+) sender_pid=(\d+) sender_tid=\d+ comm=(\S+) code=(-?\d+) .*?ns=(\d+).*?target_comm=(\S+)')


def p_sigtrace(run, path):
    """bpftrace signal traces: main-lab sigkill.bt (*.sigkill.txt) and lab 3 sigtrace21."""
    rel = os.path.relpath(path, run.root)
    cur = None
    section = None
    for raw in iter_lines(path):
        line = raw.rstrip()
        m = SIG_HDR_MAIN.match(line)
        m3 = None if m else SIG_HDR_L3.match(line)
        if m or m3:
            if cur:
                run.signal_events.append(cur)
            if m:
                cur = {'sig': int(m.group(1)), 'clock': m.group(2), 'sender_pid': m.group(3), 'sender': m.group(4),
                       'target_pid': m.group(5), 'target': m.group(6), 'code': int(m.group(7)), 'ustack': [],
                       'kstack': [], 'src': rel}
            else:
                cur = {'sig': int(m3.group(1)), 'target_pid': m3.group(2), 'sender_pid': m3.group(3),
                       'sender': m3.group(4), 'code': int(m3.group(5)), 'target': m3.group(7), 'ustack': [],
                       'kstack': [], 'src': rel}
            section = None
            continue
        s = line.strip()
        mw = re.match(r'# maps snapshot \d+ (\d+\.\d+)', s)
        if mw and cur and cur.get('wall') is None:
            cur['wall'] = float(mw.group(1))
        if s in ('kstack:', 'KSTACK'):
            section = 'kstack'
        elif s in ('ustack:', 'USTACK'):
            section = 'ustack'
        elif s == 'END' or s.startswith('#'):
            section = None
        elif cur and section and s:
            cur[section].append(s)
    if cur:
        run.signal_events.append(cur)
    for ev in run.signal_events:
        if ev.get('wall') is None and ev.get('clock') and run.t0_wall:
            mm = re.match(r'(\d\d):(\d\d):(\d\d)$', ev['clock'])
            if mm:
                day = datetime.datetime.fromtimestamp(run.t0_wall, datetime.timezone.utc).replace(
                    hour=int(mm.group(1)), minute=int(mm.group(2)), second=int(mm.group(3)), microsecond=0)
                w = day.timestamp()
                if w < run.t0_wall - 3600:
                    w += 86400
                ev['wall'] = w
        ev['t'] = run.t_of_wall(ev.get('wall'))


THREAD_LINE = re.compile(r'^(\w+) (\d+) (\S+) st=(\S) (\d+) (\d+) wchan=(\S+) sys=(-?\d+)')


def p_threads(run, path):
    """lab 2 stall3 threads-N.txt: per-thread state, wchan and current syscall."""
    rel = os.path.relpath(path, run.root)
    rows = []
    for raw in iter_lines(path):
        m = THREAD_LINE.match(raw.strip())
        if m:
            rows.append({'proc': m.group(1), 'tid': m.group(2), 'name': m.group(3), 'state': m.group(4),
                         'wchan': m.group(7), 'sys': int(m.group(8))})
    if rows:
        run.thread_dumps.append({'src': rel, 'rows': rows})


def p_stacks(run, path):
    """lab 2 stall3 gdb frame-pointer walks (*.stacks): '### tid N name X' then module+offset frames."""
    rel = os.path.relpath(path, run.root)
    cur, out = None, []
    for raw in iter_lines(path):
        s = raw.strip()
        m = re.match(r'### tid (\d+) name (.*)', s)
        if m:
            cur = {'tid': m.group(1), 'name': m.group(2), 'frames': []}
            out.append(cur)
        elif cur and re.match(r'(pc|lr|ret) ', s):
            cur['frames'].append(s.split(None, 1)[1])
    if out:
        run.thread_dumps.append({'src': rel, 'stacks': out})


def p_js_console(run, path):
    """frostline-js-console.log: {message, kind, level, source, t} per JS console/RCTLog/exception line."""
    rel = os.path.relpath(path, run.root)
    for d in jsonl(path):
        kind, level = d.get('kind'), d.get('level')
        msg = str(d.get('message', ''))
        t = run.t_of_wall(d.get('t'))
        if 'MapLibre' in msg and ('compile failed' in msg or 'Failed to register' in msg or 'Shader' in msg):
            sh = re.search(r'(\w+Shader)#', msg)
            run.add('gpu:shader-compile', 'gpu', 'MapLibre shader compile/register failures (nil MTLDevice, no Metal backend)',
                    'DisplayHost', 3, t, 'js-console', rel, msg[:240], details={'shaders': [sh.group(1)] if sh else []},
                    nxt='MapLibre does not check for a nil device; give it a CPU/GL fallback or hide the map surface')
            continue
        if 'MapLibre' in msg and '[ERROR]' in msg:
            run.add('app:maplibre:%s' % norm_msg(msg[msg.find('[event]'):], 50), 'app', 'MapLibre error: %s' % norm_msg(
                msg[msg.find('[event]'):], 100), 'app', 2, t, 'js-console', rel, msg[:240])
            continue
        if kind in ('js_error', 'soft_exception') or (isinstance(level, int) and level >= 3):
            sev, title = 3, 'JS %s: %s' % (kind, norm_msg(msg, 100))
        elif kind == 'http_failure':
            sev, title = 1, 'JS request failed: %s' % norm_msg(msg, 100)
        elif kind == 'rctlog' and level == 2:
            sev, title = 1, 'RCTLog warning: %s' % norm_msg(msg, 100)
        else:
            continue
        run.add('app:js:%s:%s' % (kind, norm_msg(msg, 60)), 'app', title, 'app', sev, t, 'js-console', rel, msg[:240])


def p_maps(run, path):
    run.maps_files.append(path)


def p_server_log(run, path):
    """darlingserver stderr (server.log next to the app stderr; server-gN/server.log per relaunch generation):
    canon4.7 mach-msg-error (rate-limited per stage/mr/msgh_id) and microthread snapshots."""
    rel = os.path.relpath(path, run.root) if path.startswith(run.root) else path
    gen = re.search(r'server-g(\d+)', path)
    cur = None
    for lineno, raw in enumerate(iter_lines(path), 1):
        line = raw.rstrip('\n')
        if not line.startswith('darlingserver: '):
            if GENERIC_FATAL.search(line):
                run.add('darlingserver:text:%s' % norm_msg(GENERIC_FATAL.search(line).group(0), 30), 'fault',
                        'darlingserver log: %s' % norm_msg(line, 110), 'darlingserver', 3, None, None,
                        '%s:%d' % (rel, lineno), line)
            continue
        mono = None
        mm = RX['mono_us'].search(line)
        if mm:
            mono = int(mm.group(1))
            line = line[:mm.start()]
        src = '%s:%d' % (rel, lineno)
        m = RX['ds_mach_err'].match(line)
        if m:
            run.hooks['mach-msg-error'] += 1
            stage, mr, mid, pid, n = m.group(1), m.group(2), int(m.group(3)), m.group(5), int(m.group(6))
            t, ts = run.t_of_mono_us(mono)
            mrn = mach_msg_name(mr)
            idn = msgh_id_name(mid)
            who = '%s(%s)' % (run.pid_tags.get(pid, 'pid'), pid)
            f = run.add_sampled('mig:mach-msg:%s:%s:%d' % (stage, mrn, mid), 'all', n, 2, 'bootstrap',
                                'darlingserver mach_msg %s failed: %s, msgh_id %d (0x%x)%s' % (
                                    stage, mrn, mid, mid, ' = ' + idn if idn else ''),
                                'darlingserver', 1 if 'INVALID_DEST' in mrn and stage.startswith('send') else 2,
                                t, ts, src, line, caller='pid ' + who,
                                details={'stage': stage, 'mr': mr, 'mr_name': mrn, 'msgh_id': mid, 'msgh_id_name': idn,
                                         'pids': [who]},
                                nxt=('A send to a dead/invalid port (peer gone or right already released); a burst of '
                                     'these from one pid is that process talking to a service that died'
                                     if 'INVALID_DEST' in mrn else
                                     'Find the waiting caller (timeouts) or the peer (dead ports) for this msgh_id'))
            if gen:
                f.details.setdefault('generations', [])
                if int(gen.group(1)) not in f.details['generations']:
                    f.details['generations'].append(int(gen.group(1)))
            continue
        m = RX['ds_snap_begin'].match(line)
        if m:
            run.hooks['ds-snapshot'] += 1
            t, ts = run.t_of_mono_us(mono)
            cur = {'n': int(m.group(1)), 'threads': int(m.group(2)), 'processes': int(m.group(3)), 't': t, 'src': src,
                   'rows': [], 'generation': int(gen.group(1)) if gen else None}
            run.ds_snapshots.append(cur)
            continue
        m = RX['ds_snap_thread'].match(line)
        if m and cur is not None:
            cur['rows'].append({'tid': m.group(1), 'pid': m.group(3), 'suspended': m.group(4) == '1',
                                'running': m.group(5) == '1', 'dead': m.group(6) == '1', 'terminating': m.group(7) == '1',
                                'active': m.group(8), 'pending': m.group(9), 'interrupts': int(m.group(10)),
                                'pending_interrupts': int(m.group(11)), 'defer_s2c': m.group(12) == '1'})
            continue
        m = RX['ds_snap_end'].match(line)
        if m:
            cur = None
            continue


STALLSNAP_DIR = re.compile(r'(?:^|/)stallsnap/(\d+)-([\w\-]+)/')


def p_stallsnap_summary(run, path):
    """RUN/stallsnap/<n>-<trigger>/summary.json (canon4.7 stall snapshot)."""
    with open_text(path) as fh:
        d = json.load(fh)
    rel = os.path.relpath(path, run.root)
    run.hooks['stallsnap'] += 1
    t = run.t_of_wall(d.get('wall'))
    if t is None and d.get('mono') is not None:
        t = run.t_of_mono_us(int(float(d['mono']) * 1e6))[0]
    procs = []
    for p in d.get('processes') or []:
        role = str(p.get('role') or '')
        tag = {'app': 'app', 'displayhost': 'DisplayHost', 'darlingserver': 'darlingserver'}.get(
            role, role.split(':', 1)[1] if role.startswith('daemon:') else role)
        if p.get('pid') is not None:
            run.pid_tags.setdefault(str(p['pid']), tag)
        procs.append({'pid': p.get('pid'), 'role': tag, 'threads': p.get('threads'), 'states': p.get('states')})
    run.stallsnaps.append({'n': d.get('n'), 'trigger': d.get('trigger'), 'detail': d.get('detail'), 't': t, 'src': rel,
                           'processes': procs, 'ds_microthreads': d.get('darlingserver_microthreads')})


def p_stallsnap_threads(run, path):
    """stallsnap threads-<role>-<pid>.json: {threads, states, rows:[{tid, comm, state, wchan, syscall, kstack}]}."""
    with open_text(path) as fh:
        d = json.load(fh)
    rel = os.path.relpath(path, run.root)
    m = re.match(r'threads-(.+)-(\d+)\.json$', os.path.basename(path))
    role = m.group(1) if m else 'proc'
    role = {'displayhost': 'DisplayHost', 'darlingserver': 'darlingserver', 'app': 'app'}.get(
        role, role[7:] if role.startswith(('daemon:', 'daemon_')) else role)
    rows = []
    for r in d.get('rows') or []:
        sc = str(r.get('syscall') or '')
        tok = sc.split(' ')[0] if sc else ''
        try:
            nr = int(tok)
        except ValueError:
            nr = -1          # 'running' or unreadable
        rows.append({'proc': role, 'tid': str(r.get('tid')), 'name': r.get('comm') or '?', 'state': r.get('state') or '?',
                     'wchan': r.get('wchan') or '-', 'sys': nr, 'kstack': (r.get('kstack') or [])[:3]})
    sm = STALLSNAP_DIR.search(rel.replace(os.sep, '/'))
    run.thread_dumps.append({'src': rel, 'rows': rows, 'role': role, 'pid': m.group(2) if m else None,
                             'snapshot': '%s-%s' % (sm.group(1), sm.group(2)) if sm else None})


def p_relaunch_req(run, path):
    """canon4.6 relaunch requests: frostline-relaunch-<n>.req (pending) / .taken (consumed by run.py), in R/control/<run name>/
    from lab 3 v163 (in the app run folder before)."""
    b = os.path.basename(path)
    body = {}
    try:
        with open_text(path) as fh:
            body = json.loads(fh.read() or '{}')
    except ValueError:
        pass
    run.relaunch_requests.append({'name': b, 'taken': b.endswith('.taken'),
                                  'clear_state': bool(isinstance(body, dict) and body.get('clear_state'))})


def p_relaunches(run, path):
    """RUN/relaunches.jsonl (frostline agent CLI): one row per relaunch with its phases and time to home."""
    for d in jsonl(path):
        g = d.get('generation')
        if isinstance(g, int):
            cur = run.relaunch_records.setdefault(g, {})
            cur.update({k: d[k] for k in ('t0', 'relaunch_s', 'ok', 'home_by', 'clear_state', 'from_pid', 'pid')
                        if k in d})


def p_launch_result(run, path):
    """demoapp-launch result.json: launch.generations (canon4.6 relaunch generations: killed_app_pid, request)."""
    with open_text(path) as fh:
        d = json.load(fh)
    gens = ((d.get('launch') or {}).get('generations') or []) if isinstance(d, dict) else []
    clock = d.get('time_scale') if isinstance(d, dict) else None
    if isinstance(clock, dict) and clock.get('live') and isinstance(clock.get('segments'), list):
        segs = [tuple(g.get(k) for k in ('n', 'host_mono_ns', 'app_mono_ns')) for g in clock['segments'] if isinstance(g, dict)]
        run.time_segments = [g for g in segs if all(type(x) is int and x > 0 for x in g)]
    for g in gens:
        if isinstance(g, dict):
            run.generations.append({k: g.get(k) for k in ('generation', 'pid', 'exit', 'started_s', 'seconds',
                                                           'killed_app_pid', 'relaunch_request', 'auto_retry',
                                                           'unrequested_exit', 'start_hang_killed', 'cleared_state')})


GENERIC_FATAL = re.compile(r'native-fault |Invalid wlh state|Disconnect with invalid receive port|__simple_abort|'
                           r'Terminating app due to uncaught|EXC_BAD_ACCESS|Too many open files|errSec\w+|'
                           r'AG::precondition_failure|BAD SEND STATUS')


def p_generic(run, path):
    """Unknown text file: count only universal fault signatures (bounded, never fatal)."""
    rel = os.path.relpath(path, run.root)
    hits = collections.Counter()
    ex = {}
    with open_text(path) as f:
        for i, line in enumerate(f):
            if i > 400000:
                run.notes.append('%s: generic scan stopped at 400k lines' % rel)
                break
            m = GENERIC_FATAL.search(line)
            if m:
                k = m.group(0)
                hits[k] += 1
                ex.setdefault(k, (i + 1, line.strip()[:240]))
    for k, n in hits.items():
        if k == 'native-fault ':
            continue   # authoritative copy is in the app stderr
        run.add('generic:%s:%s' % (norm_msg(k, 30), os.path.basename(path)), 'fault' if 'Too many' not in k else 'resource',
                'Signature "%s" in %s' % (k.strip(), os.path.basename(path)), 'harness' if 'BAD SEND' in k else 'libsystem_kernel',
                2, None, None, '%s:%d' % (rel, ex[k][0]), ex[k][1], inc=n)


# Parser registry: (name, predicate(relpath, basename, head) -> bool, function, phase, description)
SKIP_NAMES = re.compile(r'\.(rgba|png|jpg|o|dylib|bin|bt|c|m|h|py|sh|d|patch|diff|gdberr|raw)$|^(feed|worker|manifest-response)\b|'
                        r'^result\.json$|^launch\.json$|^service-launch\.json$|^receipt\.json$|^readiness\.json$|^meta\.json$')


def _is(*names):
    return lambda rel, base, head: base in names


PARSERS = [
    ('timeline', lambda r, b, h: b in ('timeline.jsonl', 'timeline.jsonl.gz'), p_timeline, 0,
     'canon monitor timeline: t0, stderr-size clock, frames, per-process CPU, first UI, end'),
    ('phases', _is('phases.jsonl'), p_phases, 0, 'run.sh phases (launch-start wall)'),
    ('stallsnap', lambda r, b, h: b == 'summary.json' and STALLSNAP_DIR.search(r.replace(os.sep, '/')) is not None,
     p_stallsnap_summary, 1, 'canon4.7 stall snapshot summary (trigger, processes, thread states)'),
    ('stallsnap-threads', lambda r, b, h: re.match(r'threads-.+-\d+\.json$', b) is not None, p_stallsnap_threads, 1,
     'canon4.7 stall snapshot per-process threads (state/wchan/syscall/kstack) -> thread dump'),
    ('summary', _is('summary.json'), p_summary, 1, 'main-lab summary.json metrics (first UI, home, LogBox)'),
    ('server-log', lambda r, b, h: b in ('server.log', 'server.log.gz') and (h.startswith(b'darlingserver') or
                                                                           'demoapp-launch' in r or 'server-g' in r),
     p_server_log, 2, 'darlingserver stderr: mach-msg-error (msgh_id, mr decoded), microthread snapshots'),
    ('relaunch-req', lambda r, b, h: re.match(r'frostline-relaunch-\d+\.(req|taken)$', b) is not None, p_relaunch_req, 1,
     'canon4.6 relaunch requests (.req/.taken)'),
    ('relaunches', lambda r, b, h: re.match(r'relaunch(es|\d+)\.jsonl$', b) is not None, p_relaunches, 1,
     'frostline agent CLI relaunch records (per-generation time to home)'),
    ('launch-result', lambda r, b, h: b == 'result.json', p_launch_result, 0,
     'demoapp-launch result.json launch.generations (relaunch kills)'),
    ('driver', lambda r, b, h: b.endswith('.out') and h.startswith(b'canon') or b in ('driver.log',) or
     re.match(r'^g\d+(\.stdout|-g\.log)$', b) is not None or (b.endswith('.out') and re.search(rb'^\d+\.\d (PREFIX|FIRST_UI)', h, re.M)),
     p_driver, 1, 'driver transcripts: FIRST_UI, HOME_FRAME, PLAN.*, APP.DEAD, SAMPLE'),
    ('lab2-samples', _is('samples.jsonl'), p_lab2_samples_file, 1, 'lab 2 samples.jsonl (rss/threads/frames/log sizes)'),
    ('appwatch', lambda r, b, h: b.endswith('appwatch.jsonl'), p_appwatch, 1, 'valtools appwatch (fds/threads/RSS/maps/pids)'),
    ('sample-main', _is('sample.jsonl'), p_sample_main, 1, 'stack/tools sample.sh (darlingserver fds/rss, app threads)'),
    ('fdsample', _is('fdsample.jsonl'), p_fdsample, 1, 'lab 3 fdsample (darlingserver fds vs limit)'),
    ('soak21', lambda r, b, h: re.match(r'soak21-\d+\.jsonl$', b) is not None, p_soak21, 1, 'lab 3 soak21 sampler'),
    ('soak-drive', lambda r, b, h: re.match(r'soak21-drive-\d+\.jsonl$', b) is not None, p_soak_drive, 1,
     'lab 3 soak driver cycles (plan timeouts)'),
    ('steps', _is('steps.jsonl'), p_steps, 1, 'lab 2 driver steps (stuck flags)'),
    ('hash50', lambda r, b, h: b.endswith('hash50.jsonl'), p_hash50, 1, 'framebuffer CRC sampler (changed frames/s)'),
    ('sigtrace', lambda r, b, h: b.endswith('sigkill.txt') or b == 'sigtrace.txt' or
     re.match(r'sigtrace\d*-\d+\.txt$', b) is not None, p_sigtrace,
     1, 'bpftrace signal traces (sender, code, stacks); RUN/sigtrace.txt from `frostline up --sigtrace`'),
    ('threads', lambda r, b, h: re.match(r'threads-\d+\.txt$', b) is not None, p_threads, 1,
     'thread dump: state/wchan/syscall per thread'),
    ('stacks', lambda r, b, h: b.endswith('.stacks'), p_stacks, 1, 'gdb frame-pointer walks (module+offset)'),
    ('js-console', lambda r, b, h: b == 'frostline-js-console.log', p_js_console, 2, 'JS console/RCTLog/exceptions'),
    ('maps', lambda r, b, h: re.match(r'(maps-\d+\.txt|app\.maps|maps-app\.txt|.*-\d+\.maps|maps-[a-z]+-\d+\.txt)$', b)
     is not None or
     (b.startswith('maps') and re.match(rb'^[0-9a-f]+-[0-9a-f]+ [r-]', h) is not None), p_maps, 1,
     '/proc maps snapshots for module+offset symbolization'),
    ('app-stderr', lambda r, b, h: b in ('stderr.log', 'stderr.log.gz') and ('app' in r.split(os.sep) or 'demoapp-launch' in r or
                                                                           'launch' in r.split(os.sep)),
     None, 2, 'app process stderr: darling/linux-display/frostline lines, NSLog, glog'),
    ('app-stdout', lambda r, b, h: b in ('stdout.log', 'stdout.log.gz') and ('app' in r.split(os.sep) or 'demoapp-launch' in r or
                                                                           'launch' in r.split(os.sep)),
     None, 2, 'app stdout: libsystem_kernel prints (Unimplemented syscall, ioctl passthrough)'),
    ('daemon-stderr', lambda r, b, h: re.match(r'(securityd|trustd|\w+d)\.stderr$', b) is not None, None, 2,
     'daemon stderr (securityd, trustd, ...)'),
    ('generic', lambda r, b, h: True, p_generic, 3, 'any other text file: universal fault signatures only'),
]


# ---------------------------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------------------------
def sibling_paths(root):
    """Sidecars named after this run, excluding siblings owned by longer run names."""
    parent = os.path.dirname(root.rstrip('/'))
    base = os.path.basename(root.rstrip('/'))
    try:
        names = sorted(os.listdir(parent))
    except OSError:
        return []
    def is_run_dir(n):
        d = os.path.join(parent, n)
        return os.path.isdir(d) and any(os.path.exists(os.path.join(d, m)) for m in
                                        ('run', 'summary.json', 'boot.json', 'timeline.jsonl', 'agent-calls.jsonl'))
    others = [n for n in names if n != base and is_run_dir(n)]
    def owned_by_other(n):
        # a longer run name that this one is a prefix of (c4.9-s3-1 vs c4.9-s3-12) owns its own sidecars
        return any(n == o or n.startswith((o + '.', o + '-')) for o in others if len(o) > len(base) or not base.startswith(o))
    out = []
    for n in names:
        if n == base or owned_by_other(n):
            continue
        if n.startswith((base + '.', base + '-')):
            out.append(os.path.join(parent, n))
    return out


def discover(run, extras=(), siblings=True, max_bytes=400 << 20):
    """Collect candidate files: the run dir (recursive), files the run points to (app stderr dir),
    sibling sidecars named after the run (<run>.*, <run>-*), and --extra paths."""
    roots = [run.root]
    tl = None
    for cand in ('run/timeline.jsonl', 'run/run/timeline.jsonl', 'timeline.jsonl'):
        if os.path.exists(os.path.join(run.root, cand)):
            tl = os.path.join(run.root, cand)
            break
    if tl:
        try:
            for d in jsonl(tl, limit=5000):
                if d.get('event') == 'stderr-open' and d.get('path'):
                    app_dir = os.path.dirname(d['path'])
                    if os.path.isdir(app_dir) and not app_dir.startswith(run.root):
                        roots.append(app_dir)
                        # lab 3 v163: relaunch requests live in the run's host-owned control folder R/control/<run name>/
                        ctl = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(app_dir))), 'control',
                                           os.path.basename(app_dir))
                        if os.path.isdir(ctl) and not os.path.islink(ctl):
                            roots.append(ctl)
                    break
        except OSError:
            pass
    for cand in ('run/launch.stdout', 'run/run/launch.stdout', 'launch.stdout'):
        lo = os.path.join(run.root, cand)
        if os.path.isfile(lo) and not os.path.islink(lo):
            try:
                with open(lo, errors='replace') as stream:
                    rows = [json.loads(line) for line in stream if line.startswith('{"controller"')]
                ctl = rows[-1].get('controller') if rows and isinstance(rows[-1], dict) else None
                if isinstance(ctl, str) and ctl:
                    ucg = os.path.join(ctl, 'unit-cgroup.json')
                    if os.path.isfile(ucg) and not os.path.islink(ucg):
                        roots.append(ucg)
            except (OSError, ValueError):
                pass
            break
    if siblings:
        roots += sibling_paths(run.root)
    roots += list(extras)
    seen = set()
    out = []
    for r in roots:
        if os.path.isfile(r):
            cands = [r]
        else:
            cands = []
            for dp, dn, fn in os.walk(r):
                dn[:] = [d for d in dn if not d.startswith('.') and d not in ('shots', 'frames', '__pycache__', 'doctor',
                                                                              'doctor-out') and
                         not re.match(r'frames\.g\d+$', d)]
                for f in fn:
                    cands.append(os.path.join(dp, f))
        for p in cands:
            rp = os.path.realpath(p)
            if rp in seen:
                continue
            seen.add(rp)
            b = os.path.basename(p)
            if (SKIP_NAMES.search(b) and not (b == 'result.json' and os.path.exists(os.path.join(os.path.dirname(p),
                                                                                                 'stderr.log')))) \
                    or b.startswith('frame-'):
                continue        # result.json is read only in the app run dir (launch generations)
            try:
                sz = os.path.getsize(p)
            except OSError:
                continue
            if sz == 0 and not re.match(r'frostline-relaunch-\d+\.(req|taken)$', b):
                continue
            if sz > max_bytes:
                run.notes.append('%s: skipped (%d bytes > --max-bytes)' % (p, sz))
                continue
            head = file_head(p, 512)
            if b'\x00' in head[:512] and not p.endswith('.gz'):
                continue    # binary
            out.append(p)
    return out


def classify(run, path):
    rel = os.path.relpath(path, run.root) if path.startswith(run.root) else path
    base = os.path.basename(path)
    if base.endswith('.gz') and base not in ('stderr.log.gz', 'stdout.log.gz', 'timeline.jsonl.gz'):
        base = base[:-3]
    head = file_head(path, 2048)
    for name, pred, fn, phase, _ in PARSERS:
        try:
            if pred(rel, base, head):
                return name, fn, phase
        except Exception:
            continue
    return 'generic', p_generic, 3


# ---------------------------------------------------------------------------------------------
# Symbolization (module+offset from the run's own /proc maps snapshots; optional llvm-nm names)
# ---------------------------------------------------------------------------------------------
MAPS_LINE = re.compile(r'^([0-9a-f]+)-([0-9a-f]+)\s+(\S+)\s+([0-9a-f]+)\s+\S+\s+\d+\s*(.*)$')


def maps_role(path):
    b = os.path.basename(path)
    if re.search(r'(^|[-_/])dh[-_.]', b) or b.startswith('maps-displayhost-'):
        return 'DisplayHost'
    m = re.match(r'maps-([a-z]+)-\d+\.txt$', b)
    if m and m.group(1) != 'app':
        return m.group(1)
    return 'app'


def build_maps_index(run, role='app'):
    if run.maps_index is None:
        run.maps_index = {}
    if role in run.maps_index:
        return run.maps_index[role]
    idx = []   # (lo, hi, path, base, source)
    for mf in sorted(run.maps_files):
        if maps_role(mf) != role:
            continue        # another process's address space (DisplayHost maps never symbolize app faults)
        regions, base = [], {}
        try:
            for line in iter_lines(mf):
                m = MAPS_LINE.match(line)
                if not m or not m.group(5).startswith('/'):
                    continue
                lo, hi, p = int(m.group(1), 16), int(m.group(2), 16), m.group(5).strip()
                regions.append((lo, hi, p))
                base[p] = min(lo, base.get(p, lo))
        except OSError:
            continue
        for lo, hi, p in regions:
            idx.append((lo, hi, p, base[p], os.path.relpath(mf, run.root)))
    idx.sort()
    run.maps_index[role] = idx
    return idx


def symbolize(run, addr, role='app'):
    idx = build_maps_index(run, role)
    a = addr & 0xffffffffffff
    i = bisect.bisect_right(idx, (a, float('inf'))) - 1
    # several snapshots overlap; scan back a little for a containing region
    for j in range(i, max(i - 64, -1), -1):
        lo, hi, p, base, srcf = idx[j]
        if lo <= a < hi:
            img = basename_image(p)
            off = a - base
            sym = KNOWN_SITES.get((img, off), (None, None))[0]
            if sym is None and run.symbolizer:
                sym = run.symbolizer(p, off)
            return {'addr': '0x%x' % a, 'image': img, 'offset': '0x%x' % off, 'symbol': sym, 'maps': srcf}
        if hi < a - (1 << 32):
            break
    return {'addr': '0x%x' % a, 'image': None, 'offset': None, 'symbol': None}


def make_llvm_symbolizer(tool):
    cache = {}

    def sym(path, off):
        if not os.path.exists(path):
            return None
        if path not in cache:
            out = ''
            # --no-dyldinfo: without it llvm-nm-19 spends ~90 s on UIKitCore's dyld export trie (MEASURED, main lab);
            # with it 0.2 s. Retry without the flag for an llvm-nm that does not know it.
            for extra in (['--no-dyldinfo'], []):
                try:
                    out = subprocess.run([tool, '-n', '--defined-only', '--arch=arm64'] + extra + [path],
                                         capture_output=True, text=True, timeout=60).stdout
                except (OSError, subprocess.SubprocessError):
                    out = ''
                if out:
                    break
            s = []
            for l in out.splitlines():
                m = re.match(r'([0-9a-f]+) \w (.*)', l)
                if m:
                    s.append((int(m.group(1), 16), m.group(2)))
            s.sort()
            cache[path] = (s, [a for a, _ in s])
        s, addrs = cache[path]
        i = bisect.bisect_right(addrs, off) - 1
        return '%s+0x%x' % (s[i][1], off - s[i][0]) if i >= 0 else None
    return sym


def fmt_frame(fr):
    if not fr.get('image'):
        return fr['addr']
    return '%s+%s%s' % (fr['image'], fr['offset'], ' (%s)' % fr['symbol'] if fr.get('symbol') else '')


# ---------------------------------------------------------------------------------------------
# Correlation: faults, signals, hangs, resources, perf, outcome, signatures
# ---------------------------------------------------------------------------------------------
def correlate(run):
    sigs_found = {}

    def signature(sid, evidence, t=None, t_src=None, src=None, measured=True, extra=None):
        s = SIGNATURES[sid]
        f = run.add('signature:%s' % sid, 'signature', s['title'], s['owner'], s['sev'], t, t_src, src, None,
                    nxt=s['next'], details=dict({'known_cause': s['cause']}, **(extra or {})), measured=measured)
        for e in evidence:
            if e not in f.evidence:
                f.evidence.append(e)
        sigs_found[sid] = f
        return f

    # 0. canon4.6 relaunch generations: the runner SIGKILLs the app on purpose; mark those exits before anything
    #    turns them into crash/watchdog findings.
    gens = analyze_generations(run)
    # 1. native faults (darling sigexc handler). App faults are symbolized with the app's maps; canon4.7
    #    native-fault-symbol rows symbolize a fault in ANY process (DisplayHost, daemons). A later fault in another
    #    process (DisplayHost stage re-raising the child's trap) is a cascade.
    app_exes = {os.path.basename(p) for lo, hi, p, b, sf in build_maps_index(run, 'app') if re.search(r'\.app/[^/]+$', p)}

    def proc_of(fl):
        tag = run.pid_tags.get(str(fl.get('pid'))) if fl.get('pid') else None
        tag = tag or run.pid_tags.get(str(fl['tid']))
        exe = fl.get('exe')
        if not tag and exe:
            if 'DisplayHost' in exe:
                tag = 'DisplayHost'
            elif exe in app_exes:
                tag = 'app'
            elif fl.get('pid'):
                tag = exe
        return tag or 'app'

    def role_of(tag):
        return 'DisplayHost' if tag and tag.startswith('DisplayHost') else tag
    app_faults = [fl for fl in run.faults if proc_of(fl) == 'app']
    root_fault_t = min((fl['t'] for fl in app_faults if fl['t'] is not None), default=None)
    for idx, fl in enumerate(run.faults):
        proc = proc_of(fl)
        sname = SIGNALS.get(fl['signal'], 'sig%d' % fl['signal'])
        casc = proc != 'app' and bool(app_faults) and (root_fault_t is None or fl['t'] is None or fl['t'] >= root_fault_t)
        frames, how = None, None
        if fl.get('syms'):
            frames = []
            for w in fl.get('sym_order') or sorted(fl['syms']):
                sy = fl['syms'][w]
                real = sy['image'] not in ('anon', 'unmapped', '-', '?')
                fr = {'addr': '0x%x' % sy['addr'] if real else '0x%x (%s)' % (sy['addr'], sy['image']),
                      'image': sy['image'] if real else None, 'offset': '0x%x' % sy['offset'] if real else None,
                      'symbol': None, 'what': w, 'path': sy.get('path')}
                if real:
                    fr['symbol'] = KNOWN_SITES.get((sy['image'], sy['offset']), (None, None))[0]
                    if fr['symbol'] is None and run.symbolizer and sy.get('path') and os.path.exists(sy['path']):
                        fr['symbol'] = run.symbolizer(sy['path'], sy['offset'])
                frames.append(fr)
            how = 'native-fault-symbol (fault-time image+offset, any process)'
            pc = next((x for x in frames if x['what'] == 'pc'), frames[0])
            if len(frames) < 3 and fl['frames']:
                rl = role_of(proc)
                if build_maps_index(run, rl):
                    frames += [symbolize(run, a, rl) for a in fl['frames'][:12]]
                else:
                    frames += [{'addr': '0x%x' % a, 'image': None} for a in fl['frames'][:12]]
        elif proc == 'app' or build_maps_index(run, role_of(proc)):
            rl = 'app' if proc == 'app' else role_of(proc)
            pc = symbolize(run, fl['pc'], rl)
            frames = [pc, symbolize(run, fl['lr'], rl)] + [symbolize(run, a, rl) for a in fl['frames'][:16]]
            how = 'maps snapshot (%s)' % rl
        if frames is None:
            stack = ['0x%x' % a for a in [fl['pc'], fl['lr']] + fl['frames'][:12]]
            run.add('fault:native:%s:%s' % (proc, sname), 'fault', '%sNative fault %s in %s (pc 0x%x; no maps snapshot of '
                    'that process)' % ('Cascade: ' if casc else '', sname, proc, fl['pc']), 'libsystem_kernel',
                    2 if casc else 4, fl['t'], fl['t_src'], fl['src'], fl['line'], details={'stack': stack, 'process': proc},
                    nxt='consequence of the app fault' if casc else 'Snapshot this process\'s maps at fault time to symbolize')
            continue
        stack = [fmt_frame(x) for x in frames]
        sid = KNOWN_SITES.get((pc.get('image'), int(pc['offset'], 16) if pc.get('offset') else None), (None, None))[1]
        if not sid:
            sid = next((s for rx, s in SIG_BY_SYMBOL if rx.search(' '.join(stack))), None)
        where = fmt_frame(pc) if pc.get('image') else '0x%x' % fl['pc']
        det = {'stack': stack, 'tid': fl['tid'], 'process': proc if proc != 'app' else fl['proc'], 'signature': sid,
               'symbolized_from': how,
               'preceded_by': ['%s %s' % (p[1], p[2]) for p in fl['preceded_by']]}
        for k in ('pid', 'exe'):
            if fl.get(k):
                det[k] = fl[k]
        if fl.get('fault_addr') is not None:
            det['fault_addr'] = '0x%x' % fl['fault_addr']
        if proc == 'app':
            key = 'fault:native:%s:%s' % (fl['signal'], fmt_frame(pc))
            title = 'Native fault %s in %s' % (sname, where)
            sev = 5
        else:
            key = 'fault:native:%s:%s:%s' % (proc, sname, fmt_frame(pc))
            title = '%sNative fault %s in %s at %s' % ('Cascade: ' if casc else '', sname, proc, where)
            sev = 2 if casc else (5 if (sid or proc.startswith('DisplayHost')) else 4)
        if fl.get('fault_addr') is not None:
            title += ' (fault address 0x%x)' % fl['fault_addr']
        f = run.add(key, 'fault', title, SIGNATURES[sid]['owner'] if sid else 'libsystem_kernel', sev, fl['t'], fl['t_src'],
                    fl['src'], fl['line'], details=det,
                    nxt=('consequence of the app fault' if casc else SIGNATURES[sid]['next'] if sid else
                         'Symbolize the stack on the lab (--symbolizer) and map the faulting library'))
        f.details['generation'] = generation_of(run, gens, fl)
        if sid and not casc:
            ev = ['native fault %s in %s at %s (%s)' % (sname, proc, fmt_frame(pc), fl['src'])]
            if fl.get('fault_addr') is not None:
                ev.append('fault address 0x%x' % fl['fault_addr'])
            ev += ['preceded by: %s' % p[2] for p in fl['preceded_by'] if 'filter=-8' in p[2]][-2:]
            if sid == 'libdispatch-workloop-return-uaf':
                ev += ['preceded by: %s' % p[2] for p in fl['preceded_by'] if 'wl-return-error' in p[2]][-2:]
            signature(sid, ev, fl['t'], fl['t_src'], fl['src'])
    # 1b. canon4.7 abort() sites (frostline-abort) and AttributeGraph os_log text before a SIGABRT
    for ab in run.aborts:
        tag = run.pid_tags.get(str(ab['pid']), 'pid ' + str(ab['pid']))
        stack = [site_str(x, run) for x in ([ab['caller']] + [x for x in ab['frames'] if x != ab['caller']])[:16]]
        sid = known_sid(stack)
        casc = tag != 'app' and root_fault_t is not None and ab['t'] is not None and ab['t'] >= root_fault_t
        f = run.add('fault:abort:%s:%s' % (tag, stack[0] if stack else '?'), 'fault', '%sabort() in %s called from %s' % (
            'Cascade: ' if casc else '', tag, stack[0] if stack else '?'),
            SIGNATURES[sid]['owner'] if sid else 'libsystem_kernel', 2 if casc else 5, ab['t'], ab['t_src'], ab['src'],
            ab['line'], details={'stack': stack, 'pid': ab['pid'], 'process': tag, 'signature': sid},
            nxt=SIGNATURES[sid]['next'] if sid else 'Read the abort caller; with the os_log mirror the reason text is above')
        ab['finding'] = f
        if sid and not casc:
            signature(sid, ['abort() in %s from %s (%s)' % (tag, stack[0], ab['src'])], ab['t'], ab['t_src'], ab['src'])
    # 2. exit traces (darling exit-trace: process exiting by signal)
    for ev in [e for e in run.events if e['kind'] == 'exit-trace']:
        st = ev['status']
        if ev.get('relaunch'):
            continue          # the chain exiting after a requested relaunch kill (counted under relaunch:)
        if 'signal' in st:
            tag = run.pid_tags.get(ev['tid'], 'tid ' + ev['tid'])
            addrs = [ev['pc']] + ev['frames'][:12]
            if tag == 'app':
                stack = [fmt_frame(symbolize(run, a)) for a in addrs]
            else:
                stack = ['0x%x' % a for a in addrs] + ['(no maps snapshot of %s; raw addresses)' % tag]
            run.add('fault:exit-trace:%s:%s' % (tag, st['signame']), 'fault',
                    'Process %s exited with status %d (%s), darling exit-trace' % (tag, st['raw'], st['signame']),
                    'libsystem_kernel', 2, ev['t'], ev['t_src'], ev['src'], ev['line'],
                    details={'stack': stack, 'process': tag},
                    nxt='Usually a cascade: the provider/parent exits with the crashed child\'s status; see the native fault')
    # 3. signals from bpftrace traces (ordered; later ones after a kill/server death are cascades). A sigtrace that
    #    kept running after the run (canon4.7 `--sigtrace` uses `timeout 3900`) also logs later runs' processes.
    end = run.end_t
    known = set(run.pid_tags) | {str(e.get('pid')) for e in run.events if e.get('pid')}
    foreign = [x for x in run.signal_events if end is not None and x.get('t') is not None and x['t'] > end + 30 and
               os.path.basename(x['src']) == 'sigtrace.txt' and str(x['target_pid']) not in known]
    if foreign:
        run.sigtrace_foreign = (len(foreign), max(x['t'] for x in foreign), foreign[0]['src'])
    fset = set(id(x) for x in foreign)
    sevs = sorted((x for x in run.signal_events if id(x) not in fset),
                  key=lambda e: (e.get('t') is None, e.get('t') or 0))
    root_t = None
    for s in sevs:
        name = SIGNALS.get(s['sig'], 'SIG%d' % s['sig'])
        t = s.get('t')
        if s['sig'] == 9 and s['code'] == -2:
            ev = 'SIGKILL from a POSIX timer (SI_TIMER, sender %s) to %s pid %s at %s (%s)' % (
                s['sender'], s['target'], s['target_pid'], fmt_t(t), s['src'])
            signature('render-watchdog', [ev], t, 'signal-trace', s['src'])
            root_t = t if root_t is None else min(root_t, t if t is not None else root_t)
            continue
        if s['sig'] in (9, 15) and s['target'] == 'darlingserver' and s['sender'] in ('python3', 'pkill', 'sudo', 'bash'):
            root_t = root_t if root_t is not None else None
            s['server_kill'] = True
            run.harness_stops.append(s)
            continue
        if s['sig'] in (9, 15) and s['sender'] in HARNESS_COMMS and s['sender_pid'] != s['target_pid']:
            run.harness_stops.append(s)     # frostline down / relaunch runner kill: not a crash
            continue
        self_sig = s['sender_pid'] == s['target_pid'] or 'PthreadKill' in ' '.join(s['ustack']) or s['code'] == -6
        if s['sig'] not in (4, 5, 6, 7, 11) or not self_sig:
            continue
        if s['sender'] == 'darlingserver' and any(x is not s and x['target_pid'] == s['target_pid'] and x['sig'] == s['sig']
                                                  and x['sender_pid'] == x['target_pid'] for x in sevs):
            continue          # pthread_kill(self) relayed by darlingserver; the target's own re-raise carries the stack
        tgt_tag = run.pid_tags.get(str(s['target_pid']))
        if tgt_tag and tgt_tag != 'app':
            casc_t = root_fault_t if root_fault_t is not None else root_t
            if casc_t is not None and t is not None and t >= casc_t - 2:
                run.add('signal:cascade:%s:%s' % (name, tgt_tag), 'fault', 'Cascade: %s in %s after the app died' % (
                    name, tgt_tag), 'harness', 2, t, 'signal-trace', s['src'], None,
                    nxt='consequence: daemons/providers abort when the app or darlingserver goes away')
                continue
        us = []
        for fr in s['ustack'][:16]:
            m = re.match(r'(?:0x)?([0-9a-f]{6,})$', fr.split()[0]) if fr else None
            if m and (fr.startswith('0x') or len(fr.split()) == 1):
                us.append(fmt_frame(symbolize(run, int(m.group(1), 16))) if tgt_tag in (None, 'app') else fr)
            else:
                us.append(fr)
        sid = None
        for fr in us:
            mm = re.match(r'(\S+?)\+0x([0-9a-f]+)', fr)
            if mm and (mm.group(1), int(mm.group(2), 16)) in KNOWN_SITES:
                sid = KNOWN_SITES[(mm.group(1), int(mm.group(2), 16))][1]
        if not sid:
            sid = next((sd for rx, sd in SIG_BY_SYMBOL if rx.search(' '.join(us))), None)
        prior = [x for x in sevs if x is not s and x.get('t') is not None and t is not None and x['t'] <= t and
                 (x.get('server_kill') or (x['sig'] == 9 and x['code'] == -2)) and t - x['t'] < 15]
        top = next((u for u in us if '+0x' in u and not re.match(r'(libsystem_kernel|libsystem_c|libsystem_pthread|'
                                                                   r'libdyld|dyld_sim)', u)), us[0] if us else '?')
        if prior:
            run.add('signal:cascade:%s:%s' % (name, s['target']), 'fault',
                    'Cascade: %s in %s after %s' % (name, s['target'], 'the watchdog kill' if prior[0]['sig'] == 9 and
                                                     prior[0]['code'] == -2 else 'darlingserver was stopped'),
                    'harness', 2, t, 'signal-trace', s['src'], None, details={'ustack': us[:10]},
                    nxt='consequence: Darwin libraries abort when darlingserver goes away; ignore for root cause')
            continue
        f = run.add('signal:%s:%s:%s' % (name, s['target'], top), 'fault', '%s in %s, stack top %s (sender %s, code %d)' % (
            name, s['target'], top, s['sender'], s['code']), SIGNATURES[sid]['owner'] if sid else 'libsystem_kernel', 5,
            t, 'signal-trace', s['src'], None, details={'ustack': us, 'signature': sid},
            nxt=SIGNATURES[sid]['next'] if sid else 'Symbolize the ustack on the lab and classify the abort')
        if sid:
            signature(sid, ['%s to %s at %s, user stack contains %s (%s)' % (name, s['target'], fmt_t(t), next(
                (u for u in us if re.search(r'AttributeGraph|libxpc|libdispatch|abort', u)), top), s['src'])],
                t, 'signal-trace', s['src'])
    ag_oslog(run, signature, root_fault_t)
    # 4. watchdog: DisplayHost provider stage killed by SIGKILL
    for ev in [e for e in run.events if e['kind'] == 'exit']:
        st = ev['status']
        if ev.get('relaunch'):
            continue
        if ev['who'] == 'DisplayHost provider image' and st.get('signal') == 9:
            signature('render-watchdog', ['DisplayHost provider image exited by SIGKILL (%s)' % ev['src']], ev['t'], ev['t_src'], ev['src'])
        if ev['who'] == 'app' and st.get('signal') in (5, 6, 11):
            pass
    for ev in [e for e in run.events if e['kind'] == 'fault-text' and e.get('signature')]:
        signature(ev['signature'], ['text: %s (%s)' % (ev['line'][:160], ev['src'])], ev['t'], None, ev['src'])
    # fold consequences: the app's own exit status is evidence for the root cause, not a separate missing link
    if any(f.sev == 5 for k, f in run.findings.items() if k.startswith(('signature:', 'fault:native'))):
        for k, f in list(run.findings.items()):
            if k.startswith('exit:app:') and f.sev == 5:
                f.sev = 2
                f.next = 'consequence of the root-cause signature above'
                for sf in sigs_found.values():
                    sf.evidence.append('%s (%s)' % (f.title, f.first_src))
    # 4b. canon4.7 abort reasons: attach each to the SIGABRT/fault finding that follows it
    attach_abort_reasons(run, sigs_found)
    # 5. thread dumps (lab 2 stall3, canon4.7 stall snapshots) and darlingserver microthread snapshots
    summarize_ds_snapshots(run)
    summarize_stallsnaps(run, signature)
    summarize_threads(run, signature)
    # 6. hangs: plans, frames, startup stall
    analyze_plans(run, signature)
    analyze_frames(run, signature)
    analyze_startup(run, signature)
    # 7. resources and perf
    analyze_resources(run)
    analyze_perf(run)
    report_generations(run, gens)
    return sigs_found


HARNESS_COMMS = ('python3', 'python', 'sudo', 'bash', 'sh', 'pkill', 'kill', 'timeout', 'frostline')


def src_line(src):
    """'path:lineno' -> (path, lineno) or (src, None)."""
    if not src or ':' not in src:
        return src, None
    p, _, n = src.rpartition(':')
    return (p, int(n)) if n.isdigit() else (src, None)


def analyze_generations(run):
    """canon4.6 `frostline relaunch` (provider P70): run.py writes `frostline-relaunch generation=N request=R` into the
    app stderr when generation N starts; generation N-1 ended because the runner SIGKILLed the app for request R
    (auto-retry = the previous generation died on its own). result.json launch.generations names killed_app_pid.
    Marks the app/DisplayHost exits of a requested relaunch so they are not reported as crashes or watchdog kills."""
    marks = sorted(run.gen_markers, key=lambda m: (m['rel'], m['lineno']))
    killed = {str(g['killed_app_pid']) for g in run.generations if g.get('killed_app_pid')}
    if not marks and not killed:
        return []
    gens = [{'generation': 1, 'rel': marks[0]['rel'] if marks else None, 'start_line': 0, 't': None, 'request': None}]
    for m in marks:
        gens.append({'generation': m['generation'], 'rel': m['rel'], 'start_line': m['lineno'], 't': m['t'],
                     'request': m['request']})
    for i, g in enumerate(gens):
        nxt = gens[i + 1] if i + 1 < len(gens) else None
        g['end_line'] = nxt['start_line'] if nxt else None
        g['ended_by'] = (('relaunch request %s' % nxt['request']) if nxt and nxt['request'] != 'auto-retry' else
                         'died on its own (runner auto-retry)' if nxt else 'end of run')
        g['requested_kill'] = bool(nxt and nxt['request'] != 'auto-retry')
    by_gen = {g['generation']: g for g in gens}
    for r in run.generations:
        g = by_gen.get(r.get('generation'))
        if g is None and r.get('generation'):
            g = by_gen[r['generation']] = {'generation': r['generation'], 'rel': None, 'start_line': None,
                                           'end_line': None, 't': None, 'request': None, 'ended_by': '?',
                                           'requested_kill': bool(r.get('killed_app_pid'))}
            gens.append(g)
        if g is not None:
            g.update({k: r.get(k) for k in ('killed_app_pid', 'seconds', 'start_hang_killed', 'auto_retry',
                                            'unrequested_exit', 'exit') if r.get(k) is not None})
            if r.get('killed_app_pid'):
                g['requested_kill'] = True
    run.relaunch_gens = gens
    nkill = 0
    for ev in run.events:
        if ev['kind'] not in ('exit', 'exit-trace'):
            continue
        g = generation_of(run, gens, ev, as_dict=True)
        sig9 = (ev['status'].get('signal') == 9) or (ev['kind'] == 'exit' and ev['status'].get('exit') == 137) or \
            (ev['kind'] == 'exit-trace' and ev['status'].get('raw') == 137)
        if not sig9:
            continue
        if (ev['kind'] == 'exit' and ev['who'] == 'app' and str(ev.get('pid')) in killed) or (g and g.get('requested_kill')):
            ev['relaunch'] = g['generation'] if g else True
            if ev['kind'] == 'exit' and ev['who'] == 'app' and ev['status'].get('signal') == 9:
                nkill += 1
            key = 'exit:%s:%s' % (ev.get('who'), ev['status'].get('signame'))
            f = run.findings.get(key)
            if f is not None and ev['kind'] == 'exit':
                f.count -= 1
                if f.count <= 0:
                    del run.findings[key]
    if nkill:
        run.add('relaunch:requested-kill', 'hang', 'App SIGKILLed on purpose by %d requested relaunch(es) (frostline '
                'relaunch, P70): not crashes' % nkill, 'harness', 1, None, None, None, None, inc=nkill,
                details={'generations': len(gens), 'requests': [g['request'] for g in gens if g.get('request')][:20]},
                nxt='expected: the runner kills the app for each relaunch request')
    for g in gens:
        if g.get('start_hang_killed'):
            run.add('relaunch:start-hang', 'hang', 'Relaunched DisplayHost hung before spawning the app (generation %d; '
                    'runner killed it after 45 s)' % g['generation'], 'DisplayHost', 4, g.get('t'), 'stderr-marker', None,
                    None, details={'generations': [g['generation']]},
                    nxt='Snapshot DisplayHost threads at +45 s of a generation without frames/client-pid.txt')
    return gens


def generation_of(run, gens, ev, as_dict=False):
    if not gens:
        return None
    p, n = src_line(ev.get('src'))
    cand = None
    if n is not None:
        for g in gens:
            if g.get('rel') and p == g['rel'] and g['start_line'] is not None and n >= g['start_line'] and \
                    (g['end_line'] is None or n < g['end_line']):
                cand = g
    if cand is None and ev.get('t') is not None:
        for g in gens:
            if g.get('t') is None and g['generation'] == 1:
                cand = g
            elif g.get('t') is not None and ev['t'] >= g['t']:
                cand = g
    if as_dict:
        return cand
    return cand['generation'] if cand else None


def report_generations(run, gens):
    if not gens:
        return
    out = []
    for g in sorted(gens, key=lambda x: x['generation']):
        faults = [f for k, f in run.findings.items() if k.startswith(('fault:native', 'fault:abort')) and
                  f.details.get('generation') == g['generation'] and f.sev >= 4]
        rec = run.relaunch_records.get(g['generation'], {})
        row = {'generation': g['generation'], 'start_s': None if g.get('t') is None else round(g['t'], 1),
               'ended_by': g.get('ended_by'), 'requested_kill': g.get('requested_kill'),
               'killed_app_pid': g.get('killed_app_pid'), 'seconds': g.get('seconds'),
               'time_to_home_s': rec.get('relaunch_s'), 'relaunch_ok': rec.get('ok'),
               'faults': [f.title for f in faults][:3]}
        if g.get('start_hang_killed'):
            row['ended_by'] = 'DisplayHost start hang (runner kill)'
        if faults:
            row['outcome'] = 'crashed: %s' % faults[0].title
        elif g.get('requested_kill'):
            row['outcome'] = 'ok: ended by a requested relaunch'
        else:
            row['outcome'] = g.get('ended_by') or '?'
        out.append(row)
    run.perf['generations'] = out


def _after(a, b, slack=1.0):
    """Is event b at/after event a? By time when both have one, else by (file, line) order."""
    if a.get('t') is not None and b.get('t') is not None:
        return b['t'] >= a['t'] - slack
    pa, na = a.get('order') or src_line(a.get('src'))
    pb, nb = b.get('order') or src_line(b.get('src'))
    return pa == pb and na is not None and nb is not None and nb >= na


def ag_oslog(run, signature, root_fault_t):
    """canon4.7: an os_log error/fault from AttributeGraph followed by a SIGABRT (signal trace, abort(), abort reason or
    the app exiting by SIGABRT) names the AttributeGraph precondition and quotes its text."""
    ag = [o for o in run.oslog if o['cls'] == 'attributegraph']
    if not ag:
        return
    aborts = []
    for s in run.signal_events:
        if s['sig'] == 6 and run.pid_tags.get(str(s['target_pid']), 'app') == 'app':
            aborts.append({'t': s.get('t'), 'src': s['src'], 'what': 'SIGABRT to %s (signal trace)' % s['target']})
    for ab in run.aborts:
        aborts.append({'t': ab['t'], 'src': ab['src'], 'order': ab['order'], 'what': 'abort() from %s' % ab['caller']})
    for ev in run.events:
        if ev['kind'] == 'exit' and ev['who'] == 'app' and ev['status'].get('signal') == 6:
            aborts.append({'t': ev['t'], 'src': ev['src'], 'what': 'app exited by SIGABRT'})
    for fl in run.faults:
        if fl['signal'] == 6:
            aborts.append({'t': fl['t'], 'src': fl['src'], 'what': 'native fault SIGABRT'})
    for o in ag:
        nxt = [a for a in aborts if _after(o, a)]
        if not nxt:
            continue
        a = min(nxt, key=lambda x: (x['t'] is None, x['t'] or 0))
        f = signature('attributegraph-precondition',
                      ['os_log %s from %s: "%s" (%s)' % (o['type'], o['image'], o['msg'][:200], o['src']),
                       'followed by %s at %s (%s)' % (a['what'], fmt_t(a['t']), a['src'])],
                      a['t'] if a['t'] is not None else o['t'], 'oslog+abort', o['src'],
                      extra={'precondition_text': o['msg'][:400]})
        f.details['precondition_text'] = o['msg'][:400]
        return


def attach_abort_reasons(run, sigs_found):
    if not run.abort_reasons:
        return
    terminal = [f for k, f in run.findings.items() if (k.startswith(('fault:native', 'fault:abort', 'signal:SIGABRT',
                                                                       'exit:app:SIGABRT', 'signal:SIGTRAP'))
                                                        and f.sev >= 4) or (k.startswith('exit:app:') and 'SIGABRT' in k)]
    for ar in run.abort_reasons:
        desc = '%s %s code=%s flags=%s: "%s"' % (ar['kind'], ar['ns_name'], ar['code'], ar['flags'], ar['reason'][:200])
        cands = []
        for f in terminal:
            fe = {'t': f.first_t, 'src': f.first_src}
            if _after(ar, fe, slack=0.5):
                cands.append(f)
        tgt = min(cands, key=lambda f: (f.first_t is None, f.first_t or 0)) if cands else None
        run.add('fault:abort-reason:%s:%s' % (ar['ns_name'], ar['code']), 'fault',
                'Abort reason (%s): %s' % (ar['ns_name'], ar['reason'][:110]), 'libsystem_kernel', 2 if tgt else 4,
                ar['t'], ar['t_src'], ar['src'], ar['line'],
                details={'kind': ar['kind'], 'pid': ar['pid'], 'namespace': ar['ns_name'], 'code': ar['code'],
                         'flags': ar['flags'], 'reason': ar['reason'][:400],
                         'attached_to': tgt.key if tgt else None},
                nxt='attached to the fault that follows it' if tgt else 'no SIGABRT/fault followed in the logs')
        if tgt is not None:
            tgt.details.setdefault('abort_reason', desc)
            tgt.evidence.append('abort reason: ' + desc)
            for sf in sigs_found.values():
                if sf.first_src == tgt.first_src or (sf.first_t is not None and tgt.first_t is not None and
                                                     abs(sf.first_t - tgt.first_t) < 1.0):
                    if ('abort reason: ' + desc) not in sf.evidence:
                        sf.evidence.append('abort reason: ' + desc)


def summarize_ds_snapshots(run):
    """darlingserver snapshot-begin/thread/end: per snapshot, how many microthreads are suspended and what they wait on."""
    for sn in run.ds_snapshots:
        rows = sn['rows']
        susp = sum(1 for r in rows if r['suspended'])
        running = sum(1 for r in rows if r['running'])
        dead = sum(1 for r in rows if r['dead'] or r['terminating'])
        active = collections.Counter(r['active'] for r in rows if r['active'] != '-')
        pending = collections.Counter(r['pending'] for r in rows if r['pending'] != '-')
        per_pid = collections.Counter('%s(%s)' % (run.pid_tags.get(r['pid'], 'pid'), r['pid']) for r in rows)
        defer = sum(1 for r in rows if r['defer_s2c'])
        pint = sum(r['pending_interrupts'] for r in rows)
        sn['summary'] = {'threads': len(rows), 'threads_header': sn['threads'], 'suspended': susp, 'running': running, 'dead_or_terminating': dead,
                         'active_calls': dict(active.most_common(8)), 'pending_calls': dict(pending.most_common(8)),
                         'per_process': dict(per_pid.most_common(8)), 'defer_s2c': defer, 'pending_interrupts': pint}
        busy = bool(active or pending)
        run.add('hang:ds-snapshot:%s' % sn['n'], 'hang', 'darlingserver microthread snapshot %s at %s: %d threads, %d '
                'suspended, %d with an active call, %d pending%s' % (
                    sn['n'], fmt_t(sn['t']), len(rows), susp, sum(active.values()), sum(pending.values()),
                    '' if busy else ' (server idle)'), 'darlingserver', 1, sn['t'], 'mono_us+clock-pair', sn['src'], None,
                details=dict(sn['summary'], generation=sn.get('generation')),
                nxt='Match DisplayHost/app threads blocked in recvmsg against these calls: a waiter with no active '
                    'server call is a lost reply')


def summarize_stallsnaps(run, signature):
    for ss in run.stallsnaps:
        roles = ', '.join('%s %s (%s threads%s)' % (p['role'], p['pid'], p.get('threads'), ': ' + ','.join(
            '%s%s' % (k, v) for k, v in (p.get('states') or {}).items()) if p.get('states') else '')
            for p in ss['processes'])
        trig = ss.get('trigger') or '?'
        stall = trig not in ('manual', None, '?')
        missing = [r for r in ('app', 'DisplayHost', 'darlingserver') if r not in {p['role'] for p in ss['processes']}]
        run.add('hang:stallsnap:%s-%s' % (ss.get('n'), trig), 'hang', 'Stall snapshot %s (%s) at %s: %s' % (
            ss.get('n'), trig, fmt_t(ss['t']), roles or 'no processes'), 'harness', 3 if stall else 1, ss['t'],
            'stallsnap wall', ss['src'], None,
            details={'trigger': trig, 'detail': ss.get('detail'), 'processes': ss['processes'],
                     'missing_roles': missing, 'darlingserver_microthreads': ss.get('ds_microthreads')},
            nxt=('the snapshot did not capture %s' % ', '.join(missing)) if missing else
                'see the thread-dump summary for this snapshot')


def summarize_threads(run, signature):
    snaps = {('%s-%s' % (ss.get('n'), ss.get('trigger'))): ss for ss in run.stallsnaps}
    stall_sig = any(k.startswith(('signature:startup-stall', 'signature:input-stall', 'signature:render-watchdog'))
                    for k in run.findings)
    by_snap = collections.defaultdict(list)
    for td in run.thread_dumps:
        if td.get('snapshot'):
            by_snap[td['snapshot']].append(td)
    for sid_, tds in by_snap.items():
        ss = snaps.get(sid_) or {}
        trig = ss.get('trigger') or sid_.split('-', 1)[-1]
        rows = [r for td in tds for r in td['rows']]
        dh_recv = [r for r in rows if r['proc'] == 'DisplayHost' and r['sys'] == 212]
        ds_rows = [r for r in rows if r['proc'] == 'darlingserver']
        ds_idle = bool(ds_rows) and all(r['state'] != 'R' for r in ds_rows)
        dss = [sn for sn in run.ds_snapshots if sn.get('t') is not None and ss.get('t') is not None and
               abs(sn['t'] - ss['t']) < 15]
        if dss:
            ds_idle = ds_idle and not dss[0]['summary']['active_calls']
        if dh_recv and ds_idle and (trig != 'manual' or stall_sig):
            ev = ['stall snapshot %s (%s): %d DisplayHost thread(s) in recvmsg (%s) while darlingserver is idle (%s)' % (
                sid_, trig, len(dh_recv), ', '.join('%s %s' % (r['tid'], r['name']) for r in dh_recv[:4]),
                ', '.join('%s %s/%s' % (r['name'], r['state'], r['wchan']) for r in ds_rows[:3]))]
            if dss:
                ev.append('darlingserver snapshot %s: %d microthreads, active calls %s' % (
                    dss[0]['n'], dss[0]['summary']['threads'], dss[0]['summary']['active_calls'] or 'none'))
            signature('lost-rpc-reply', ev, ss.get('t'), 'stallsnap wall', tds[0]['src'])
        for td in tds:
            td['trigger'] = trig
    for td in run.thread_dumps:
        if 'rows' in td:
            groups = collections.Counter()
            notable = []
            for r in td['rows']:
                sysname = LINUX_SYSCALLS_ARM64.get(r['sys'], 'sys%d' % r['sys'])
                groups[(r['proc'], r['state'], r['wchan'], sysname)] += 1
                if r['name'].startswith('com.apple.corea') and r['sys'] == 212:
                    notable.append('%s %s thread %s (%s) blocked in recvmsg (a darlingserver RPC/mach_msg)' % (
                        r['proc'], r['tid'], r['name'], r['wchan']))
            summ = ['%s %s x%d %s/%s' % (p, st, n, w, sc) for (p, st, w, sc), n in groups.most_common(8)]
            # a manual stall snapshot of a healthy run also shows idle threads in recvmsg: evidence only at a stall
            at_stall = td.get('trigger', 'stall') != 'manual'
            label = 'Thread dump at stall' if at_stall else 'Thread dump (manual snapshot)'
            run.add('hang:thread-dump:%s' % td['src'], 'hang', '%s (%s)' % (label, os.path.basename(td['src'])),
                    'darlingserver' if (notable and at_stall) else 'harness', 4 if (notable and at_stall) else
                    (2 if at_stall else 1), None, None, td['src'], None,
                    details={'summary': summ, 'notable': notable[:6], 'trigger': td.get('trigger')},
                    nxt='CA render-server thread waiting in recvmsg = stranded darlingserver receive' if notable else '')
            # canon4.7 stallsnap triggers (plan/text timeout, no first UI, relaunch without app): a CA render-server thread
            # idling in recvmsg is also its normal state, so it names the watchdog only with a provider SIGKILL to back it
            # (c4.7-rk2: a text-timeout snapshot of a responsive app). Legacy dumps (lab 2 stall3) keep the old rule.
            corroborated = td.get('trigger') in (None, 'stall') or any(
                e['kind'] == 'exit' and e.get('who') == 'DisplayHost provider image' and (e.get('status') or {}).get('signal') == 9
                and not e.get('relaunch') for e in run.events)
            if notable and at_stall and corroborated:
                signature('render-watchdog', notable[:2], measured=True)
        if 'stacks' in td:
            tops = collections.Counter(' <- '.join(s['frames'][:3]) for s in td['stacks'])
            run.add('hang:stacks:%s' % td['src'], 'hang', 'Stack walk at stall (%s, %d threads)' % (
                os.path.basename(td['src']), len(td['stacks'])), 'harness', 1, None, None, td['src'], None,
                details={'top_frames': ['%dx %s' % (n, k) for k, n in tops.most_common(6)]})


def analyze_plans(run, signature):
    if run.mono_offset is not None and run.t0_wall:
        for p in run.plans.values():
            if p.get('mono'):
                t = run.t_of_wall(p['mono'] + run.mono_offset)
                p['sent'] = t
                p.pop('clock', None)
                if 'timeout' in p:
                    p['timeout'] = t
                if 'done' in p:
                    p['done'] = t
    for p in run.plans.values():
        if p.get('sent') is not None and p.get('clock') != 'mono':
            run.inputs.append((p['sent'], p.get('label')))
    timeouts = [(k, p) for k, p in run.plans.items() if p.get('timeout') is not None or ('sent' in p and 'done' not in p)]
    if not run.plans:
        return
    total = len(run.plans)
    if timeouts:
        timed = [kp for kp in timeouts if kp[1].get('clock') != 'mono' and kp[1].get('sent') is not None]
        first = min(timed, key=lambda kp: kp[1]['sent']) if timed else timeouts[0]
        ft = first[1].get('sent') if first[1].get('clock') != 'mono' else None
        lab = first[1].get('label') or 'plan %s' % first[0][1]
        f = run.add('hang:plan-timeouts', 'hang', 'Injected input plans without completion: %d of %d' % (len(timeouts), total),
                    'FrontBoard host', 4, ft, 'driver-clock', first[1].get('src'), None, inc=len(timeouts),
                    details={'first_label': lab, 'labels': [p.get('label') for _, p in timeouts][:12]})
        roots = [f for k, f in run.findings.items() if k.startswith('signature:') and f.sev == 5 and f.first_t is not None]
        wd = min(roots, key=lambda f: f.first_t) if roots else None
        if wd and ft is not None and ft >= wd.first_t - 1:
            ok_before = [p for p in run.plans.values() if p.get('done') is not None and p['done'] < wd.first_t]
            last_ok = max(ok_before, key=lambda p: p['done']) if ok_before else None
            f.sev = 2
            f.title += ' (all after the %s)' % ('watchdog kill' if 'watchdog' in wd.key else 'crash')
            f.next = 'consequence of the root-cause signature; look at the input just before it'
            wd.evidence.append('input plans time out only after this event (first %s at %s); last acknowledged plan before it: '
                               '%s at %s' % (lab, fmt_t(ft), last_ok.get('label') if last_ok else '-',
                                             fmt_t(last_ok['done']) if last_ok else '-'))
            return
        signature('input-stall', ['%d of %d plans timed out or never completed (first: %s at %s)' % (
            len(timeouts), total, lab, fmt_t(ft))], ft, 'driver-clock')


def analyze_frames(run, signature):
    lab2 = run.perf.pop('_lab2_static', None)
    if lab2:
        worst = max(lab2, key=lambda x: x[1] or 0)
        if worst[1] and worst[1] > 60 and worst[0] is not None:
            a, b = worst[0] - worst[1], worst[0]
            inp = [x for x in run.inputs if a + 1 < x[0] < b - 5]
            last_in = max((x for x in run.inputs if x[0] <= a + 1), default=None)
            if inp:
                run.add('hang:frame-static', 'hang', 'Framebuffer unchanged for %.0f s despite %d injected inputs' % (
                    worst[1], len(inp)), 'DisplayHost', 4, a, 'driver-clock', 'samples', None, details={'max_static_s': worst[1]})
                signature('frame-freeze', ['frames static %.0f s from t=%.0f s with %d inputs in the window (lab 2 sampler)'
                                           % (worst[1], a, len(inp))], a, 'driver-clock')
            else:
                run.add('hang:frame-idle', 'hang', 'No frame change for %.0f s after the last input (idle session, not a freeze)'
                        % worst[1], 'harness', 1, a, 'driver-clock', 'samples', None,
                        details={'max_static_s': worst[1], 'last_input': last_in[1] if last_in else None},
                        nxt='no input was sent in this window; a render request in it would arm the watchdog')
    if not run.frames:
        return
    fr = sorted((t, c) for t, c in run.frames if t is not None)
    changes = [t for t, c in fr if c]
    if len(changes) < 2:
        return
    gaps = [(b - a, a) for a, b in zip(changes, changes[1:])]
    end = max(run.end_t or 0, fr[-1][0])
    tail = end - changes[-1]
    run.perf['max_static_gap_s'] = round(max(g for g, _ in gaps), 1)
    run.perf['final_static_s'] = round(tail, 1)


def analyze_startup(run, signature):
    tl = run.timeline
    end = tl.get('end') or {}
    if any(k.startswith('fault:native:') and f.sev == 5 for k, f in run.findings.items()) or any(
            k.startswith('signature:') and f.sev == 5 for k, f in run.findings.items()):
        if 'first_ui_t' not in tl:
            run.add('hang:no-first-ui-after-crash', 'hang', 'No first UI: the app crashed before its first frame', 'harness', 1,
                    None, None, None, None, nxt='see the crash signature')
        return
    no_ui_driver = any(e['kind'] == 'no-first-ui' for e in run.events)
    no_ui_tl = end and end.get('ui_hash') is None and 'first_ui_t' not in tl
    if not (no_ui_driver or no_ui_tl):
        return
    ev = []
    if no_ui_tl:
        ev.append('monitor ended (%s at %.0f s) with no first UI frame; JS evaluation %s' % (
            end.get('reason'), end.get('t', 0), 'seen' if end.get('eval_seen') or 'eval_t' in tl else 'never seen'))
    if no_ui_driver:
        ev.append('driver: FIRST_UI None')
    # idle check: CPU of every process over the last 120 s of the run
    idle = []
    for (comm, pid), rows in run.cpu.items():
        if len(rows) < 3:
            continue
        last = rows[-1][0]
        win = [r for r in rows if r[0] >= last - 120]
        busy = sum(r[1] for r in win)
        idle.append((comm, pid, round(busy, 2), win[-1][2] if win else None))
    if idle:
        ev.append('CPU in the last 120 s: ' + ', '.join('%s/%s %.2f s (%s)' % x for x in idle[:6]))
    sclk = run.byte_clocks.get('app-stderr')
    if sclk:
        ev.append('app stderr stopped growing at t=%.0f s (%d bytes)' % (sclk[-1][1], sclk[-1][0]))
    f = signature('startup-stall', ev, sclk[-1][1] if sclk else None, 'app-stderr-size-sampler' if sclk else None)
    f.measured = True


def series_stats(pts, warm=60.0, after=None):
    pts = [(t, v) for t, v in pts if t is not None and isinstance(v, (int, float))]
    if len(pts) < 3:
        return None
    pts.sort()
    t0 = pts[0][0]
    w = [(t, v) for t, v in pts if (t >= after if after is not None else t - t0 >= warm)] or pts
    n = len(w)
    st = {'first': pts[0][1], 'last': pts[-1][1], 'max': max(v for _, v in pts), 'min': min(v for _, v in pts),
          'samples': len(pts), 'span_s': round(pts[-1][0] - t0, 1)}
    if n >= 3 and w[-1][0] - w[0][0] > 60:
        mt = sum(t for t, _ in w) / n
        mv = sum(v for _, v in w) / n
        den = sum((t - mt) ** 2 for t, _ in w)
        st['slope_per_h'] = round(sum((t - mt) * (v - mv) for t, v in w) / den * 3600, 1) if den else 0.0
    return st


GROWTH_THRESH = {'fds': 60, 'threads': 40, 'vmrss_kb': 600 * 1024, 'rss_mb': 600, 'maps': 3000, 'epoll_fds': 40,
                 'memfd': 60, 'pids': 60, 'vmsize_kb': 3 * 1024 * 1024}


def analyze_resources(run):
    out = {}
    off = (run.launch_wall - run.t0_wall) if (run.launch_wall and run.t0_wall) else 1.0
    home = run.perf.get('time_to_home_s') or run.perf.get('time_to_first_ui_s')
    after = off + home if home else None
    for (proc, met), pts in sorted(run.series.items()):
        st = series_stats(pts, after=after)
        if not st:
            continue
        lim = run.limits.get((proc, met))
        if lim:
            st['limit'] = lim
        out['%s.%s' % (proc, met)] = st
        thr = GROWTH_THRESH.get(met)
        if met == 'vmsize_kb':
            thr = None
        if after is not None:
            st['window'] = 'after home (t >= %.0f s)' % after
        if thr and st.get('slope_per_h', 0) > thr and st['span_s'] > 300 and st['max'] > st['first'] * 1.25:
            long_window = st['span_s'] - (after or 0) >= 900
            owner = 'darlingserver' if proc == 'darlingserver' else ('DisplayHost' if proc == 'DisplayHost' else
                                                                       ('app' if met in ('rss_mb', 'vmrss_kb') else 'libsystem_kernel'))
            if proc == 'unit':
                owner = 'harness'
            run.add('resource:growth:%s:%s' % (proc, met), 'resource', '%s %s growing %+.0f/h after home (%s -> %s over %.0f s)%s' % (
                proc, met, st['slope_per_h'], st['first'], st['last'], st['span_s'],
                '' if long_window else '; short window'), owner, 3 if long_window else 1, None, 'sampler', None,
                None, details=st, measured=True,
                nxt='Leak hunt: diff fd kinds / thread origins between two samples (lab 3 fd-census, threadorigin.bt)')
        if lim and st['max'] >= 0.85 * lim:
            run.add('resource:limit:%s:%s' % (proc, met), 'resource', '%s %s reached %d of limit %d' % (proc, met, st['max'], lim),
                    'darlingserver' if proc == 'darlingserver' else 'harness', 4, None, 'sampler', None, None, details=st,
                    nxt='EMFILE/EAGAIN follows at the limit; raise it or fix the leak')
    run.perf['_resources'] = out


def analyze_perf(run):
    p = run.perf
    tl = run.timeline
    off = (run.launch_wall - run.t0_wall) if (run.launch_wall and run.t0_wall) else None
    if 'time_to_first_ui_s' not in p and 'first_ui_t' in tl and off is not None:
        p['time_to_first_ui_s'] = round(tl['first_ui_t'] - off, 1)
        p['time_to_first_ui_s_src'] = 'timeline first-ui-frame'
    if 'eval_t' in tl and off is not None:
        p['time_to_js_eval_s'] = round(tl['eval_t'] - off, 1)
    ch = sorted(t for t, c in run.frames if c and t is not None)
    if len(ch) >= 2:
        span = ch[-1] - ch[0]
        p['changed_frames'] = len(ch)
        p['changed_frames_per_s'] = round(len(ch) / span, 2) if span > 0 else None
        per_s = collections.Counter(int(t) for t in ch)
        p['changed_frames_peak_per_s'] = max(per_s.values())
        p['frame_sampler'] = sorted(run.frame_sources)
    if run.summary_metrics.get('main_thread_busy_pct'):
        p['main_thread_busy_pct_after_home_median'] = run.summary_metrics['main_thread_busy_pct'].get('after_home_median')


LIVE_APP_GONE = None   # set by `frostline doctor` for the live session's own run only (a pulled copy has no live process)


# DJ trace audit 2026-11-18 (section 4 row 6): right after five `up` calls failed with launch-failed, `doctor` answered ok,
# outcome "alive at end of logs", findings 0: the device never started, so no log held a fault. The run's own session
# record (the run's own copy in the core's store) says the launch failed and why; doctor reads it, and compares the launch with the last one on
# this box that reached its first UI (the agent found "180 minutes fails, 60 works" by hand in 5.25 minutes).
LAUNCH_KEYS = (('minutes', lambda s: (round(s['app_seconds'] / 60) if s.get('app_seconds') else None)),
               ('variant', lambda s: s.get('variant') or ''),
               ('time_scale', lambda s: s.get('time_scale') or 1),
               ('timezone', lambda s: s.get('timezone') or s.get('tz')),
               ('app', lambda s: (s.get('app') or {}).get('bundle_id')))
LAUNCH_FLAG = {'minutes': '--minutes %s', 'variant': '--variant %s', 'time_scale': '--time-scale %s', 'timezone': '--timezone %s'}


def _session_of(run_dir):
    """the run's session record: its own copy in the core's store, else the session.json a pulled copy of the run brings (a report
    bundle's); a live run's folder holds none"""
    import frostline_sessions as SS

    name = os.path.basename(os.path.abspath(run_dir).rstrip('/'))
    s = SS.run_session(name)
    if s and os.path.basename(str(s.get('run') or '').rstrip('/')) == name:   # the copy of this run, not of one named alike
        return s
    try:
        with open(os.path.join(run_dir, 'session.json')) as f:
            s = json.load(f)
        return s if isinstance(s, dict) else None
    except (OSError, ValueError):
        return None


def session_failed(s):
    """the launch failure a session record holds: its reason, or None when the launch reached a UI (or is still booting)"""
    if not s:
        return None
    if s.get('ui') is False:
        return s.get('reason_ui') or ('app exited before first UI' if s.get('app_exited_before_ui') else 'no first UI')
    if s.get('state') == 'failed' or s.get('failure_kind'):
        return s.get('reason') or 'the launch failed with no reason recorded'
    return None


def launch_params(s):
    return {k: fn(s) for k, fn in LAUNCH_KEYS}


def last_good_launch(run_dir, me, limit=60):
    """the newest other run beside RUN whose launch reached its first UI: (name, session), same app first; else (None, None)"""
    import frostline_sessions as SS

    here = os.path.basename(os.path.abspath(run_dir).rstrip('/'))
    rows = []
    for n, s in [r for r in SS.recent_runs(limit + 1) if r[0] != here][:limit]:
        if not s or session_failed(s) or not s.get('ready_at') or s.get('ui') is False:
            continue
        if s.get('recipe_sha256') and me.get('recipe_sha256') and s['recipe_sha256'] != me['recipe_sha256']:
            continue   # another kit: its launches say nothing about this one
        rows.append((n, s))
    same = [r for r in rows if launch_params(r[1])['app'] == launch_params(me)['app']]
    return (same or rows or [(None, None)])[0]


def launch_compare(run_dir, me):
    """-> {good_run, differs: {key: [failed, good]}, sentence, try} against the last good launch, or None"""
    name, good = last_good_launch(run_dir, me)
    if not good:
        return None
    a, b = launch_params(me), launch_params(good)
    differs = {k: [a[k], b[k]] for k in a if a[k] != b[k]}
    out = {'good_run': name, 'differs': differs}
    if not differs:
        out['sentence'] = 'the last launch that reached its first UI (%s) used the same settings: this is not a setting' % name
        return out
    parts = ['%s %s (ok at %s)' % (k, v[0] if v[0] not in (None, '') else 'not set', v[1] if v[1] not in (None, '') else 'not set')
             for k, v in differs.items()]
    out['sentence'] = 'failed with %s; the last launch that reached its first UI is %s. %s' % (
        ', '.join(parts), name, 'One difference: change that first.' if len(differs) == 1 else
        '%d differences: change one at a time, the cheapest first.' % len(differs))
    flags = [LAUNCH_FLAG[k] % v[1] for k, v in differs.items() if k in LAUNCH_FLAG and v[1] not in (None, '')]
    if flags:
        out['try'] = 'frostline down; frostline up NAME ' + ' '.join(flags[:1 if len(differs) > 1 else None]) + \
            '   (the value of the launch that worked)'
    return out


def launch_failure(run):
    """a failed launch as the run's first finding and its outcome"""
    me = _session_of(run.root)
    why = session_failed(me)
    if not why:
        return
    try:   # device proof 2026-11-18: doctor repeated "see /var/lib/frostline/arm-dnssd/runs/.../stderr.log", which a member cannot open
        import frostline_errors as _ERR
        why, hidden = _ERR.caller_readable(why)
    except Exception:   # noqa: BLE001 - a pulled copy without the module keeps the text
        hidden = []
    run.launch_failed = why
    f = Finding('launch:failed', 'signature', 'the launch failed: %s' % why[:300], 'frostline', 5)
    f.count, f.first_src = 1, 'session.json'
    f.examples = [why[:900]]
    f.details = {'launch': launch_params(me), **({'admin_only': hidden} if hidden else {'runner_error': me.get('runner_error')})}
    steps = []
    if me.get('failure_kind'):
        f.details['failure_kind'] = me['failure_kind']
        if me.get('failure_next'):
            steps.append(me['failure_next'])
    try:
        cmp_ = None if me.get("failure_kind") else launch_compare(run.root, me)
    except Exception as e:   # noqa: BLE001 - the comparison is a convenience
        cmp_ = None
        run.notes.append('launch comparison failed: %s: %s' % (type(e).__name__, e))
    if cmp_:
        f.details['compared'] = cmp_
        f.evidence.append(cmp_['sentence'])
        if cmp_.get('try'):
            steps.append(cmp_['try'])
    kept = sorted(n[:-len('.stderr')] for n in (os.listdir(os.path.join(run.root, 'frames-logs'))
                                                 if os.path.isdir(os.path.join(run.root, 'frames-logs')) else []) if n.endswith('.stderr'))
    if kept:
        f.details['service_logs'] = kept
        steps.append('frostline logs --run %s --service %s   (that helper\'s own log)' % (run.label, kept[0]))
    if not me.get('failure_kind'):
        steps.append('frostline doctor --bisect   (finds which launch option it is by launching: Settings, the app with default '
                     'options, then one option at a time)')
    steps.append('frostline report --run %s   (a bundle for the administrator)' % run.label)
    f.next = '; '.join(steps)
    run.findings[f.key] = f


def outcome(run):
    if getattr(run, 'launch_failed', None):
        return 'launch failed: %s' % run.launch_failed[:400]
    gens = run.perf.get('generations') or []
    suffix = ''
    if len(gens) > 1:
        suffix = ' [%d relaunch generations; %d ended by a requested relaunch (not crashes)]' % (
            len(gens), sum(1 for g in gens if g.get('requested_kill')))
    return outcome_core(run) + suffix


def outcome_core(run):
    sig = {k.split(':', 1)[1]: f for k, f in run.findings.items() if k.startswith('signature:')}
    for sid in ('libxpc-invalid-recv-port', 'libdispatch-invalid-wlh', 'libdispatch-workloop-return-uaf',
                'attributegraph-precondition', 'simple-abort'):
        if sid in sig:
            return 'crashed: %s%s' % (SIGNATURES[sid]['title'], ' at %.0f s' % sig[sid].first_t if sig[sid].first_t else '')
    if 'render-watchdog' in sig:
        f = sig['render-watchdog']
        return 'killed: DisplayHost render watchdog SIGKILL%s' % (' at %.0f s' % f.first_t if f.first_t else '')
    nat = [f for k, f in run.findings.items() if k.startswith(('fault:native', 'fault:abort')) and f.sev == 5]
    if nat:
        return 'crashed: %s' % min(nat, key=lambda f: (f.first_t is None, f.first_t or 0)).title
    if 'startup-stall' in sig:
        return 'startup stall: no first UI before the bound'
    if any(e['kind'] in ('app-dead', 'app-gone') for e in run.events):
        return 'app died (cause not logged)'
    end = run.timeline.get('end') or {}
    if end:
        return 'ended: %s at %.0f s' % (end.get('reason'), end.get('t', 0))
    stops = [s for s in run.harness_stops if run.pid_tags.get(str(s['target_pid'])) in ('app', 'darlingserver')]
    if stops:
        last = max(stops, key=lambda s: (s.get('t') is not None, s.get('t') or 0))
        return 'ended: stopped by the harness (SIG%s from %s%s)' % (
            {9: 'KILL', 15: 'TERM'}.get(last['sig'], last['sig']), last['sender'],
            ' at %.0f s' % last['t'] if last.get('t') is not None else '')
    if LIVE_APP_GONE:   # DOGFOOD-3 F4: the logs do not say it, the live session does (frostline_runs.app_gone)
        sigs = [e['status'].get('signame') for e in run.events if e.get('kind') == 'exit' and e.get('who') == 'app'
                and isinstance(e.get('status'), dict) and e['status'].get('signame')]
        return 'app gone: %s%s' % (LIVE_APP_GONE.get('what'), ' (terminated by %s)' % sigs[-1] if sigs else '')
    return 'alive at end of logs'


# ---------------------------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------------------------
def analyze(path, extras=(), siblings=True, symbolizer=None, label=None, max_bytes=400 << 20):
    t_start = time.time()
    run = Run(path, label)
    if symbolizer:
        run.symbolizer = symbolizer
    files = discover(run, extras, siblings, max_bytes)
    plan = []
    for p in files:
        name, fn, phase = classify(run, p)
        plan.append((phase, name, p, fn))
    plan.sort(key=lambda x: (x[0], x[1], x[2]))
    used = collections.Counter()
    for phase, name, p, fn in plan:
        if name in ('driver', 'sigtrace', 'generic'):
            try:
                with open(p, 'rb') as fh:
                    h = hashlib.sha1(fh.read(8 << 20)).hexdigest()
            except OSError:
                h = p
            if h in run.seen_hashes:
                continue          # identical copy (e.g. c4.1-4.out == run/driver.log)
            run.seen_hashes.add(h)
        try:
            if fn is None:
                role = {'app-stderr': 'app-stderr', 'app-stdout': 'app-stdout'}.get(name)
                if role is None:
                    role = os.path.basename(p).split('.')[0]
                proc = {'app-stderr': 'app+providers', 'app-stdout': 'app+providers'}.get(name, role)
                if role in ('app-stderr', 'app-stdout') and role not in run.byte_clocks and role + '-lab2' in run.byte_clocks:
                    clk = sorted(run.byte_clocks[role + '-lab2'])
                    run.byte_clocks[role] = clk
                LogParser(run, p, role, proc).parse()
            else:
                fn(run, p)
            used[name] += 1
            run.files.append((os.path.relpath(p, run.root) if p.startswith(run.root) else p, name))
        except Exception as e:
            run.notes.append('%s: parser %s failed: %s: %s' % (p, name, type(e).__name__, e))
    limits = limits_of(run, files)
    correlate(run)
    launch_failure(run)
    res = report_json(run)
    res = dict({'limits_hit': limits}, **res) if limits else res   # first: a bound of ours explains what follows it
    res['parse_s'] = round(time.time() - t_start, 2)
    res['parsers_used'] = dict(used)
    return res


def limits_of(run, files):
    """tooling lane (CENSUS-fixed-limits, "make them loud"): the frostline-limit-hit lines of every log of the run, one
    finding per limit (limit:<name>, severity hang: the app waits on, or lost, what the bound refused), owner and meaning
    from the registry in frostline_runs.py. Returns the entries for the report's first block."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import frostline_runs as FRU
        entries = FRU.limits_hit(FRU.limit_rows(files) + FRU.cgroup_rows_of_files(files))
        for p in files:
            if os.path.basename(str(p)) == 'unit-cgroup.json':
                note = FRU.recorded_cgroup_note(p)
                if note:
                    run.notes.append('unit cgroup: %s' % note)
    except Exception as e:
        run.notes.append('limit lines not read: %s: %s' % (type(e).__name__, e))
        return []
    for e in entries:
        if not e['hit']:
            continue
        t = None
        if e.get('first_t_us') is not None:
            try:
                t = run.t_of_mono_us(e['first_t_us'])[0]
            except Exception:
                t = None
        run.add('limit:%s' % e['name'], 'resource', 'Frostline limit hit: %s (%s at %s of %s, real system: %s)' % (
            e['name'], e['action'], e['value'], e['limit'], e['real'] or 'not stated'), e['owner'], 4, t, 'limit line', e.get('log'),
            FRU.limit_text(e), caller=e.get('proc'), nxt=FRU.LIMIT_NEXT, details={'what': e['what'], 'means': e['means'], 'processes': e['processes']},
            inc=max(1, e['count']))
    return entries


def report_json(run):
    fs = sorted(run.findings.values(), key=lambda f: (-f.sev, rank_tier(f), -f.impact(), f.first_t if f.first_t is not None else 1e9))
    resources = run.perf.pop('_resources', {})
    by_cat = collections.defaultdict(list)
    for f in fs:
        by_cat[f.cat].append(f.key)
    owners = collections.Counter()
    for f in fs:
        if f.cat != 'signature':
            owners[f.owner] += f.impact()
    return {
        'tool': 'frostline-doctor', 'version': VERSION, 'run': run.label, 'root': run.root,
        'generated_utc': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'time_base': {'t0_wall': run.t0_wall, 'launch_wall': run.launch_wall, 'note':
                      't = seconds since the monitor started (timeline monitor-start); launch is ~1-2 s later'},
        'outcome': outcome(run),
        'perf': run.perf,
        'resources': resources,
        'owners_impact': {k: round(v, 1) for k, v in owners.most_common()},
        'findings': [f.to_json() for f in fs],
        'categories': {k: len(v) for k, v in by_cat.items()},
        'bootstrap_services': [{'service': s, 'error': e, 'replies': n} for (s, e), n in run.services.most_common(40)],
        'hooks_seen': dict(run.hooks),
        'diag_hooks': run.diag_hooks,
        'generations': run.perf.get('generations', []),
        'darlingserver_snapshots': [dict(sn.get('summary') or {}, n=sn['n'], t=sn['t'], src=sn['src'])
                                    for sn in run.ds_snapshots][:10],
        'stall_snapshots': [{k: ss.get(k) for k in ('n', 'trigger', 't', 'src', 'processes')} for ss in run.stallsnaps][:10],
        'files': [{'path': p, 'parser': n} for p, n in run.files],
        'parser_notes': run.notes[:50],
        'gaps': gaps(run),
        'gaps_closed': gaps_closed(run),
    }


def gaps(run):
    """What this run did not let the doctor see: logging hooks to add (canon4.7 hooks close most of them)."""
    g = []
    ks = run.findings.keys()
    h = run.hooks
    diag_on = bool(run.diag_hooks and run.diag_hooks.get('enabled'))
    if any(k.startswith('syscall:bsd:') for k in ks) and not h['unknown-syscall']:
        g.append('libsystem_kernel __unknown_syscall: print the caller (__builtin_return_address(0..2)) and image, not '
                 'just the number; rate-limit per number (canon4.7 `darling: unknown-syscall` closes this)')
    if any(k.startswith('syscall:ioctl:') for k in ks) and not h['ioctl-passthru']:
        g.append('ioctl passthrough: include the caller image and the Linux result (errno) of the passthrough '
                 '(canon4.7 `darling: ioctl-passthru` closes this)')
    if any(k.startswith('bootstrap:lookup:') for k in ks) and not h['bootstrap-reply n=']:
        g.append('bootstrap-reply: add the requesting pid and the caller image (audit token pid is known); log each '
                 'service once with a count instead of every reply (c4.1-4 had 727k identical lines; canon4.7 n=/sender=)')
    if h['bootstrap-reply n=']:
        g.append('bootstrap-reply has sender= but not the caller image inside the sender: the requesting framework is '
                 'still unknown')
    if not run.signal_events:
        g.append('no signal trace in this run: run a capped sigkill.bt (sender, code, ustack) for every launch '
                 '(`frostline up --sigtrace` writes RUN/sigtrace.txt)')
    aborting = any(k.startswith('signature:attributegraph') for k in ks) or any('SIGABRT' in f.title
                                                                               for f in run.findings.values())
    if aborting and not (h['oslog'] or diag_on):
        g.append('abort messages go to os_log only (OS_ACTIVITY_MODE=disable): add an os_log/_os_crash hook that copies '
                 'fault/abort messages (AG::precondition_failure, CRSetCrashLogMessage) to stderr (canon4.7 '
                 'frostline-oslog / abort-reason close this)')
    if diag_on:
        g.append('diag hooks were enabled (images=%s, slots=%s): no frostline-oslog/dlopen/dlsym line for something '
                 'means it did not happen, not that it was not logged' % (run.diag_hooks.get('images'),
                                                                         run.diag_hooks.get('slots')))
    elif run.diag_hooks is not None:
        g.append('frostline-diag-hooks enabled=0: os_log/abort/dlopen/dlsym mirrors were off in this run; their absence '
                 'means "not logged"')
    elif not (h['oslog'] or h['dlopen-failed'] or h['dlsym-failed']):
        g.append('no frostline-diag-hooks status line: os_log/dlopen/dlsym mirrors not seen; absence = "not logged"')
    hang = any(k.startswith('signature:render-watchdog') or k.startswith('signature:startup-stall') or
               k.startswith('signature:input-stall') for k in ks)
    if hang and not run.thread_dumps:
        g.append('no thread dump at the stall: on the first plan timeout / watchdog arm, dump /proc/<pid>/task/*/'
                 '{wchan,syscall,stat} for app, DisplayHost and darlingserver, and darlingserver microthread states '
                 '(canon4.7 RUN/stallsnap closes this)')
    for ss in run.stallsnaps:
        miss = [r for r in ('app', 'DisplayHost', 'darlingserver') if r not in {p['role'] for p in ss['processes']}]
        if miss:
            g.append('stall snapshot %s-%s captured no %s threads (roles not found at snapshot time)' % (
                ss.get('n'), ss.get('trigger'), '/'.join(miss)))
            break
    if not run.byte_clocks.get('app-stderr') and not h['mono_us']:
        g.append('no stderr size clock: first-seen times for unstamped lines are unavailable; emit a monotonic '
                 'timestamp prefix in darling:/linux-display lines (or sample stderr size every second)')
    if h['mono_us'] and not run.mono_pair:
        g.append('lines carry mono_us= but the timeline has no clock-pair event: times fall back to other clocks')
    if getattr(run, 'sigtrace_foreign', None):
        n, tmax, src = run.sigtrace_foreign
        g.append('%s kept recording after this run ended: %d signals to processes of later runs (up to t=%.0f s) were '
                 'ignored; stop the sigtrace bpftrace at `frostline down`' % (src, n, tmax))
    if not run.frames:
        g.append('no frame sampler: run hash50 (20 ms CRC) to get changed-frames/s and freeze detection')
    if any(k.startswith('xpc:') or k.startswith('bootstrap:') for k in ks) and not h['mach-msg-error'] \
            and not h['ds-snapshot']:
        g.append('MIG/XPC errors are only visible when a framework NSLogs them: log mach_msg send/receive errors '
                 '(MACH_SEND_INVALID_DEST, MIG_SERVER_DIED) with msgh_id in darlingserver (canon4.7 server.log '
                 'mach-msg-error closes this)')
    if h['mach-msg-error']:
        g.append('darlingserver mach-msg-error names the pid and msgh_id but not the destination service/port owner; '
                 'add the port\'s receiver pid to see who died')
    if not (diag_on or h['dlopen-failed'] or h['dlsym-failed']):
        g.append('dyld: DYLD_PRINT_WARNINGS-style output is off; a dlopen/dlsym failure hook would make category 3 '
                 'complete (canon4.7 frostline-dlopen-failed/-dlsym-failed)')
    if not (diag_on or h['oslog']):
        g.append('keychain/entitlements: securityd logs errSec codes only via os_log; route securityd os_log errors to '
                 'its stderr')
    nonapp_raw = [f for k, f in run.findings.items() if k.startswith('fault:native:') and 'no maps snapshot' in f.title]
    if nonapp_raw and not h['native-fault-symbol']:
        g.append('faults outside the app have raw addresses: canon4.7 native-fault-symbol / stallsnap maps close this')
    return g


def gaps_closed(run):
    """Which DOCTOR.md gaps (1-10) this run's logs closed, by hook."""
    h = run.hooks
    out = []
    if h['unknown-syscall']:
        out.append('1 unknown syscall/trap caller: darling: unknown-syscall (%d lines)' % h['unknown-syscall'])
    if h['ioctl-passthru']:
        out.append('2 ioctl caller + Linux errno: darling: ioctl-passthru (%d lines)' % h['ioctl-passthru'])
    if h['mono_us'] and run.mono_pair:
        out.append('3 monotonic time on darling:/linux-display/stdout lines: mono_us= + timeline clock-pair')
    if h['bootstrap-reply n=']:
        out.append('4 bootstrap-reply counted (n=) with sender pid (%d lines)' % h['bootstrap-reply n='])
    if h['oslog'] or h['abort-reason'] or h['abort']:
        out.append('5 os_log/abort reasons: frostline-oslog %d, abort-reason %d, frostline-abort %d' % (
            h['oslog'], h['abort-reason'], h['abort']))
    elif run.diag_hooks and run.diag_hooks.get('enabled'):
        out.append('5 os_log/abort mirror enabled (frostline-diag-hooks enabled=1); none fired')
    if h['stallsnap']:
        out.append('6 stall snapshot: RUN/stallsnap (%d)' % h['stallsnap'])
    if h['mach-msg-error'] or h['ds-snapshot']:
        out.append('7 darlingserver mach_msg errors / microthread snapshots: mach-msg-error %d, snapshots %d' % (
            h['mach-msg-error'], h['ds-snapshot']))
    if h['dlopen-failed'] or h['dlsym-failed'] or (run.diag_hooks and run.diag_hooks.get('enabled')):
        out.append('8 dlopen/dlsym failures: %d/%d lines' % (h['dlopen-failed'], h['dlsym-failed']))
    if run.signal_events:
        out.append('9 signal trace present (%d signals)' % len(run.signal_events))
    if h['native-fault-symbol'] or any(maps_role(m) != 'app' for m in run.maps_files):
        out.append('10 fault-time symbols for any process: native-fault-symbol %d, non-app maps %d' % (
            h['native-fault-symbol'], sum(1 for m in run.maps_files if maps_role(m) != 'app')))
    return out


# ---------------------------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------------------------
CAT_TITLES = [('signature', 'Root-cause signatures'), ('fault', '6. Native faults and aborts'),
              ('hang', '7. Hangs and watchdog kills'), ('syscall', '1. Syscalls, traps, kqueue/workloop'),
              ('bootstrap', '2. Bootstrap/XPC/MIG'), ('dyld', '3. dyld / frameworks / resources'),
              ('security', '4. Entitlements, sandbox, keychain'), ('gpu', '5. GPU / Metal fallbacks'),
              ('resource', '8. Resource trends'), ('app', '9. App level (JS, app script)'), ('perf', '10. Perf costs')]


def md_escape(s):
    return str(s).replace('|', '\\|').replace('\n', ' ')


def _limit_text(e):
    import frostline_runs as FRU
    return FRU.limit_text(e)


def report_md(r, top=25):
    L = []
    L.append('# frostline doctor: %s' % r['run'])
    L.append('')
    L.append('**Outcome:** %s  ' % r['outcome'])
    if r.get('limits_hit'):
        L.append('')
        L.append('## Frostline limits this run hit (read these first)')
        L.append('')
        for e in r['limits_hit']:
            L.append('- **%s** (owner %s): %s' % (e['name'], e['owner'], _limit_text(e)))
        L.append('')
    p = r['perf']
    head = []
    for k, lab in (('time_to_first_ui_s', 'first UI'), ('time_to_home_s', 'home'), ('time_to_js_eval_s', 'JS eval'),
                   ('changed_frames_per_s', 'changed frames/s'), ('max_static_gap_s', 'max static gap s')):
        if p.get(k) is not None:
            head.append('%s %s' % (lab, p[k]))
    L.append('**Perf (MEASURED):** %s  ' % (', '.join(head) or 'no timing data'))
    if p.get('logbox'):
        L.append('**LogBox:** %s  ' % ', '.join('%s %s' % kv for kv in p['logbox'].items()))
    L.append('**Owners by impact:** %s' % ', '.join('%s %.0f' % kv for kv in r['owners_impact'].items()))
    L.append('')
    sigs = [f for f in r['findings'] if f['category'] == 'signature']
    if sigs:
        L.append('## Root-cause signatures')
        L.append('')
        for f in sigs:
            L.append('- **%s** (%s, %s, first %s): %s' % (f['title'], f['severity'], f['owner'], fmt_t(f['first_seen_s']),
                                                          f['details'].get('known_cause', '')))
            for e in f['evidence'][:4]:
                L.append('  - evidence: `%s`' % md_escape(e)[:220])
            L.append('  - next: %s' % f['next_step'])
        L.append('')
    L.append('## Missing links (ranked)')
    L.append('')
    L.append('| # | item | count | first | impact | severity | owner | top caller | next step |')
    L.append('|---|---|---|---|---|---|---|---|---|')
    n = 0
    for f in r['findings']:
        if f['category'] == 'signature':
            continue
        n += 1
        if n > top:
            break
        cnt = '%d' % f['count']
        if f['details'].get('count_range'):
            cnt = '%d-%d' % (f['count'], f['details']['count_range'][1] - 1)
        top_c = f['callers'][0]['caller'] if f['callers'] else '-'
        L.append('| %d | %s | %s | %s | %.0f | %s | %s | %s | %s |' % (
            n, md_escape(f['title'])[:110], cnt, fmt_t(f['first_seen_s']), f['impact'], f['severity'], f['owner'],
            md_escape(top_c)[:60], md_escape(f['next_step'])[:140]))
    L.append('')
    faults = [f for f in r['findings'] if f['category'] == 'fault' and f['details'].get('stack')]
    if faults:
        L.append('## Fault stacks (module+offset from the run\'s maps snapshots)')
        L.append('')
        for f in faults[:4]:
            L.append('- %s' % f['title'])
            for fr in f['details']['stack'][:8]:
                L.append('  - `%s`' % fr)
            for pb in f['details'].get('preceded_by', [])[-3:]:
                L.append('  - preceded by `%s`' % md_escape(pb)[:200])
        L.append('')
    res = r.get('resources') or {}
    if res:
        L.append('## Resource trends (MEASURED, samplers)')
        L.append('')
        L.append('| series | first | last | max | slope/h (after home) | limit |')
        L.append('|---|---|---|---|---|---|')
        for k, st in sorted(res.items()):
            L.append('| %s | %s | %s | %s | %s | %s |' % (k, st['first'], st['last'], st['max'], st.get('slope_per_h', '-'),
                                                        st.get('limit', '-')))
        L.append('')
    td = [f for f in r['findings'] if f['key'].startswith('hang:thread-dump')]
    for f in td[:2]:
        L.append('## Thread dump (%s)' % f['first_source'])
        L.append('')
        for s in f['details'].get('summary', []):
            L.append('- `%s`' % s)
        for s in f['details'].get('notable', []):
            L.append('- **%s**' % s)
        L.append('')
    gens = r.get('generations') or []
    if gens:
        L.append('## Relaunch generations (canon4.6 `frostline relaunch`)')
        L.append('')
        L.append('| gen | start | ended by | time to home s | outcome |')
        L.append('|---|---|---|---|---|')
        for g in gens:
            L.append('| %s | %s | %s | %s | %s |' % (g['generation'], fmt_t(g.get('start_s')), md_escape(g.get('ended_by')),
                                                    g.get('time_to_home_s', '-') if g.get('time_to_home_s') is not None
                                                    else '-', md_escape(g.get('outcome'))[:120]))
        L.append('')
    dss = r.get('darlingserver_snapshots') or []
    for sn in dss[:2]:
        L.append('## darlingserver microthread snapshot %s (%s)' % (sn.get('n'), fmt_t(sn.get('t'))))
        L.append('')
        L.append('- %d threads, %d suspended, %d running, %d dead/terminating; active calls %s; pending %s; per process %s'
                 % (sn.get('threads', 0), sn.get('suspended', 0), sn.get('running', 0), sn.get('dead_or_terminating', 0),
                    sn.get('active_calls') or 'none', sn.get('pending_calls') or 'none', sn.get('per_process')))
        L.append('')
    L.append('## Gaps: logging hooks that would close them')
    L.append('')
    for g in r['gaps']:
        L.append('- %s' % g)
    L.append('')
    if r.get('gaps_closed'):
        L.append('## Gaps closed by this run\'s canon4.7 hooks')
        L.append('')
        for g in r['gaps_closed']:
            L.append('- %s' % g)
        L.append('')
    L.append('_%d findings from %d files; parser notes: %d. Severity ranks: fatal > hang > broken > degraded > info; '
             'impact = severity weight x (1 + log10 count). First-seen times are seconds since the monitor started, '
             'from mono_us= + the timeline clock-pair when present, else the stderr-size sampler (~1 s) or line '
             'timestamps._' % (
                 len(r['findings']), len(r['files']), len(r['parser_notes'])))
    return '\n'.join(L) + '\n'


def combined_md(results):
    L = ['# frostline doctor: %d runs' % len(results), '']
    L.append('| run | outcome | first UI s | home s | top missing link |')
    L.append('|---|---|---|---|---|')
    for r in results:
        top = next((f['title'] for f in r['findings'] if f['category'] != 'signature' and f['severity_rank'] < 5), '-')
        L.append('| %s | %s | %s | %s | %s |' % (r['run'], md_escape(r['outcome'])[:120], r['perf'].get('time_to_first_ui_s', '-'),
                                               r['perf'].get('time_to_home_s', '-'), md_escape(top)[:90]))
    L.append('')
    agg = collections.defaultdict(lambda: {'runs': 0, 'count': 0, 'impact': 0.0})
    for r in results:
        for f in r['findings']:
            if f['category'] == 'signature':
                continue
            a = agg[f['key']]
            a['runs'] += 1
            a['count'] += f['count']
            a['impact'] += f['impact']
            a.update(title=f['title'], owner=f['owner'], severity=f['severity'], next=f['next_step'])
    L.append('## Missing links across runs')
    L.append('')
    L.append('| item | runs | total count | impact | owner | next step |')
    L.append('|---|---|---|---|---|---|')
    for k, a in sorted(agg.items(), key=lambda kv: -kv[1]['impact'])[:30]:
        L.append('| %s | %d | %d | %.0f | %s | %s |' % (md_escape(a['title'])[:100], a['runs'], a['count'], a['impact'],
                                                        a['owner'], md_escape(a['next'])[:120]))
    return '\n'.join(L) + '\n'


# ---------------------------------------------------------------------------------------------
# Live mode spec (`frostline up --doctor`): probes, caps, overhead budget. Not implemented here.
# ---------------------------------------------------------------------------------------------
LIVE_SPEC = {
    'command': 'frostline up --doctor[=light|full]  (default light)',
    'principle': 'Only probes whose cost is bounded and measured on the canon labs; everything writes into RUN/doctor/ '
                 'and `frostline doctor RUN` runs this script at `down`. No probe may hold a lock the app path takes.',
    'budget': {'app_cpu_overhead_pct': 2.0, 'darlingserver_cpu_overhead_pct': 3.0, 'disk_mb_per_10min': 60,
               'first_ui_delay_s': 1.0, 'abort_rule': 'a probe that exceeds 2x its budget for 30 s disables itself and '
                                                      'logs doctor-probe-disabled'},
    'probes': [
        {'name': 'stderr-size-clock', 'mode': 'light', 'what': 'stat app stderr/stdout every 1 s -> doctor/sizes.jsonl',
         'why': 'first-seen times for unstamped lines', 'cost': '~0 (one stat/s)', 'cap': '3600 rows'},
        {'name': 'proc-sampler', 'mode': 'light', 'what': 'appwatch-style /proc sample every 5 s for app, DisplayHost, '
         'darlingserver, daemons: fds by kind, threads, VmRSS/VmHWM, maps count, cgroup pids/mem',
         'why': 'category 8 trends and limits', 'cost': 'MEASURED appwatch ~5-10 ms per sample (lab 3 soak21 4.1 ms)',
         'cap': '720 rows/h'},
        {'name': 'frame-crc', 'mode': 'light', 'what': 'hash50: CRC32 of the framebuffer every 20 ms, row on change',
         'why': 'changed-frames/s, freeze detection', 'cost': 'one 1.4 MB read+CRC per 20 ms on a non-app CPU '
         '(INFERRED <1 % of one core)', 'cap': '200k rows'},
        {'name': 'signal-trace', 'mode': 'light', 'what': 'sigkill.bt: signal_generate for the run cgroup with sender, '
         'code, kstack, ustack', 'why': 'who killed what (watchdog SI_TIMER vs abort vs harness)',
         'cost': 'only fires on signals; bpftrace startup ~1 s CPU off the app CPUs', 'cap': '200 events'},
        {'name': 'stall-snapshot', 'mode': 'light', 'what': 'on the first PLAN.TIMEOUT, watchdog arm > 10 s, or no '
         'FIRST_UI at +90 s: one /proc/<pid>/task/*/{stat,wchan,syscall} dump of app, DisplayHost, darlingserver plus '
         'dserver microthread states (dserver_rpc debug list) and a frame-pointer walk (fpwalk.py)',
         'why': 'category 7 thread-dump summary (what g89 had and 147/161 lacked)', 'cost': 'one-shot ~0.3 s',
         'cap': '3 snapshots'},
        {'name': 'maps-snapshot', 'mode': 'light', 'what': 'copy /proc/<app>/maps at first UI and at any fault/exit',
         'why': 'offline module+offset symbolization', 'cost': '~1 MB per copy', 'cap': '4 copies'},
        {'name': 'syscall-caller', 'mode': 'full', 'what': 'uprobe on libsystem_kernel __unknown_syscall and the ioctl '
         'passthrough: syscall number + ustack (8 frames), first 20 per number', 'why': 'callers for category 1',
         'cost': 'uprobe ~2-5 us per hit (INFERRED); 595 syscall + 425 ioctl hits in the c4.5-1 flow (MEASURED) -> <10 ms', 'cap': '20 stacks per number'},
        {'name': 'bootstrap-lookups', 'mode': 'full', 'what': 'count bootstrap-reply per (service, error, sender pid) '
         'in the provider instead of one line per reply; dump every 60 s', 'why': 'category 2 without 727k-line logs',
         'cost': 'negative (removes per-reply fprintf)', 'cap': 'n/a'},
        {'name': 'oslog-faults', 'mode': 'full', 'what': 'hook _os_log_impl/_os_log_fault_impl for FAULT/ERROR level and '
         'CRSetCrashLogMessage/abort_with_payload reasons -> stderr', 'why': 'abort messages (AttributeGraph) and '
         'errSec/sandbox reasons that only go to os_log', 'cost': 'fires on error-level logs only', 'cap': '2000 lines'},
        {'name': 'mach-errors', 'mode': 'full', 'what': 'darlingserver: log mach_msg returns != KERN_SUCCESS with '
         'msgh_id, port kind, sender pid (rate-limited)', 'why': 'MIG routines that returned errors',
         'cost': 'error path only', 'cap': '50 per (msgh_id, kr)'},
        {'name': 'dlopen-failures', 'mode': 'full', 'what': 'interpose dlopen/dlsym in the app (observer dylib) and log '
         'NULL returns with dlerror()', 'why': 'category 3', 'cost': 'one branch per call', 'cap': '500 lines'},
    ],
    'off_by_default': ['evprof.bt (event profiling: too heavy for every run)', 'heaptrace/mmaptrace (minutes of '
                       'overhead)', 'uretprobes on darlingserver microthread-switching functions (killed lab 3 run 149)'],
}


# ---------------------------------------------------------------------------------------------
HOST_CHECKS = []


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    t0 = time.time()
    if argv and argv[0] == 'live-spec':
        print(json.dumps(LIVE_SPEC, indent=1))
        return 0
    ap = argparse.ArgumentParser(prog='frostline-doctor', description=__doc__.split('\n')[1])
    ap.add_argument('runs', nargs='*', help='run directories (or a pulled copy of one)')
    ap.add_argument('-o', '--out', help='output directory (default ./doctor-out/<run>)')
    ap.add_argument('--extra', action='append', default=[], help='extra file/dir to include (any run)')
    ap.add_argument('--no-siblings', action='store_true', help='do not pull <run>.* / <run>-* sidecars from the parent dir')
    ap.add_argument('--symbolizer', help='llvm-nm binary (e.g. llvm-nm-19) to name symbols when the images exist locally')
    ap.add_argument('--top', type=int, default=25, help='rows in the missing-links table')
    ap.add_argument('--max-bytes', type=int, default=400 << 20)
    ap.add_argument('--stdout', action='store_true', help='print the full report JSON on stdout and write no files')
    ap.add_argument('--list-parsers', action='store_true')
    ap.add_argument('--version', action='version', version=VERSION)
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        if e.code:
            print(json.dumps({'ok': False, 'cmd': 'doctor', 'error': 'usage'}))
        return 2 if e.code else 0
    if a.list_parsers:
        print(json.dumps([{'parser': n, 'phase': ph, 'reads': d} for n, _, _, ph, d in PARSERS], indent=1))
        return 0
    if not a.runs:
        print(json.dumps({'ok': False, 'cmd': 'doctor', 'error': 'usage: frostline-doctor RUN_DIR [...]'}))
        return 2
    sym = None
    if a.symbolizer:
        tool = shutil.which(a.symbolizer) or a.symbolizer
        sym = make_llvm_symbolizer(tool)
    results, outs = [], []
    try:
        for rd in a.runs:
            if not os.path.isdir(rd):
                print(json.dumps({'ok': False, 'cmd': 'doctor', 'error': 'not a directory: %s' % rd}))
                return 1
            r = analyze(rd, a.extra, not a.no_siblings, sym, max_bytes=a.max_bytes)
            if a.stdout:
                if HOST_CHECKS:
                    r['host_checks'] = HOST_CHECKS
                print(json.dumps(r, default=str))
                continue
            out = a.out if (a.out and len(a.runs) == 1) else os.path.join(a.out or 'doctor-out', r['run'])
            os.makedirs(out, exist_ok=True)
            with open(os.path.join(out, 'doctor.json'), 'w') as f:
                json.dump(r, f, indent=1, default=str)
            with open(os.path.join(out, 'doctor.md'), 'w') as f:
                f.write(report_md(r, a.top))
            results.append(r)
            outs.append(out)
        if a.stdout:
            return 0
        if len(results) > 1:
            base = a.out or 'doctor-out'
            with open(os.path.join(base, 'doctor.md'), 'w') as f:
                f.write(combined_md(results))
            with open(os.path.join(base, 'doctor.json'), 'w') as f:
                json.dump({'runs': [r['run'] for r in results], 'reports': outs}, f, indent=1)
    except Exception as e:
        print(json.dumps({'ok': False, 'cmd': 'doctor', 'error': '%s: %s' % (type(e).__name__, e)}))
        return 1
    print(json.dumps({**({'host_checks': HOST_CHECKS} if HOST_CHECKS else {}), 'ok': True, 'cmd': 'doctor', 'ms': int((time.time() - t0) * 1000), 'runs': [
        dict({'limits_hit': [_limit_text(e) for e in r['limits_hit'] if e['hit']]} if any(e['hit'] for e in r.get('limits_hit') or []) else {},
             **({'launch_failed': True, 'next': lf[0]['next_step'], 'compared': (lf[0].get('details') or {}).get('compared')}
                if (lf := [f for f in r['findings'] if f['key'] == 'launch:failed']) else {}),
             run=r['run'], outcome=r['outcome'], report=o, findings=len(r['findings']),
             top=[f['title'] for f in r['findings'] if f['key'].startswith('limit:')][:3] +
             [f['title'] for f in r['findings'] if not f['key'].startswith('limit:')][:3]) for r, o in zip(results, outs)]}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
