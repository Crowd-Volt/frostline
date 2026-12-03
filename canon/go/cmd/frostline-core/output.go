package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"syscall"

	"frostline/adapters/hostfacts"
	"frostline/adapters/workspace"
	"frostline/api/wire"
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
	return &workspace.Space{State: b.r.State, Proc: b.procRoot}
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

func sendScreenshot(c *service.Request, dir string) error {
	file, err := os.OpenFile(filepath.Join(dir, "path.png"), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // fixed file below a private call directory
	if err != nil {
		return fmt.Errorf("open screenshot output: %w", err)
	}
	defer func() { _ = file.Close() }()
	st, err := file.Stat()
	if err != nil {
		return fmt.Errorf("inspect screenshot output: %w", err)
	}
	owner, ok := st.Sys().(*syscall.Stat_t)
	if !ok || owner.Nlink != 1 || int(owner.Uid) != os.Getuid() || !st.Mode().IsRegular() || st.Size() > maxScreenshotBytes {
		return errScreenshotArtifact
	}
	if c.Artifact == nil {
		return errScreenshotArtifact
	}
	return c.Artifact(wire.Artifact{Name: "out", Kind: wire.ArtifactFile, Size: st.Size(), Mode: uint32(st.Mode().Perm() & 0o111)}, file)
}

func artifactFailure(c *service.Request, started bool, err error) service.Reply {
	return service.CallerIOFailure(c.Stderr, started, err)
}
