package main

import "golang.org/x/sys/unix"

const nativeAudit = unix.AUDIT_ARCH_AARCH64

// archDeniedSyscalls: arm64 has only the *at forms, all in deniedSyscalls.
var archDeniedSyscalls []uintptr
