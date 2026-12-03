//go:build !linux && !darwin

package lforward

import (
	"context"
	"net"
)

// CheckOwner refuses where the listener's owner cannot be read.
func CheckOwner(context.Context, net.Conn) error { return ErrOwner }
