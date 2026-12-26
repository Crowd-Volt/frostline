//go:build linux

package local

import (
	"time"

	"golang.org/x/sys/unix"
)

// machineUp is how long the machine has been up, 0 when the kernel does not say.
func machineUp() time.Duration {
	var info unix.Sysinfo_t
	if unix.Sysinfo(&info) != nil {
		return 0
	}
	return time.Duration(info.Uptime) * time.Second
}

// monotonic is the clock of systemd's ...Monotonic timestamps, 0 when the kernel does not say.
func monotonic() time.Duration {
	var now unix.Timespec
	if unix.ClockGettime(unix.CLOCK_MONOTONIC, &now) != nil {
		return 0
	}
	return time.Duration(now.Nano())
}
