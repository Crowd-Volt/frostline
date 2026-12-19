//go:build !linux

package main

// tuneBrowserConn does nothing off Linux: the option numbers sockopt_linux.go sets name other options there (16 is Darwin's
// TCP_KEEPALIVE). The edge ships on Linux.
func tuneBrowserConn(uintptr) {}
