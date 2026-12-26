//go:build !linux

package session

import (
	"context"
	"errors"
	"time"
)

// canWatchProcesses: without /proc a connection cannot be inspected, so sessions are unwatched and only session end
// ends them.
const canWatchProcesses = false

func processStat(int) (string, int64, bool) { return "", 0, false }

func pidNamespace(int) string { return "" }

func readProcess(int) (process, bool) { return process{}, false }

// watcher is never asked to wait: an unwatched session ends the keeper before it waits.
type watcher struct{}

func newWatcher(string) *watcher { return &watcher{} }

func (*watcher) close() {}

func (*watcher) await(context.Context, *Record, bool, time.Time) error {
	return errors.New("sessions are not watched on this platform")
}
