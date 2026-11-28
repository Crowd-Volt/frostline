//go:build !linux

package rn

import "net"

// peerIsCaller: the 0700 state directory and the filesystem owner check restrict access on other hosts.
func peerIsCaller(*net.UnixConn) bool { return true }
