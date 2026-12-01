//go:build !linux

package local

import "net"

// servedByThisAccount: only a Linux box has a local core to ask; a laptop front never dials one.
func servedByThisAccount(*net.UnixConn) bool { return true }
