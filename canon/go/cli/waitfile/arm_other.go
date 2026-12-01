//go:build !linux

package waitfile

import (
	"context"
	"time"
)

// armInotify: this platform's front has no inotify, so the wait looks again after a pause.
func armInotify(context.Context, string) (func(context.Context, time.Duration) bool, func()) {
	return sampled()
}
