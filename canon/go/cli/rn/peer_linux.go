package rn

import (
	"net"
	"os"
	"syscall"
)

// peerIsCaller reads the connecting process's uid from the kernel (SO_PEERCRED).
func peerIsCaller(conn *net.UnixConn) bool {
	raw, err := conn.SyscallConn()
	if err != nil {
		return false
	}
	same := false
	_ = raw.Control(func(fd uintptr) {
		cred, cerr := syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED) // #nosec G115 -- a descriptor number
		same = cerr == nil && int(cred.Uid) == os.Getuid()
	})
	return same
}
