//go:build !linux

package local

import "time"

// machineUp: only a Linux box has a local core to wait for.
func machineUp() time.Duration { return 0 }

func monotonic() time.Duration { return 0 }
