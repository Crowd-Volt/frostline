//go:build !linux

package wire

import (
	"net"
	"os"
	"syscall"
)

// passSender: the service side of the protocol runs on Linux only.
func passSender(*net.UnixConn) error { return refuse("the server side runs on Linux only") }

func isCreds(*syscall.SocketControlMessage) bool { return false }

func senderMessage(*syscall.SocketControlMessage, *frameSender) (bool, error) { return false, nil }

func sameProcess(_, _ *os.File) bool { return false }
