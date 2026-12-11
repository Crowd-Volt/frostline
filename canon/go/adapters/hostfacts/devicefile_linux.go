package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"frostline/adapters/guest"
)

// errDeviceFile is a run file refused by readDeviceFile's rules.
var errDeviceFile = errors.New("run file refused")

// deviceFileReads is how many times readDeviceFile reads a file that changed while it was read (SEC-2630 L1: a launcher still
// appending its lines). Every other refusal is final at once.
const deviceFileReads = 3

// readDeviceFile reads path, a run's file a device can write (launch.stdout, app.stdout, unit-cgroup.json), beneath the state
// folder state with the guest-file rules of #2516/#2530 (#2605). Each folder from state to the file is walked without
// following a link or crossing a mount, and each is uid's and writable only by uid (or by the reader's own group).
// The file must be a regular file with one link, owned by uid, on that folder's filesystem, at most limit bytes (a larger
// one is refused, not cut short) and unchanged while it is read (one that changed is read again, deviceFileReads reads in
// all). It is opened by its pinned inode without waiting, so a FIFO or a device is refused without ever being opened for
// reading.
func readDeviceFile(ctx context.Context, state string, uid uint32, path string, limit int64) ([]byte, error) {
	state = filepath.Clean(state)
	rel, err := filepath.Rel(state, path)
	if err != nil || !filepath.IsAbs(path) || filepath.Clean(path) != path || !filepath.IsLocal(rel) || filepath.Dir(rel) == "." {
		return nil, fmt.Errorf("%w: %s is not in a folder beneath the state folder", errDeviceFile, path)
	}
	anchor, err := os.Open(state) //nolint:gosec // the host's configured state folder
	if err != nil {
		return nil, fmt.Errorf("open the state folder: %w", err)
	}
	defer func() { _ = anchor.Close() }()
	parts := strings.Split(filepath.Dir(rel), "/")
	for i := 1; i < len(parts); i++ { // each folder above the file's own
		above, pinErr := pinRunFolder(ctx, anchor, state, filepath.Join(parts[:i]...), uid)
		if pinErr != nil {
			return nil, pinErr
		}
		_ = above.Close()
	}
	dir, err := pinRunFolder(ctx, anchor, state, filepath.Dir(rel), uid)
	if err != nil {
		return nil, err
	}
	defer func() { _ = dir.Close() }()
	snapshot, err := readUnchanged(func() (guest.Snapshot, error) { return dir.ReadFile(ctx, filepath.Base(rel), limit) })
	if err != nil {
		return nil, fmt.Errorf("%w: %s: %w", errDeviceFile, path, err)
	}
	data, err := io.ReadAll(snapshot.Reader())
	if err != nil {
		return nil, fmt.Errorf("copy %s: %w", path, err)
	}
	return data, nil
}

// readUnchanged calls read again while it answers guest.ErrChanged, deviceFileReads calls in all, and answers the last call.
func readUnchanged(read func() (guest.Snapshot, error)) (guest.Snapshot, error) {
	snapshot, err := read()
	for try := 1; try < deviceFileReads && errors.Is(err, guest.ErrChanged); try++ {
		snapshot, err = read()
	}
	return snapshot, err
}

// pinRunFolder pins folder (relative to the state folder anchor) by guest.Open's walk, refused unless uid's and writable only by
// uid (or by the reader's own group).
func pinRunFolder(ctx context.Context, anchor *os.File, state, folder string, uid uint32) (*guest.Directory, error) {
	dir, err := guest.Open(ctx, anchor, folder, uid)
	if err != nil {
		return nil, fmt.Errorf("%w: %s: %w", errDeviceFile, filepath.Join(state, folder), err)
	}
	if !dir.Exclusive() {
		_ = dir.Close()
		return nil, fmt.Errorf("%w: %s is writable by others", errDeviceFile, filepath.Join(state, folder))
	}
	return dir, nil
}

// inRuns says run is a run folder: a direct child of STATE/runs, named by its clean absolute path.
func inRuns(state, run string) bool {
	return run != "" && filepath.IsAbs(run) && filepath.Clean(run) == run && filepath.Dir(run) == filepath.Join(state, "runs")
}
