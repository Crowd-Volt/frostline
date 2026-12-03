package lforward

import (
	"bytes"
	"context"
	"net"
	"os/exec"
	"strconv"
)

// CheckOwner passes a port this account listens on: lsof shows a process without root only its own sockets, so a port it
// names no listener for is the system's or another account's. `net forward` and `rn up` use the one rule.
func CheckOwner(ctx context.Context, conn net.Conn) error {
	remote, ok := conn.RemoteAddr().(*net.TCPAddr)
	if !ok {
		return ErrOwner
	}
	out, err := exec.CommandContext(ctx, "/usr/sbin/lsof", "-nP", "-t", "-sTCP:LISTEN", "-iTCP:"+strconv.Itoa(remote.Port)).Output() // #nosec G204 -- a number
	if err != nil || len(bytes.TrimSpace(out)) == 0 {
		return ErrOwner
	}
	return nil
}
