package main

import (
	"context"
	"errors"
	"fmt"
	"io"

	"frostline/adapters/hostfacts"
	"frostline/adapters/workspace"
	"frostline/service"
)

const (
	maxScreenshotBytes = 64 << 20
	maxPushBytes       = 64 << 20
	maxArchiveBytes    = 4 << 30
)

var errScreenshotArtifact = errors.New("invalid private screenshot output")

// work is the core's private workspace: the one maker of the folders it stages call files in.
func (b *legacyBridge) work() *workspace.Space {
	return &workspace.Space{State: b.r.State, Proc: b.procRoot, Hidden: b.hidden}
}

// sweepPrivateIO removes what a stopped core left staged, and the recordings no session holds.
func sweepPrivateIO(state string, sessions hostfacts.SessionBook) error {
	if err := (&workspace.Space{State: state}).Sweep(); err != nil {
		return err
	}
	return sweepRecordings(context.Background(), state, sessions)
}

type cancelWriter struct {
	ctx context.Context
	dst io.Writer
}

func (w cancelWriter) Write(p []byte) (int, error) {
	if err := w.ctx.Err(); err != nil {
		return 0, fmt.Errorf("transfer cancelled: %w", err)
	}
	return w.dst.Write(p)
}

func artifactFailure(c *service.Request, started bool, err error) service.Reply {
	return service.CallerIOFailure(c.Stderr, started, err)
}
