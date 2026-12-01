package waitfile

import (
	"context"
	"time"

	"frostline/internal/sampler"
)

// sampled is the wait for a path whose folders cannot be watched (no inotify, or nothing above it is a folder): it looks again
// after a pause, which is all there is to wait on.
func sampled() (func(context.Context, time.Duration) bool, func()) {
	return func(ctx context.Context, within time.Duration) bool {
		return sampler.Pause(ctx, min(within, sampledPeriod)) == nil
	}, func() {}
}

const sampledPeriod = 250 * time.Millisecond // sampler.ForeignFile: the file system reports no changes here
