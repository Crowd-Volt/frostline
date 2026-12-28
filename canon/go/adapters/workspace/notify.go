package workspace

import (
	"context"
	"net"
	"time"

	"frostline/internal/quietmem"
	"frostline/internal/sampler"
)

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

// KeepAlive tells systemd every 10 s that the core lives, until ctx ends. The same beat gives the memory of a core that has gone quiet
// back to the machine, so that it wakes for nothing more.
func KeepAlive(ctx context.Context, notify func(string)) {
	memory := quietmem.New()
	sampler.Heartbeat(ctx, sampler.Watchdog, 10*time.Second, func() {
		notify("WATCHDOG=1")
		memory.Look()
	})
}
