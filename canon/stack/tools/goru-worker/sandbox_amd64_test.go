package main

import "golang.org/x/sys/unix"

// archMustDeny: the legacy amd64 calls (paths, metadata, processes, descriptors).
var archMustDeny = []uintptr{unix.SYS_OPEN, unix.SYS_STAT, unix.SYS_LSTAT, unix.SYS_NEWFSTATAT, unix.SYS_ACCESS,
	unix.SYS_READLINK, unix.SYS_GETDENTS, unix.SYS_CHMOD, unix.SYS_CHOWN, unix.SYS_LCHOWN, unix.SYS_UTIME, unix.SYS_UTIMES,
	unix.SYS_FUTIMESAT, unix.SYS_FORK, unix.SYS_VFORK, unix.SYS_INOTIFY_INIT, unix.SYS_MODIFY_LDT, unix.SYS_PIPE,
	unix.SYS_DUP2, unix.SYS_EPOLL_CREATE, unix.SYS_EPOLL_WAIT, unix.SYS_EVENTFD, unix.SYS_SIGNALFD, unix.SYS_GETRLIMIT,
	unix.SYS_ARCH_PRCTL, unix.SYS_IOPL, unix.SYS_IOPERM, unix.SYS_UNLINK, unix.SYS_RENAME, unix.SYS_MKDIR}
