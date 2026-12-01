package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/domain/status"
	"frostline/ports"
)

// logBudgetBytes is how much of one log a call may read: the most a --grep read goes through (frostline_runs.GREP_BYTES) and a
// window beyond it.
const logBudgetBytes = 1 << 30

// logEntries bounds a folder listing of a log folder.
const logEntries = 16384

// sessionLister is a store that lists every session record, as the core's does.
type sessionLister interface {
	Sessions(ctx context.Context) (map[string]json.RawMessage, error)
}

// LogReads is `logs`' view of the host (ports.LogHost): the stored session records and run owners, the run folders, and the logs,
// which are opened through adapters/guest pinned beneath the state folder.
type LogReads struct {
	Book StateBook
	// State is the box's state folder, UID the service account that owns its folders and records.
	State string
	// Kit is the installed kit's folder, where the lab fixtures' secret values are.
	Kit string
	UID uint32
}

var _ ports.LogHost = (*LogReads)(nil)

// StateDir is the box's state folder.
func (h *LogReads) StateDir() string { return h.State }

// Session is the stored record of a device ("solo" for the solo session).
func (h *LogReads) Session(ctx context.Context, device string) ([]byte, error) {
	key := device
	if device == "solo" {
		key = SoloSessionKey
	} else if !deviceRE.MatchString(device) {
		return nil, fmt.Errorf("device name %q", device)
	}
	if h.Book == nil {
		return nil, ErrNoSessionBook
	}
	raw, found, err := h.Book.SessionDoc(ctx, key)
	if err != nil {
		return nil, fmt.Errorf("read host session: %w", err)
	}
	if !found {
		return nil, fmt.Errorf("session %s: %w", device, os.ErrNotExist)
	}
	return raw, nil
}

// Sessions are every stored session record by key.
func (h *LogReads) Sessions(ctx context.Context) (map[string][]byte, error) {
	lister, ok := h.Book.(sessionLister)
	if !ok {
		return nil, ErrNoSessionBook
	}
	docs, err := lister.Sessions(ctx)
	if err != nil {
		return nil, fmt.Errorf("read sessions: %w", err)
	}
	out := make(map[string][]byte, len(docs))
	for key, doc := range docs {
		out[key] = doc
	}
	return out, nil
}

// RunDoc is the store's document of that kind for a run.
func (h *LogReads) RunDoc(ctx context.Context, run string, kind ports.RunDocKind) ([]byte, bool, error) {
	if h.Book == nil {
		return nil, false, ErrNoSessionBook
	}
	doc, found, err := h.Book.RunDoc(ctx, run, kind)
	if err != nil {
		return nil, false, fmt.Errorf("run %s of %s: %w", kind, run, err)
	}
	return doc, found, nil
}

// RunOwner is the recorded owner of a run.
func (h *LogReads) RunOwner(ctx context.Context, run string) (string, error) {
	if h.Book == nil {
		return "", ErrNoOwnerBook
	}
	owner, found, err := h.Book.RunOwner(ctx, run)
	if err != nil {
		return "", fmt.Errorf("owner of run %s: %w", run, err)
	}
	if !found {
		return "", nil
	}
	return owner, nil
}

// launchBook is a store that keeps, beside a run's owner, which app-run folder its launch got, as the core's does.
type launchBook interface {
	RunLaunch(ctx context.Context, run string) (launch, device string, recorded time.Time, found bool, err error)
}

