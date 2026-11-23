package main

import "golang.org/x/sys/unix"

const nativeAudit = unix.AUDIT_ARCH_X86_64

// archDeniedSyscalls are the legacy calls amd64 still has: path metadata and process creation.
var archDeniedSyscalls = []uintptr{unix.SYS_CHMOD, unix.SYS_CHOWN, unix.SYS_LCHOWN, unix.SYS_UTIME, unix.SYS_UTIMES,
	unix.SYS_FUTIMESAT, unix.SYS_FORK, unix.SYS_VFORK}
