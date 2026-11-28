package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/adapters/sqlite"
	"frostline/internal/statelayout"
	"frostline/internal/strictjson"
	"frostline/service"
)

// legacySessionFile is one session.json found by the import, with the lock that guards it and why it was not taken.
type legacySessionFile struct {
	lock   *os.File
	err    error
	device string
	path   string
}

// quarantineSuffix names a session.json the store did not take, beside where it was (frostline doctor counts them).
const quarantineSuffix = ".not-imported"

var errAfterImport = errors.New("an older kit wrote it after the import (a rollback): the store is the only authority")

// importLegacySessions moves an older kit's session records into the store, once: every devices/NAME/session.json and the
// solo session.json (each under its LAUNCH.lock, like the owner import) and every runs/ID/boot.json, in one transaction that
// also marks the import done; then it deletes the session.json files it took (boot.json stays: it is the run's evidence
// projection) and moves any it could not take aside (quarantine). A session.json found after that was written by an older
// kit that a rollback brought back: it is never read into the store, and is moved aside the same way, so no later reader
// trusts it. At every start, none of this runs while a session an older kit started is live (olderKit.live; root ruling 5):
// that supervisor goes on writing its file, and nothing would read it again. It returns how many records it moved into the store.
func importLegacySessions(ctx context.Context, store *sqlite.Store, state string, kit *olderKit) (int, error) {
	done, err := store.LegacySessionsImported(ctx)
	if err != nil {
		return 0, err
	}
	agent := statelayout.AgentRoot(state)
	var files []legacySessionFile
	defer func() {
		for _, f := range files {
			if f.lock != nil {
				_ = f.lock.Close()
			}
		}
	}()
	var records []sqlite.SessionImport
	var live []string
	add := func(key, run, path string, lock *os.File) {
		rerr := errAfterImport
		if !done {
			var body []byte
			if body, rerr = readLegacySession(path); rerr == nil {
				records = append(records, sqlite.SessionImport{Key: key, Run: run, Doc: body})
			} else {
				slog.Warn("session record not imported", "path", path, "err", rerr)
			}
		}
		if run == "" {
			files = append(files, legacySessionFile{lock: lock, path: path, device: key, err: rerr})
			if kit.live(path) {
				live = append(live, path)
			}
		} else if lock != nil {
			_ = lock.Close()
		}
	}
	if _, lerr := os.Lstat(filepath.Join(agent, "session.json")); lerr == nil {
		add(sqlite.SoloSession, "", filepath.Join(agent, "session.json"), lockDevice(filepath.Join(state, "LAUNCH.lock")))
	}
	devices, derr := os.ReadDir(filepath.Join(agent, "devices"))
	if derr != nil && !errors.Is(derr, os.ErrNotExist) {
		return 0, fmt.Errorf("list devices: %w", derr)
	}
	for _, e := range devices {
		path := filepath.Join(agent, "devices", e.Name(), "session.json")
		if !e.IsDir() || sqlite.ValidSessionKey(e.Name()) != nil {
			continue
		}
		if _, lerr := os.Lstat(path); lerr == nil {
			add(e.Name(), "", path, lockDevice(filepath.Join(agent, "devices", e.Name(), "LAUNCH.lock")))
		}
	}
	var runs []os.DirEntry
	if !done { // boot.json stays where it is, as evidence: only the first import reads it
		var rerr error
		if runs, rerr = os.ReadDir(filepath.Join(state, "runs")); rerr != nil && !errors.Is(rerr, os.ErrNotExist) {
			return 0, fmt.Errorf("list runs: %w", rerr)
		}
	}
	for _, e := range runs {
		path := filepath.Join(state, "runs", e.Name(), "boot.json")
		if !e.IsDir() || sqlite.ValidBootRun(e.Name()) != nil {
			continue
		}
		if _, lerr := os.Lstat(path); lerr == nil {
			add("", e.Name(), path, nil)
		}
	}
	if len(live) > 0 {
		return 0, fmt.Errorf("a session an older kit started may still be live, so the core does not start and nothing is "+
			"imported: %s. Start the core again once that device has ended; if no device is running, delete the file",
			strings.Join(live, ", "))
	}
	if !done {
		if imported, ierr := store.ImportLegacySessions(ctx, records); ierr != nil || !imported {
			return 0, ierr
		}
	}
	for _, f := range files {
		if f.err != nil {
			if to, qerr := quarantine(f.path); qerr != nil {
				slog.Warn("session record not imported and left in place (never read again)", "path", f.path, "why", f.err, "err", qerr)
			} else {
				slog.Warn("session record not imported: kept aside", "device", f.device, "kept", to, "why", f.err)
			}
		} else if rmErr := os.Remove(f.path); rmErr != nil && !errors.Is(rmErr, os.ErrNotExist) {
			slog.Warn("imported session.json not removed (never read again)", "path", f.path, "err", rmErr)
		}
	}
	return len(records), nil
}

// quarantine moves a record the import could not take to a new name beside it, never over an earlier one.
func quarantine(path string) (string, error) {
	to := path + quarantineSuffix
	err := os.Link(path, to) // unlike a rename, a link refuses a name that is taken
	for n := 1; errors.Is(err, os.ErrExist) && n < 100; n++ {
		to = path + quarantineSuffix + "." + strconv.Itoa(n)
		err = os.Link(path, to)
	}
	if err == nil {
		err = os.Remove(path)
	}
	if err != nil {
		return "", fmt.Errorf("quarantine: %w", err)
	}
	return to, nil
}

