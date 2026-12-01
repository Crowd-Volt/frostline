//go:build linux

package local

import (
	"net"
	"os"
	"syscall"
)

// servedByThisAccount reports whether the process that listens at the other end of conn runs as this account.
func servedByThisAccount(conn *net.UnixConn) bool {
	raw, err := conn.SyscallConn()
	if err != nil {
		return false
	}
	ok := false
	if err := raw.Control(func(fd uintptr) {
		cred, e := syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED) //nolint:gosec // a descriptor
		ok = e == nil && int(cred.Uid) == os.Getuid()
	}); err != nil {
		return false
	}
	return ok
}