// RunLaunch is the app-run folder the store recorded for a run: STATE/demoapp-launch/r and the recorded id, never a path a
// record or a run folder spells. The folder must be there, pinned with no link on the way, and no younger than the record: one
// made since is another launch's under the same name. A filesystem that keeps no birth time answers none.
func (h *LogReads) RunLaunch(ctx context.Context, run string) (ports.RunLaunch, bool, error) {
	book, ok := h.Book.(launchBook)
	if !ok {
		return ports.RunLaunch{}, false, ErrNoOwnerBook
	}
	id, device, recorded, found, err := book.RunLaunch(ctx, run)
	if err != nil {
		return ports.RunLaunch{}, false, fmt.Errorf("launch of run %s: %w", run, err)
	}
	if !found || !plainName(id) {
		return ports.RunLaunch{}, false, nil
	}
	dir := model.NewGuestPath(filepath.Join(h.State, "demoapp-launch", "r", id))
	pinnedDir, err := h.folder(ctx, dir)
	if err != nil {
		// gone, a link, a file, another account's: no folder of this launch, and nothing that tells such a run from a missing one
		if cut := ctx.Err(); cut != nil {
			return ports.RunLaunch{}, false, fmt.Errorf("launch of run %s: %w", run, cut)
		}
		return ports.RunLaunch{}, false, nil
	}
	defer func() { _ = pinnedDir.Close() }()
	born, known, err := pinnedDir.Born()
	if err != nil {
		return ports.RunLaunch{}, false, fmt.Errorf("age of app run %s: %w", id, err)
	}
	if !known || born.After(recorded) {
		return ports.RunLaunch{}, false, nil
	}
	return ports.RunLaunch{AppRun: dir, Device: device}, true, nil
}

// runsFolder pins the box's runs folder: beneath the pinned state folder, no link on the way, the service account's own.
func (h *LogReads) runsFolder(ctx context.Context) (*os.File, error) {
	if !filepath.IsAbs(h.State) || filepath.Clean(h.State) != h.State || h.State == "/" {
		return nil, errOutsideState
	}
	fd, err := openControlDirectory(ctx, model.NewHostPath(h.State))
	if err != nil {
		return nil, fmt.Errorf("pin state: %w", err)
	}
	state := os.NewFile(uintptr(fd), h.State) //nolint:gosec // the pinned descriptor
	defer func() { _ = state.Close() }()
	return openShotDirectory(state, "runs", h.UID)
}

// Runs lists the run folders, newest first.
func (h *LogReads) Runs(ctx context.Context) ([]ports.LogRun, error) {
	runs, err := h.runsFolder(ctx)
	if err != nil {
		return nil, err
	}
	defer func() { _ = runs.Close() }()
	entries, err := runs.ReadDir(-1)
	if err != nil {
		return nil, fmt.Errorf("list runs: %w", err)
	}
	var out []ports.LogRun
	for _, e := range entries {
		var st unix.Stat_t
		// the folder itself, never what a link in its place points at
		if strings.HasPrefix(e.Name(), ".") || unix.Fstatat(int(runs.Fd()), e.Name(), &st, unix.AT_SYMLINK_NOFOLLOW) != nil ||
			st.Mode&unix.S_IFMT != unix.S_IFDIR {
			continue
		}
		out = append(out, ports.LogRun{Name: e.Name(), Changed: float64(st.Mtim.Nano()) / 1e9})
	}
	slices.SortStableFunc(out, func(a, b ports.LogRun) int {
		switch {
		case a.Changed > b.Changed:
			return -1
		case a.Changed < b.Changed:
			return 1
		}
		return strings.Compare(a.Name, b.Name)
	})
	return out, nil
}

// RunExists says name is a folder of the box's runs.
func (h *LogReads) RunExists(ctx context.Context, name string) (bool, error) {
	runs, err := h.runsFolder(ctx)
	if err != nil {
		return false, err
	}
	defer func() { _ = runs.Close() }()
	dir, err := openShotDirectory(runs, name, h.UID)
	if err != nil {
		if errors.Is(err, syscall.ENOENT) || errors.Is(err, syscall.ENOTDIR) || errors.Is(err, syscall.ELOOP) || errors.Is(err, errShotDirectory) {
			return false, nil
		}
		return false, err
	}
	_ = dir.Close()
	return true, nil
}

