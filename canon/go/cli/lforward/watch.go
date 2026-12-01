package lforward

import (
	"context"
	"time"

	"frostline/internal/events"
	"frostline/internal/sampler"
)

// fallbackEvery is how often a platform with no file notification (the laptop's) looks at the forward's folder again
// (sampler.ForeignFile: nothing reports a file made there).
const fallbackEvery = 50 * time.Millisecond

// folderChanges says when something was made or finished in dir: inotify where there is one. Where there is none it says so
// every fallbackEvery, so the caller reads the same files either way. stop ends it. The first value comes at once.
func folderChanges(ctx context.Context, dir string) (changes <-chan struct{}, stop func()) {
	if watch, err := events.WatchPath(dir, events.FilesMade); err == nil {
		made := watch.Changes() // asked for here: the goroutine may first run after stop
		out := make(chan struct{}, 1)
		out <- struct{}{} // look once now: the watch began after whatever was already there
		go func() {
			for range made {
				select {
				case out <- struct{}{}:
				default:
				}
			}
		}()
		return out, watch.Close
	}
	out := make(chan struct{}, 1)
	out <- struct{}{}
	inner, cancel := context.WithCancel(ctx)
	go sampler.Heartbeat(inner, sampler.ForeignFile, fallbackEvery, func() {
		select {
		case out <- struct{}{}:
		default:
		}
	})
	return out, cancel
}
