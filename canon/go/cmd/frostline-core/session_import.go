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
	"strconv"
	"strings"
	"syscall"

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

// quarantineSuffix names a session.json the import could not take, beside where it was (frostline doctor lists them).
const quarantineSuffix = ".not-imported"

// importLegacySessions moves an older kit's session records into the store, once: every devices/NAME/session.json and the
// solo session.json (each under its LAUNCH.lock, like the owner import) and every runs/ID/boot.json, in one transaction that
// also marks the import done; then it deletes the session.json files it took (boot.json stays: it is the run's evidence
// projection) and moves any it could not take aside (quarantine). It never runs while a session an older kit started is
// live (root ruling 5): that supervisor goes on writing its file, and nothing would read it again. A file that appears
// later is never read: the store is the only authority. It returns how many records it moved.
func importLegacySessions(ctx context.Context, store *sqlite.Store, state string, judge service.Judge) (int, error) {
	done, err := store.LegacySessionsImported(ctx)
	if err != nil || done {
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
		body, rerr := readLegacySession(path)
		if rerr == nil {
			records = append(records, sqlite.SessionImport{Key: key, Run: run, Doc: body})
		} else {
			slog.Warn("session record not imported", "path", path, "err", rerr)
		}
		if run == "" {
			files = append(files, legacySessionFile{lock: lock, path: path, device: key, err: rerr})
			if legacyLive(path, judge) {
				live = append(live, key)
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
	runs, rerr := os.ReadDir(filepath.Join(state, "runs"))
	if rerr != nil && !errors.Is(rerr, os.ErrNotExist) {
		return 0, fmt.Errorf("list runs: %w", rerr)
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
		return 0, fmt.Errorf("sessions an older kit started are still live (%s), so none is imported: roll back to that kit, "+
			"run `frostline down --all`, then upgrade", strings.Join(live, ", "))
	}
	imported, err := store.ImportLegacySessions(ctx, records)
	if err != nil || !imported {
		return 0, err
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

// legacyLive judges an older kit's record as that kit did (service.Judge), reading it as that kit could: a record the
// store would refuse is still a live session while its supervisor is.
func legacyLive(path string, judge service.Judge) bool {
	b, err := readStateFile(path, legacyJudgeBytes)
	if err != nil {
		return false
	}
	var r service.SessionRecord
	if json.Unmarshal(notJSON.ReplaceAll(b, []byte("null")), &r) != nil || r.State == "ended" || r.State == "failed" {
		return false
	}
	return judge.Judge(&r) == service.Alive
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