// folder pins a folder beneath the state folder.
func (h *LogReads) folder(ctx context.Context, dir model.GuestPath) (*guest.Directory, error) {
	if !filepath.IsAbs(h.State) || filepath.Clean(h.State) != h.State || h.State == "/" {
		return nil, errOutsideState
	}
	root := model.NewHostPath(h.State)
	fd, err := openControlDirectory(ctx, root)
	if err != nil {
		return nil, fmt.Errorf("pin state: %w", err)
	}
	state := os.NewFile(uintptr(fd), h.State) //nolint:gosec // the pinned descriptor
	defer func() { _ = state.Close() }()
	d, err := guest.OpenPath(ctx, state, root, dir, h.UID)
	if err != nil {
		return nil, fmt.Errorf("pin log folder: %w", err)
	}
	return d, nil
}

// Entries lists a log folder.
func (h *LogReads) Entries(ctx context.Context, dir model.GuestPath) ([]ports.LogEntry, error) {
	d, err := h.folder(ctx, dir)
	if err != nil {
		return nil, err
	}
	defer func() { _ = d.Close() }()
	listed, err := d.List(ctx, &guest.Budget{Entries: logEntries})
	if err != nil {
		return nil, fmt.Errorf("list log folder: %w", err)
	}
	out := make([]ports.LogEntry, len(listed))
	for i, e := range listed {
		out[i] = ports.LogEntry{Name: e.Name, Regular: e.Type.IsRegular()}
	}
	return out, nil
}

// pinned is a guest log, as the logs verb reads it.
type pinned struct{ *guest.Log }

// Identity is the log's device and inode.
func (p pinned) Identity() (device, inode uint64) {
	id := p.Log.Identity()
	return id.Device, id.Inode
}

// Open pins one log of a folder.
func (h *LogReads) Open(ctx context.Context, dir model.GuestPath, name string) (ports.LogFile, error) {
	d, err := h.folder(ctx, dir)
	if err != nil {
		return nil, err
	}
	defer func() { _ = d.Close() }()
	log, err := d.OpenLog(ctx, &guest.Budget{Logs: 1, Bytes: logBudgetBytes}, name)
	if err != nil {
		return nil, fmt.Errorf("open log: %w", err)
	}
	return pinned{log}, nil
}

// Where is the recorded path of a log in a folder.
func (h *LogReads) Where(dir model.GuestPath, name string) string { return guest.Describe(dir, name) }

// LaunchAlias says STATE/launch is a link to STATE/demoapp-launch, the name the CLI prints the runner's app runs under.
func (h *LogReads) LaunchAlias(ctx context.Context) bool {
	if !filepath.IsAbs(h.State) || filepath.Clean(h.State) != h.State || h.State == "/" {
		return false
	}
	fd, err := openControlDirectory(ctx, model.NewHostPath(h.State))
	if err != nil {
		return false
	}
	defer func() { _ = syscall.Close(fd) }()
	buf := make([]byte, 64)
	n, err := unix.Readlinkat(fd, "launch", buf)
	return err == nil && string(buf[:n]) == "demoapp-launch"
}

// Liveness is what the host knows of a session's supervisor.
func (h *LogReads) Liveness(pid int, id string) status.Liveness { return SupervisorLiveness(pid, id) }

// Secrets are the secret values of the lab fixtures (stack/scoreboard/fixtures/**/secrets.json, string values), which a lab box has
// and an ordinary kit does not.
func (h *LogReads) Secrets() [][]byte {
	root := filepath.Join(h.Kit, "stack", "scoreboard", "fixtures")
	var out [][]byte
	_ = filepath.WalkDir(root, func(p string, e fs.DirEntry, err error) error {
		if err != nil || e.IsDir() || e.Name() != "secrets.json" {
			return nil //nolint:nilerr // a fixture that cannot be read adds no secret
		}
		raw, readErr := readBounded(p, 1<<20)
		if readErr != nil {
			return nil //nolint:nilerr // a fixture that cannot be read adds no secret
		}
		var fields map[string]json.RawMessage
		if json.Unmarshal(raw, &fields) != nil {
			return nil //nolint:nilerr // a fixture that is no object adds no secret
		}
		for _, v := range fields {
			var s string
			if json.Unmarshal(v, &s) == nil && s != "" {
				out = append(out, []byte(s))
			}
		}
		return nil
	})
	return out
}
