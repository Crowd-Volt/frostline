package session

import (
	"bytes"
	"os"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"
)

// canWatchProcesses: /proc tells whether a connection's process is still the one that started the session.
const canWatchProcesses = true

// processStat reads a process's state letter and start time (clock ticks since boot) from /proc.
func processStat(pid int) (string, int64, bool) {
	data, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat") // #nosec G304 -- a numeric /proc path
	if err != nil {
		return "", 0, false
	}
	end := bytes.LastIndexByte(data, ')')
	if end < 0 {
		return "", 0, false
	}
	fields := strings.Fields(string(data[end+1:]))
	if len(fields) < 20 {
		return "", 0, false
	}
	started, err := strconv.ParseInt(fields[19], 10, 64)
	if err != nil {
		return "", 0, false
	}
	return fields[0], started, true
}

// waitExit sleeps up to poll, returning as soon as the connection's process ends (its pidfd).
func waitExit(record *Record, poll time.Duration) {
	fd, err := unix.PidfdOpen(record.PID, 0)
	if err != nil {
		time.Sleep(poll)
		return
	}
	defer func() { _ = unix.Close(fd) }()
	fds := []unix.PollFd{{Fd: int32(fd), Events: unix.POLLIN}} // #nosec G115 -- a descriptor fits in int32
	_, _ = unix.Poll(fds, int(poll.Milliseconds()))
}
