package main

import (
	"errors"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	"frostline/adapters/legacy"
	"frostline/service"
)

func TestSecondArchiveCannotCrossFloorBeforeQuarantine(t *testing.T) {
	state := t.TempDir()
	b := legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state}}
	b.archives.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor + 300000, inodes: archiveInodeFloor + 1000}, 4096, nil
	}
	// A separate authenticated UID has an outstanding reservation.
	must(t, b.archives.reserve(t.Context(), state, "alice", 1000, 512))
	defer b.archives.release(1000)
	path := filepath.Join(t.TempDir(), "input.tar")
	must(t, os.WriteFile(path, make([]byte, 512), 0o600))
	source, err := os.Open(path) //nolint:gosec // test input
	must(t, err)
	defer func() { _ = source.Close() }()
	var stderr strings.Builder
	c := archiveTestCall(t, source, io.Discard, &stderr)
	c.Principal.UID = 1001
	c.Principal.Account = "bob"
	out := b.Run(t.Context(), c)
	if out.Started || out.Code != 125 || !strings.Contains(stderr.String(), errArchiveSpace.Error()) {
		t.Fatalf("second upload was not refused at admission: %+v %q", out, stderr.String())
	}
	if _, inspectErr := os.Lstat(filepath.Join(state, "core-io")); !errors.Is(inspectErr, os.ErrNotExist) {
		t.Fatalf("second upload wrote to staging: %v", inspectErr)
	}
}

func TestArchiveInstalledAppsCountAgainstCaller(t *testing.T) {
	state := t.TempDir()
	dir := filepath.Join(state, "apps", "alice", "Existing.app")
	must(t, os.MkdirAll(dir, 0o700))
	path := filepath.Join(dir, "large")
	must(t, os.WriteFile(path, nil, 0o600))
	must(t, os.Truncate(path, archiveUIDBytes))
	b := archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}}
	if err := b.reserve(t.Context(), state, "alice", 1000, 512); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("installed app wasn't charged: %v", err)
	}
}

func archiveTestCall(t *testing.T, input *os.File, stdout, stderr io.Writer) *service.Call {
	t.Helper()
	args, err := service.SchemaDecoders(catalog())["add"]([]byte(`{"source":"/Sample.app"}`))
	must(t, err)
	return &service.Call{Verb: "add", InputFile: input, Stdout: stdout, Stderr: stderr, Args: args}
}

func TestKilledInstallerLeavesNoCallStaging(t *testing.T) {
	state := t.TempDir()
	script := filepath.Join(state, "frostline")
	body := "#!/bin/sh\nmkdir -p \"$FROSTLINE_CORE_IO_DIR/install\"\n" +
		"echo partial > \"$FROSTLINE_CORE_IO_DIR/install/unfinished\"\n" +
		"kill -KILL $$\n"
	must(t, os.WriteFile(script, []byte(body), 0o600))
	must(t, os.Chmod(script, 0o700)) //nolint:gosec // private test executable
	b := legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: script}}
	b.archives.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}
	path := filepath.Join(state, "input.tar")
	must(t, os.WriteFile(path, make([]byte, 512), 0o600))
	source, err := os.Open(path) //nolint:gosec // test input
	must(t, err)
	defer func() { _ = source.Close() }()
	c := archiveTestCall(t, source, io.Discard, io.Discard)
	c.Principal.UID = 1000
	if out := b.Run(t.Context(), c); !out.Started || out.Code != 137 {
		t.Fatalf("installer did not die after writing scratch: %+v", out)
	}
	dir, err := os.ReadDir(filepath.Join(state, "core-io"))
	must(t, err)
	if len(dir) != 0 {
		t.Fatalf("killed installer left scratch: %v", dir)
	}
	must(t, b.archives.reserve(t.Context(), state, "alice", c.Principal.UID, 512))
	b.archives.release(c.Principal.UID)
}

