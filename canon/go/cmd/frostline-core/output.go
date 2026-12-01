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
	"frostline/ports"
	"frostline/service"
)

const (
	maxScreenshotBytes = 64 << 20
	maxPushBytes       = 64 << 20
	maxArchiveBytes    = 4 << 30
)

var errScreenshotArtifact = errors.New("invalid private screenshot output")

func (b *legacyBridge) privateIO(ctx context.Context, c *service.Request, archiveLimit int64) (string, error) {
	if c.Verb != "add" {
		return "", nil
	}
	if c.InputFile == nil {
		return "", errArchiveInput
	}
	work, err := b.work().Scratch(ports.ScratchArchive)
	if err != nil {
		return "", err
	}
	if stageErr := stageInput(ctx, filepath.Join(work, "source.tar"), c.InputFile, wire.FDInDir, archiveLimit); stageErr != nil {
		return work, stageErr
	}
	return work, nil
}

// work is the core's private workspace: the one maker of the folders it stages a call's files in.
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

func stageInput(ctx context.Context, path string, input *os.File, kind wire.FDKind, limit int64) error {
	// CheckFD reads the descriptor number, which is not synchronized with Close: check before the cancel hook can close it.
	if err := ctx.Err(); err != nil {
		_ = input.Close()
		return fmt.Errorf("stage input: %w", err)
	}
	if err := wire.CheckFD(kind, input); err != nil {
		return err
	}
	stop := context.AfterFunc(ctx, func() { _ = input.Close() })
	defer stop()
	target, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600) //nolint:gosec // fixed file below a private call directory
	if err != nil {
		return fmt.Errorf("create private input file: %w", err)
	}
	_, err = wire.Quarantine(cancelWriter{ctx: ctx, dst: target}, input, limit)
	if copyErr := errors.Join(err, target.Close()); copyErr != nil {
		return fmt.Errorf("quarantine input file: %w", copyErr)
	}
	return nil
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
	return c.Artifact(wire.Artifact{Name: "path", Kind: wire.ArtifactFile, Size: st.Size(), Mode: uint32(st.Mode().Perm() & 0o111)}, file)
}

func artifactFailure(c *service.Request, started bool, err error) service.Reply {
	return service.CallerIOFailure(c.Stderr, started, err)
}
