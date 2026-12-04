package workspace

import "net"

// Notifier sends systemd's readiness and state lines to the socket addr (the unit's NOTIFY_SOCKET); nil when there is none.
// A line that cannot be sent is dropped: it is a report, not a step.
func Notifier(addr string) func(string) {
	if addr == "" {
		return nil
	}
	return func(state string) {
		c, err := net.DialUnix("unixgram", nil, &net.UnixAddr{Name: addr, Net: "unixgram"})
		if err != nil {
			return
		}
		_, _ = c.Write([]byte(state))
		_ = c.Close()
	}
}
