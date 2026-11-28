package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"frostline/adapters/hostfacts"
	"frostline/api/wire"
	"frostline/service"
)

const (
	maxScreenshotBytes = 64 << 20
	maxGestureBytes    = 16 << 20
	maxFlowPlanBytes   = 4 << 20
	maxPushBytes       = 64 << 20
	maxPushAppBytes    = 1 << 20
	maxArchiveBytes    = 4 << 30
)

var errScreenshotArtifact = errors.New("invalid private screenshot output")

func (b *legacyBridge) privateIO(ctx context.Context, c *service.Call, archiveLimit, appLimit int64) (string, error) {
	var pattern string
	switch c.Verb {
	case "screenshot":
		// Only the no-control-socket route reaches here (screenshotWithoutSocket): the Python CLI writes the PNG into a
		// private core directory and the core hands it to the caller as an artifact. The native route never uses it.
		path := service.FileArgument(c.Args, "path")
		if path == "" || path == "-" {
			return "", nil
		}
		if !filepath.IsAbs(path) {
			return "", errScreenshotArtifact
		}
		pattern = "shot-"
	case "multitouch":
		if c.InputFile == nil {
			return "", errors.New("gesture file is missing")
		}
		pattern = "gesture-"
	case "up", "relaunch":
		if c.InputFile == nil {
			return "", nil
		}
		pattern = "archive-"
	case "add", "test", "flow", "push-file":
		if c.InputFile == nil {
			return "", errArchiveInput
		}
		pattern = "archive-"
	default:
		return "", nil
	}
	work, err := b.privateDir(pattern)
	if err != nil {
		return "", err
	}
	var stageErr error
	switch c.Verb {
	case "multitouch":
		stageErr = b.gestures.run(ctx, c.Principal.UID, c.InputFile, func(ctx context.Context, input *os.File) error {
			return prepareGesture(ctx, work, input)
		})
	case "add", "test", "up", "relaunch":
		stageErr = stageInput(ctx, filepath.Join(work, "source.tar"), c.InputFile, wire.FDInDir, archiveLimit)
	case "flow":
		stageErr = stageInput(ctx, filepath.Join(work, "plan.yaml"), c.InputFile, wire.FDInFile, archiveLimit)
	case "push-file":
		if c.InputKind == wire.FDInDir {
			stageErr = stageInput(ctx, filepath.Join(work, "source.tar"), c.InputFile, wire.FDInDir, archiveLimit)
		} else {
			stageErr = stageInput(ctx, filepath.Join(work, "source.bin"), c.InputFile, wire.FDInFile, archiveLimit)
		}
		if stageErr == nil && c.InputApp != nil {
			app := filepath.Join(work, "app")
			if stageErr = os.Mkdir(app, 0o700); stageErr == nil {
				stageErr = stageInput(ctx, filepath.Join(app, "Info.plist"), c.InputApp, wire.FDInFile, appLimit)
			}
		}
	}
	if stageErr != nil {
		return work, stageErr
	}
	return work, nil
}

func (b *legacyBridge) privateDir(pattern string) (string, error) {
	root, err := privateRoot(b.r.State)
	if err != nil {
		return "", err
	}
	if checkErr := b.checkPrivateNamespaces(root); checkErr != nil {
		return "", checkErr
	}
	work, err := os.MkdirTemp(root, pattern)
	if err != nil {
		return "", fmt.Errorf("create private output directory: %w", err)
	}
	return work, nil
}

func (b *legacyBridge) checkPrivateNamespaces(root string) error {
	proc := b.procRoot
	if proc == "" {
		proc = "/proc"
	}
	return checkCoreIONamespaces(proc, root, os.Geteuid())
}

func privateRoot(stateDir string) (string, error) {
	state, err := filepath.EvalSymlinks(stateDir)
	if err != nil {
		return "", fmt.Errorf("resolve state directory: %w", err)
	}
	root := filepath.Join(state, "core-io")
	if mkdirErr := os.Mkdir(root, 0o700); mkdirErr != nil && !errors.Is(mkdirErr, os.ErrExist) {
		return "", fmt.Errorf("create private output root: %w", mkdirErr)
	}
	st, err := os.Lstat(root)
	if err != nil {
		return "", fmt.Errorf("inspect private output root: %w", err)
	}
	owner, ok := st.Sys().(*syscall.Stat_t)
	if !ok || !st.IsDir() || st.Mode() != os.ModeDir|0o700 || int(owner.Uid) != os.Getuid() {
		return "", errScreenshotArtifact
	}
	return root, nil
}

func sweepPrivateIO(state string, sessions hostfacts.SessionBook) error {
	root, err := privateRoot(state)
	if err != nil {
		return err
	}
	entries, err := os.ReadDir(root)
	if err != nil {
		return fmt.Errorf("list stale caller I/O: %w", err)
	}
	for _, entry := range entries {
		name := entry.Name()
		if !strings.HasPrefix(name, "shot-") && !strings.HasPrefix(name, "gesture-") && !strings.HasPrefix(name, "archive-") && !strings.HasPrefix(name, ".take-stage-") {
			continue
		}
		if removeErr := os.RemoveAll(filepath.Join(root, name)); removeErr != nil {
			return fmt.Errorf("remove stale caller I/O: %w", removeErr)
		}
	}
	return sweepRecordings(context.Background(), state, sessions)
}

func prepareGesture(ctx context.Context, work string, input *os.File) error {
	if err := stageInput(ctx, filepath.Join(work, "path.json"), input, wire.FDInFile, maxGestureBytes); err != nil {
		return err
	}
	body, err := os.ReadFile(filepath.Join(work, "path.json")) //nolint:gosec // core-owned quarantine
	if err != nil {
		return fmt.Errorf("read private gesture: %w", err)
	}
	return validateGesture(body)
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

func sendScreenshot(c *service.Call, dir string) error {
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

func artifactFailure(c *service.Call, started bool, err error) service.Outcome {
	var pathErr *os.PathError
	if c.Verb == "push-file" && errors.As(err, &pathErr) {
		err = errors.New("push-file could not access private storage")
	}
	_, _ = fmt.Fprintf(c.Stderr, "frostline: caller I/O failed: %v\n", err)
	return service.Outcome{Code: 125, Started: started}
}
