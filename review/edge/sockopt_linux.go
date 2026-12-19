//go:build linux

package main

import (
	"syscall"
	"time"
)

const (
	tcpUserTimeout        = 18 // Linux's TCP_USER_TIMEOUT: unanswered for so long, a connection ends
	tcpThinLinearTimeouts = 16 // Linux's TCP_THIN_LINEAR_TIMEOUTS: a connection with few packets out does not back off
	tcpRTOMaxMs           = 44 // Linux's TCP_RTO_MAX_MS (6.15 on; an older kernel refuses it and keeps its 120 s)
)

// tuneBrowserConn sets a browser connection's give-up time (goneAfter) and its longest wait between tries of a lost packet
// (rtoMax). Each is best effort: a kernel without one keeps its own.
func tuneBrowserConn(fd uintptr) {
	_ = syscall.SetsockoptInt(int(fd), syscall.IPPROTO_TCP, tcpUserTimeout, int(goneAfter/time.Millisecond))
	_ = syscall.SetsockoptInt(int(fd), syscall.IPPROTO_TCP, tcpThinLinearTimeouts, 1)
	_ = syscall.SetsockoptInt(int(fd), syscall.IPPROTO_TCP, tcpRTOMaxMs, int(rtoMax/time.Millisecond))
}