// legacyJudgeBytes bounds the read that judges a record: past the store's cap, which a long-lived record can pass.
const legacyJudgeBytes = 16 << 20

// notJSON matches the numbers Python's json writes and JSON does not have.
var notJSON = regexp.MustCompile(`-?\bInfinity\b|\bNaN\b`)

// An up that has not recorded its supervisor yet is this old at most (service.Judge's 600 s), and its clock this far ahead.
const (
	unspawnedAgeS   = 600.0
	unspawnedAheadS = 60.0
)

// olderKit is what a session.json an older kit left is judged against: this boot, the service user, and the kits installed
// at Home. Device code can write the state tree, and a record judged live keeps the core from starting, so this is
// narrower than service.Judge: anything that does not match is stale.
type olderKit struct {
	Now    time.Time
	Procfs string
	BootID string
	Home   string // frostline-core's --home
	UID    uint32 // the service user
}

// live reports whether the record at path can be a running session. It reads it as the older kit could: a record the store
// would refuse is still a live session while its supervisor is.
func (k *olderKit) live(path string) bool {
	b, err := readStateFile(path, legacyJudgeBytes)
	if err != nil {
		return false
	}
	var r service.SessionRecord
	if json.Unmarshal(notJSON.ReplaceAll(b, []byte("null")), &r) != nil || r.State == "ended" || r.State == "failed" ||
		(r.BootID != "" && k.BootID != "" && r.BootID != k.BootID) {
		return false
	}
	if r.SupervisorPID > 0 {
		return k.supervises(r.SupervisorPID, r.ID)
	}
	var up float64
	if json.Unmarshal(r.TUp, &up) != nil {
		return false
	}
	age := float64(k.Now.UnixNano())/1e9 - up
	return age >= -unspawnedAheadS && age <= unspawnedAgeS
}

// supervises is true when pid is the service user's process and runs a kit's `frostline.py _supervise id`: as python's
// script (frostline_commands/up_effects.py, and the resident worker's resume), or parked in that kit's resident worker.
func (k *olderKit) supervises(pid int, id string) bool {
	proc := filepath.Join(k.Procfs, strconv.Itoa(pid))
	status, err := os.ReadFile(filepath.Join(proc, "status")) //nolint:gosec // under /proc
	if err != nil || !realUIDIs(string(status), k.UID) {
		return false
	}
	b, err := os.ReadFile(filepath.Join(proc, "cmdline")) //nolint:gosec // under /proc
	if err != nil {
		return false
	}
	argv := strings.Split(strings.TrimSuffix(string(b), "\x00"), "\x00")
	for i := 1; i+2 < len(argv); i++ {
		tools, isCLI := strings.CutSuffix(argv[i], "/frostline.py")
		root, inTools := strings.CutSuffix(tools, "/stack/tools")
		if !isCLI || !inTools || argv[i+1] != "_supervise" || argv[i+2] != id || !k.installed(root) {
			continue
		}
		if argv[0] == tools+"/resident-worker" {
			return slices.Contains(argv[:i], "--")
		}
		return strings.HasPrefix(filepath.Base(argv[0]), "python") &&
			!slices.ContainsFunc(argv[1:i], func(a string) bool { return a != "-B" && a != "-I" })
	}
	return false
}

// installed is true when root is a kit of this install: Home, what it links to, or a kit beside that one in PREFIX-kits
// (install.sh's versioned kits).
func (k *olderKit) installed(root string) bool {
	if !filepath.IsAbs(root) || filepath.Clean(root) != root {
		return false
	}
	home := filepath.Clean(k.Home)
	homes := []string{home}
	if to, err := filepath.EvalSymlinks(home); err == nil {
		homes = append(homes, to)
	}
	return slices.ContainsFunc(homes, func(h string) bool {
		prefix, versioned := strings.CutSuffix(filepath.Dir(h), "-kits")
		return root == h || filepath.Dir(root) == h+"-kits" ||
			versioned && (root == prefix || filepath.Dir(root) == filepath.Dir(h))
	})
}

// realUIDIs reads the real uid from a /proc status file.
func realUIDIs(status string, uid uint32) bool {
	for line := range strings.Lines(status) {
		if rest, ok := strings.CutPrefix(line, "Uid:"); ok {
			f := strings.Fields(rest)
			return len(f) > 0 && f[0] == strconv.FormatUint(uint64(uid), 10)
		}
	}
	return false
}

// readStateFile reads a state-tree file: a regular file, no link, at most limit bytes.
func readStateFile(path string, limit int) ([]byte, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0) //nolint:gosec // under the state folder
	if err != nil {
		return nil, fmt.Errorf("open: %w", err)
	}
	defer func() { _ = f.Close() }()
	if st, serr := f.Stat(); serr != nil || !st.Mode().IsRegular() {
		return nil, errors.New("not a regular file")
	}
	b, err := io.ReadAll(io.LimitReader(f, int64(limit)+1))
	if err != nil || len(b) > limit {
		return nil, errors.New("unreadable or too big")
	}
	return b, nil
}

// readLegacySession reads one session.json or boot.json: a regular file, no link, a JSON object, at most MaxSessionDoc bytes.
func readLegacySession(path string) ([]byte, error) {
	b, err := readStateFile(path, sqlite.MaxSessionDoc)
	if err != nil {
		return nil, err
	}
	if len(b) == 0 || strictjson.Validate(b) != nil || b[0] != '{' {
		return nil, errors.New("not a JSON object")
	}
	return b, nil
}