func TestPushChargesAppDataOnlyToItsOwnerAndChecksFreeSpace(t *testing.T) {
	state := t.TempDir()
	dir := filepath.Join(state, "appdata", "@alice@alice-2", "app", "home")
	must(t, os.MkdirAll(dir, 0o700))
	path := filepath.Join(dir, "large")
	must(t, os.WriteFile(path, nil, 0o600))
	must(t, os.Truncate(path, archiveBoxBytes))
	free := archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}
	b := archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
		return free, 4096, nil
	}}
	if err := b.reservePush(t.Context(), state, "alice", 1000, 1, 1); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("saved app data was not charged to its owner: %v", err)
	}
	for _, account := range []string{"bob", "al", ""} {
		must(t, b.reservePush(t.Context(), state, account, 1001, 1, 1))
		b.release(1001)
	}
	must(t, os.Truncate(path, archiveUIDBytes-8*4096))
	if _, err := accountAppDataUsage(t.Context(), filepath.Join(state, "appdata"), "alice", 4096); err != nil {
		t.Fatalf("precondition: saved data exceeds its own cap: %v", err)
	}
	if err := b.reservePush(t.Context(), state, "alice", 1000, 3*4096, 1); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("saved app data was not combined with the pending upload: %v", err)
	}
	free.bytes = archiveDiskFloor
	if err := b.reservePush(t.Context(), state, "bob", 1001, 1, 1); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("push ignored actual free-space floor: %v", err)
	}
}

func TestPushQuarantinesAndReleasesOnExit(t *testing.T) {
	state := t.TempDir()
	script := filepath.Join(state, "frostline")
	payload := []byte("#!/bin/sh\nset -eu\ntest \"$(cat \"$FROSTLINE_CORE_IO_DIR/source.bin\")\" = fixture\nkill -KILL $$\n")
	must(t, os.WriteFile(script, payload, 0o600))
	must(t, os.Chmod(script, 0o700)) //nolint:gosec // private test wrapper
	var b legacyBridge
	b.procRoot = hostProcFixture(t)
	b.r = &legacy.Runner{State: state, Wrapper: script}
	b.archives.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}
	path := filepath.Join(t.TempDir(), "original")
	must(t, os.WriteFile(path, []byte("fixture"), 0o600))
	input, err := os.Open(path) //nolint:gosec // private test input
	must(t, err)
	defer func() { _ = input.Close() }()
	args, err := service.SchemaDecoders(catalog())["push-file"]([]byte("{\"app\":\"Demo\",\"source\":\"/caller/not-used\",\"dest\":\"Documents/fixture\",\"to\":\"home\"}"))
	must(t, err)
	c := archiveTestCall(t, input, io.Discard, io.Discard)
	c.Verb, c.Args = "push-file", args
	c.Principal.UID, c.Principal.Account = 1000, "alice"
	must(t, os.Truncate(path, maxPushBytes+1))
	if out := b.Run(t.Context(), c); out.Started || out.Code != 125 {
		t.Fatalf("oversized input was not refused: %+v", out)
	}
	if _, err := os.Stat(filepath.Join(state, "core-io")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("oversized input reached staging: %v", err)
	}
	must(t, os.Truncate(path, int64(len("fixture"))))
	b.archives.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor + 200_000, inodes: archiveInodeFloor + 100}, 4096, nil
	}
	must(t, b.archives.reserve(t.Context(), state, "alice", 1000, 512))
	if out := b.Run(t.Context(), c); out.Started || out.Code != 125 {
		t.Fatalf("push bypassed the caller's reservation: %+v", out)
	}
	b.archives.release(c.Principal.UID)
	for i := 0; i < 2; i++ {
		if out := b.Run(t.Context(), c); !out.Started || out.Code != 137 {
			t.Fatalf("staged child did not reach its termination: %+v", out)
		}
		entries, err := os.ReadDir(filepath.Join(state, "core-io"))
		must(t, err)
		if len(entries) != 0 {
			t.Fatalf("staging leaked: %v", entries)
		}
	}
}

