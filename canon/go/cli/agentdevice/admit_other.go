//go:build !linux

package agentdevice

import "net"

// KernelAdmission off Linux admits on the secret alone: no device runs on this machine, and the kernel offers no
// sock_diag to name the peer.
func KernelAdmission() Admitter { return func(net.Conn, string) error { return nil } }
