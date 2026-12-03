package lforward

import (
	"context"
	"errors"
	"fmt"
	"net"
	"time"
)

// ErrOwner refuses a listener on this machine that is not this account's to hand to a device.
var ErrOwner = errors.New("the listener belongs to another Unix account")

// CheckTarget reports ErrOwner when what listens on the target now may not be forwarded. A target nothing listens on yet is no
// refusal: every connection is judged again when it is made.
func CheckTarget(ctx context.Context, target string) error {
	conn, err := dialForward(ctx, target, 2*time.Second)
	if errors.Is(err, ErrOwner) {
		return err
	}
	if err == nil {
		_ = conn.Close()
	}
	return nil
}

// dialForward connects to a forward's target and judges the listener: a device reaches this account's own servers, and the
// ports Docker publishes, never another account's or the system's (sshd). `net forward` takes no consent step, so this is
// what keeps an agent's forward to the person's own backends (REVIEW-1952 F2).
func dialForward(ctx context.Context, target string, timeout time.Duration) (net.Conn, error) {
	dialer := net.Dialer{Timeout: timeout}
	conn, err := dialer.DialContext(ctx, "tcp", target)
	if err != nil {
		return nil, fmt.Errorf("lforward: %w", err)
	}
	if err = CheckOwner(ctx, conn); err != nil {
		_ = conn.Close()
		return nil, err
	}
	return conn, nil
}
