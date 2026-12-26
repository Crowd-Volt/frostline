package hostfacts

import (
	"os"
	"strconv"
	"strings"

	"frostline/domain/lifecycle"
	"frostline/internal/devicecg"
)

// processOf is Python's process_of (frostline_runs.py): this machine's number of the process that the session's device calls number, 0
// when its launch has none. A walled device (up --own-localhost) numbers its own processes, so the number it writes down
// (frames/client-pid.txt, frostline-hosted-N.ready) is another process's out here, or nobody's. Whoever opens /proc, a pidfd or
// sends a signal asks here first; the records keep the device's own number.
func processOf(session *ControlSession, number int64) int64 {
	if number <= 0 {
		return 0
	}
	if !lifecycle.OwnLocalhost(session.Variant) {
		if belowSession(session, number) {
			return number
		}
		return 0
	}
	unit, ok := ownLaunchUnit(session)
	if !ok {
		return 0
	}
	return named(pids(devicecg.UnitDir(devicecg.ManagerDir(cgroupRoot, uint64(session.Endpoint.UID)), unit)), number)
}

// cgroupRoot is where processOf reads which processes are a launch's: a test has a folder of its own.
var cgroupRoot = "/sys/fs/cgroup" //nolint:gochecknoglobals // a test's

// named is the one of these processes that its device calls number, 0 for none.
func named(unit []int, number int64) int64 {
	var same int64
	for _, pid := range unit {
		names := pidNames(pid)
		if len(names) == 0 || names[len(names)-1] != number {
			continue
		}
		if len(names) > 1 {
			return int64(pid)
		}
		same = int64(pid) // a process of the launch outside the device, or of a device that numbers none
	}
	return same
}

// pidNames is what process pid is called: this machine's number first, a walled device's own last (the kernel's NSpid line).
func pidNames(pid int) []int64 {
	status, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/status")
	if err != nil {
		return nil
	}
	var names []int64
	for line := range strings.SplitSeq(string(status), "\n") {
		rest, ok := strings.CutPrefix(line, "NSpid:")
		if !ok {
			continue
		}
		for _, field := range strings.Fields(rest) {
			if n, err := strconv.ParseInt(field, 10, 64); err == nil {
				names = append(names, n)
			}
		}
	}
	return names
}
