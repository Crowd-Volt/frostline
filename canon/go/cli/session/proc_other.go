//go:build !linux

package session

import "time"

// canWatchProcesses: without /proc a connection cannot be inspected, so sessions are unwatched and only session end
// ends them.
const canWatchProcesses = false

func processStat(int) (string, int64, bool) { return "", 0, false }

func waitExit(_ *Record, poll time.Duration) { time.Sleep(poll) }
