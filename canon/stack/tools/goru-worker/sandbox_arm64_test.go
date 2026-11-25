package main

import "golang.org/x/sys/unix"

// archMustDeny: arm64 has only the *at forms; its fstatat is named here.
var archMustDeny = []uintptr{unix.SYS_FSTATAT, unix.SYS_GETRLIMIT}
