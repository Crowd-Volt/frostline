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
