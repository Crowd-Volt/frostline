package hostfacts

import (
	"time"

	"golang.org/x/sys/unix"
)

// ticksPerSecond is the unit of /proc/PID/stat's times (USER_HZ): 100 on every machine Linux runs on that Frostline does.
const ticksPerSecond = 100

// ProcessAge is how long process pid has run, 0 when nobody knows.
func (*Lifecycle) ProcessAge(pid int32) time.Duration {
	var up unix.Timespec
	begun := startTicks(int(pid))
	if begun < 0 || unix.ClockGettime(unix.CLOCK_BOOTTIME, &up) != nil {
		return 0
	}
	return max(0, time.Duration(up.Nano())-time.Duration(begun)*(time.Second/ticksPerSecond))
}
