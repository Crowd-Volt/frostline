package hostfacts

import (
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"

	"frostline/adapters/guest/validated"
)

var errShotDirectory = errors.New("untrusted screenshot directory")

// SaveScreenshot writes a checked image to the active run's host-owned shots directory.
func (s *ObservationSession) SaveScreenshot(ctx context.Context, sample *PNGSample) (string, error) {
	image, valid := sample.Image.Value()
	source := image.Source()
	if !valid || source.Size <= 0 || sample.Receipt.Identity != s.identity ||
		!source.Captured.Equal(sample.Receipt.CapturedAt) {
		return "", errShotDirectory
	}
	run := string(s.session.ID)
	if !filepath.IsLocal(run) || run == "." || filepath.Base(run) != run {
		return "", errShotDirectory
	}

	root, err := os.Open(s.state)
	if err != nil {
		return "", fmt.Errorf("open host state: %w", err)
	}
	defer func() { _ = root.Close() }()
	runs, err := openShotDirectory(root, "runs", s.uid)
	if err != nil {
		return "", err
	}
	defer func() { _ = runs.Close() }()
	runDir, err := openShotDirectory(runs, run, s.uid)
	if err != nil {
		return "", err
	}
	defer func() { _ = runDir.Close() }()
	if mkdirErr := syscall.Mkdirat(int(runDir.Fd()), "shots", 0o755); mkdirErr != nil && !errors.Is(mkdirErr, syscall.EEXIST) {
		return "", fmt.Errorf("create run screenshot directory: %w", mkdirErr)
	}
	shots, err := openShotDirectory(runDir, "shots", s.uid)
	if err != nil {
		return "", err
	}
	defer func() { _ = shots.Close() }()
	if checkErr := s.Check(ctx); checkErr != nil {
		return "", checkErr
	}

	stamp := source.Captured.Format("150405")
	name := fmt.Sprintf("%s-%03d.png", stamp, source.Captured.Nanosecond()/1_000_000)
	if sample.Receipt.Scale > 0 {
		name = stamp + "-native.png"
	}
	if err := writeShot(ctx, shots, name, &image, sample.Receipt.Scale > 0); err != nil {
		return "", err
	}
	return filepath.Join(s.state, "runs", run, "shots", name), nil
}

func openShotDirectory(parent *os.File, name string, uid uint32) (*os.File, error) {
	if !plainName(name) {
		return nil, errShotDirectory
	}
	fd, err := syscall.Openat(int(parent.Fd()), name, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_DIRECTORY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("pin screenshot directory: %w", err)
	}
	var st syscall.Stat_t
	if statErr := syscall.Fstat(fd, &st); statErr != nil || !trustedDirectory(&st, uid) {
		_ = syscall.Close(fd)
		return nil, errShotDirectory
	}
	return os.NewFile(uintptr(fd), name), nil
}

// trustedDirectory is the host's rule for a directory it pins: owned by the
// host user, never writable by others, and writable by a group only when that
// is the process's own group. The service's agent directories are group
// writable by its group (mode 0775), and ReadControlSession applies the same
// rule to the session record that sits in them.
func trustedDirectory(st *syscall.Stat_t, uid uint32) bool {
	return st.Uid == uid && st.Mode&0o002 == 0 && (st.Mode&0o020 == 0 || int64(st.Gid) == int64(os.Getegid()))
}

func writeShot(ctx context.Context, dir *os.File, name string, image *validated.PNG, replace bool) error {
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("save screenshot: %w", err)
	}
	directory := int(dir.Fd())
	stage := ".shot-" + rand.Text()
	fd, err := syscall.Openat(directory, stage, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o644)
	if err != nil {
		return fmt.Errorf("create run screenshot: %w", err)
	}
	defer func() { _ = syscall.Unlinkat(directory, stage) }()
	file := os.NewFile(uintptr(fd), stage)
	written, writeErr := io.Copy(file, image.Reader())
	if err = errors.Join(writeErr, file.Close()); err != nil || written != image.Source().Size {
		return fmt.Errorf("save screenshot: %w", errors.Join(err, io.ErrShortWrite))
	}
	if ctxErr := ctx.Err(); ctxErr != nil {
		return fmt.Errorf("save screenshot: %w", ctxErr)
	}
	flags := uint(unix.RENAME_NOREPLACE)
	if replace {
		flags = 0
	}
	if publishErr := unix.Renameat2(directory, stage, directory, name, flags); publishErr != nil {
		return fmt.Errorf("publish run screenshot: %w", publishErr)
	}
	return nil
}

// plainName says whether name is one plain path element: not empty, not . or .., no slash and no NUL (REVIEW-1605 r3:
// "../../devices/p/frames" reached a guest folder through a host helper).
func plainName(name string) bool {
	return name != "" && name != "." && name != ".." && !strings.ContainsAny(name, "/\x00")
}

// SaveEvidence writes one file under the run's expect folder, which is created when it is missing, and returns the path it has on the
// host: the picture and tree of a failed expectation. The run folder is pinned the way SaveScreenshot pins it.
func (s *ObservationSession) SaveEvidence(name string, body []byte) (string, error) {
	run := string(s.session.ID)
	if !filepath.IsLocal(run) || run == "." || filepath.Base(run) != run || !plainName(name) {
		return "", errShotDirectory
	}
	root, err := os.Open(s.state)
	if err != nil {
		return "", fmt.Errorf("open host state: %w", err)
	}
	defer func() { _ = root.Close() }()
	runs, err := openShotDirectory(root, "runs", s.uid)
	if err != nil {
		return "", err
	}
	defer func() { _ = runs.Close() }()
	runDir, err := openShotDirectory(runs, run, s.uid)
	if err != nil {
		return "", err
	}
	defer func() { _ = runDir.Close() }()
	if mkdirErr := syscall.Mkdirat(int(runDir.Fd()), "expect", 0o755); mkdirErr != nil && !errors.Is(mkdirErr, syscall.EEXIST) {
		return "", fmt.Errorf("create the run's expect folder: %w", mkdirErr)
	}
	dir, err := openShotDirectory(runDir, "expect", s.uid)
	if err != nil {
		return "", err
	}
	defer func() { _ = dir.Close() }()
	fd := int(dir.Fd())
	stage := ".expect-" + rand.Text()
	staged, err := syscall.Openat(fd, stage, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o644)
	if err != nil {
		return "", fmt.Errorf("stage evidence: %w", err)
	}
	defer func() { _ = syscall.Unlinkat(fd, stage) }()
	file := os.NewFile(uintptr(staged), stage)
	_, writeErr := file.Write(body)
	if err = errors.Join(writeErr, file.Close()); err != nil {
		return "", fmt.Errorf("stage evidence: %w", err)
	}
	if err = syscall.Renameat(fd, stage, fd, name); err != nil {
		return "", fmt.Errorf("publish evidence: %w", err)
	}
	return filepath.Join(s.state, "runs", run, "expect", name), nil
}