func TestPushReservationAccountsForThreeCopiesAndDirectories(t *testing.T) {
	state := t.TempDir()
	b := archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}}
	const size, depth = 8192, 13
	must(t, b.reservePush(t.Context(), state, "alice", 1000, size, depth))
	if got, want := b.active[1000], (archiveUsage{bytes: 3*size + (2*depth+8)*4096, inodes: 2*depth + 8}); got != want {
		t.Fatalf("reservation %+v, want %+v", got, want)
	}
	b.release(1000)
}

func TestInstalledUsageSkipsVanishedSaveEntriesAndChargesTheRest(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "@alice")
	must(t, os.Mkdir(dir, 0o700))
	gone := filepath.Join(dir, "disappeared")
	stable := filepath.Join(dir, "stable")
	must(t, os.WriteFile(gone, []byte("retired"), 0o600))
	must(t, os.WriteFile(stable, []byte("stable"), 0o600))

	walk := func(root string, visit fs.WalkDirFunc) error {
		return filepath.WalkDir(root, func(path string, entry fs.DirEntry, err error) error {
			if path == dir && err == nil {
				if visitErr := visit(filepath.Join(path, "renamed"), nil, fs.ErrNotExist); visitErr != nil {
					return visitErr
				}
			}
			if path == gone && err == nil {
				must(t, os.Remove(path))
			}
			return visit(path, entry, err)
		})
	}
	owner, total, err := walkInstalledUsage(t.Context(), root, "@alice", 4096, archiveUsage{bytes: archiveUIDBytes, inodes: archiveUIDInodes}, walk)
	must(t, err)
	if want := (archiveUsage{bytes: 3*4096 + 6, inodes: 3}); owner != want || total != want {
		t.Fatalf("owner %+v, box %+v; want %+v for both", owner, total, want)
	}
}

func TestInstalledUsageRefusesOtherWalkErrors(t *testing.T) {
	walk := func(root string, visit fs.WalkDirFunc) error {
		return visit(filepath.Join(root, "@alice"), nil, fs.ErrPermission)
	}
	if _, _, err := walkInstalledUsage(t.Context(), t.TempDir(), "@alice", 4096, archiveUsage{bytes: archiveUIDBytes, inodes: archiveUIDInodes}, walk); !errors.Is(err, fs.ErrPermission) {
		t.Fatalf("permission error was swallowed: %v", err)
	}
}

func TestAccountAppDataUsageStopsAtCallerCap(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "@alice")
	must(t, os.Mkdir(dir, 0o700))
	path := filepath.Join(dir, "large")
	must(t, os.WriteFile(path, nil, 0o600))
	must(t, os.Truncate(path, archiveUIDBytes))
	if _, err := accountAppDataUsage(t.Context(), root, "alice", 4096); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("account's saved data walk was not bounded: %v", err)
	}
}

func TestPushQuotaToleratesConcurrentAppDataSave(t *testing.T) {
	state := t.TempDir()
	store := filepath.Join(state, "appdata", "@alice", "app")
	active, next, retired := filepath.Join(store, "home"), filepath.Join(store, "home.new"), filepath.Join(store, "home.old")
	must(t, os.MkdirAll(active, 0o700))
	started := make(chan struct{})
	done := make(chan error, 1)
	go func() {
		close(started)
		for pass := 0; pass < 16; pass++ {
			if err := os.Mkdir(next, 0o700); err != nil {
				done <- err
				return
			}
			for i := 0; i < 32; i++ {
				if err := os.WriteFile(filepath.Join(next, strconv.Itoa(i)), []byte("saved"), 0o600); err != nil {
					done <- err
					return
				}
			}
			if err := errors.Join(os.Rename(active, retired), os.Rename(next, active), os.RemoveAll(retired)); err != nil {
				done <- err
				return
			}
		}
		done <- nil
	}()
	<-started
	b := archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}}
	for {
		select {
		case err := <-done:
			must(t, err)
			return
		default:
			if err := b.reservePush(t.Context(), state, "alice", 1000, 1, 1); err != nil {
				<-done
				t.Fatalf("save interrupted admission: %v", err)
			}
			b.release(1000)
		}
	}
}
