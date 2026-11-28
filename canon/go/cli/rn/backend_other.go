//go:build !linux

package rn

import "net"

// checkListenerOwner has no kernel socket table to ask here: the 0700 state directory and the loopback address are the bound.
func checkListenerOwner(net.Conn, int) error { return nil }
