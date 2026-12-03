package main

import (
	"errors"
	"frostline/adapters/workspace/workspacetest"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/adapters/pyruntime"
	"frostline/api/wire"
	"frostline/service"
)

func TestSecondArchiveCannotCrossFloorBeforeQuarantine(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	b := legacyBridge{procRoot: workspacetest.HostProc(t), r: &pyruntime.Runner{State: state}}
	b.archives.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor + 300000, inodes: archiveInodeFloor + 1000}, 4096, nil
	}
	// A separate authenticated UID has an outstanding reservation.
	hold := take(t)(b.archives.reserve(t.Context(), state, "alice", 1000, 512, -1))
	defer b.archives.release(hold)
	path := filepath.Join(t.TempDir(), "input.tar")
	must(t, os.WriteFile(path, make([]byte, 512), 0o600))
	source, err := os.Open(path) //nolint:gosec // test input
	must(t, err)
	defer func() { _ = source.Close() }()
	var stderr strings.Builder
	c := archiveTestCall(t, source, io.Discard, &stderr)
	c.InputKind = wire.FDInDir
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

// testUIDBytes and testBoxBytes are the byte caps at 1/1024. A test that fills a cap does it with a sparse file, and pr_check
// counts a sparse file at its full size against its 2 GB scratch cap: at the production 20 GiB it stopped a whole check.
const (
	testUIDBytes = archiveUIDBytes >> 10
	testBoxBytes = archiveBoxBytes >> 10
)

func TestArchiveByteLimits(t *testing.T) {
	t.Parallel()
	for _, test := range []struct{ lowered, uid, box uint64 }{
		{0, 20 << 30, 80 << 30},
		{testUIDBytes, testUIDBytes, testBoxBytes},
	} {
		b := archiveBudget{uidLimit: test.lowered}
		if uid, box := b.byteLimits(); uid != test.uid || box != test.box {
			t.Fatalf("limit %d: caller %d, box %d", test.lowered, uid, box)
		}
	}
}

func TestArchiveInstalledAppsCountAgainstCaller(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	dir := filepath.Join(state, "apps", "alice", "Existing.app")
	must(t, os.MkdirAll(dir, 0o700))
	path := filepath.Join(dir, "large")
	must(t, os.WriteFile(path, nil, 0o600))
	must(t, os.Truncate(path, testUIDBytes))
	b := archiveBudget{uidLimit: testUIDBytes, probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}}
	if _, err := b.reserve(t.Context(), state, "alice", 1000, 512, -1); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("installed app wasn't charged: %v", err)
	}
}

func archiveTestCall(t *testing.T, input *os.File, stdout, stderr io.Writer) *service.Request {
	t.Helper()
	args, err := service.NativeDecoders(catalog())["app add"]([]byte(`{"source":"/caller/Tree"}`))
	must(t, err)
	return &service.Request{Verb: "app add", InputFile: input, Stdout: stdout, Stderr: stderr, Args: args}
}

func TestKilledInstallerLeavesNoCallStaging(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	script := filepath.Join(state, "frostline")
	body := "#!/bin/sh\nmkdir -p \"$FROSTLINE_CORE_IO_DIR/install\"\n" +
		"echo partial > \"$FROSTLINE_CORE_IO_DIR/install/unfinished\"\n" +
		"kill -KILL $$\n"
	must(t, writeExec(script, []byte(body), 0o600))
	must(t, os.Chmod(script, 0o700)) //nolint:gosec // private test executable
	b := legacyBridge{procRoot: workspacetest.HostProc(t), r: &pyruntime.Runner{State: state, Wrapper: script}}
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
	hold := take(t)(b.archives.reserve(t.Context(), state, "alice", c.Principal.UID, 512, -1))
	b.archives.release(hold)
}

func TestPushChargesAppDataOnlyToItsOwnerAndChecksFreeSpace(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	dir := filepath.Join(state, "appdata", "@alice@alice-2", "app", "home")
	must(t, os.MkdirAll(dir, 0o700))
	path := filepath.Join(dir, "large")
	must(t, os.WriteFile(path, nil, 0o600))
	must(t, os.Truncate(path, testBoxBytes))
	free := archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}
	b := archiveBudget{uidLimit: testUIDBytes, probe: func(string) (archiveUsage, uint64, error) {
		return free, 4096, nil
	}}
	if _, err := b.reservePush(t.Context(), state, "alice", 1000, 1, 1, false); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("saved app data was not charged to its owner: %v", err)
	}
	for _, account := range []string{"bob", "al", ""} {
		hold := take(t)(b.reservePush(t.Context(), state, account, 1001, 1, 1, false))
		b.release(hold)
	}
	must(t, os.Truncate(path, testUIDBytes-8*4096))
	if _, err := hostfacts.AccountAppDataUsage(t.Context(), filepath.Join(state, "appdata"), "alice", 4096, hostfacts.TreeUsage{Bytes: testUIDBytes, Inodes: archiveUIDInodes}, errArchiveSpace); err != nil {
		t.Fatalf("precondition: saved data exceeds its own cap: %v", err)
	}
	if _, err := b.reservePush(t.Context(), state, "alice", 1000, 3*4096, 1, false); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("saved app data was not combined with the pending upload: %v", err)
	}
	free.bytes = archiveDiskFloor
	if _, err := b.reservePush(t.Context(), state, "bob", 1001, 1, 1, false); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("push ignored actual free-space floor: %v", err)
	}
}

func TestPushReservationAccountsForThreeCopiesAndDirectories(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	b := archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}}
	const size, depth = 8192, 13
	hold := take(t)(b.reservePush(t.Context(), state, "alice", 1000, size, depth, false))
	if got, want := b.book.Sum(1000, archiveUsage.plus), (archiveUsage{bytes: 3*size + (2*depth+8)*4096, inodes: 2*depth + 8}); got != want {
		t.Fatalf("reservation %+v, want %+v", got, want)
	}
	b.release(hold)
}

func TestInstalledUsageSkipsVanishedSaveEntriesAndChargesTheRest(t *testing.T) {
	t.Parallel()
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
	owner, total, err := hostfacts.WalkUsage(t.Context(), root, "@alice", 4096, hostfacts.TreeUsage{Bytes: archiveUIDBytes, Inodes: archiveUIDInodes}, errArchiveSpace, walk)
	must(t, err)
	if want := (hostfacts.TreeUsage{Bytes: 3*4096 + 6, Inodes: 3}); owner != want || total != want {
		t.Fatalf("owner %+v, box %+v; want %+v for both", owner, total, want)
	}
}

func TestInstalledUsageRefusesOtherWalkErrors(t *testing.T) {
	t.Parallel()
	walk := func(root string, visit fs.WalkDirFunc) error {
		return visit(filepath.Join(root, "@alice"), nil, fs.ErrPermission)
	}
	if _, _, err := hostfacts.WalkUsage(t.Context(), t.TempDir(), "@alice", 4096, hostfacts.TreeUsage{Bytes: archiveUIDBytes, Inodes: archiveUIDInodes}, errArchiveSpace, walk); !errors.Is(err, fs.ErrPermission) {
		t.Fatalf("permission error was swallowed: %v", err)
	}
}

func TestAccountAppDataUsageStopsAtCallerCap(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	dir := filepath.Join(root, "@alice")
	must(t, os.Mkdir(dir, 0o700))
	path := filepath.Join(dir, "large")
	must(t, os.WriteFile(path, nil, 0o600))
	must(t, os.Truncate(path, testUIDBytes))
	if _, err := hostfacts.AccountAppDataUsage(t.Context(), root, "alice", 4096, hostfacts.TreeUsage{Bytes: testUIDBytes, Inodes: archiveUIDInodes}, errArchiveSpace); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("account's saved data walk was not bounded: %v", err)
	}
}

func TestPushQuotaToleratesConcurrentAppDataSave(t *testing.T) {
	t.Parallel()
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
			h, err := b.reservePush(t.Context(), state, "alice", 1000, 1, 1, false)
			if err != nil {
				<-done
				t.Fatalf("save interrupted admission: %v", err)
			}
			b.release(h)
		}
	}
}

func TestPushTreeReservesQuarantineExtractionAndBothHomes(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	const size = 2048
	const depth = 2
	const nodes = 2*depth + 8 + 3*(size/512)*32
	for _, available := range []archiveUsage{
		{bytes: archiveDiskFloor + 3*size + nodes*4096, inodes: archiveInodeFloor + nodes},
		{bytes: archiveDiskFloor + 4*size + nodes*4096, inodes: archiveInodeFloor + nodes - 1},
	} {
		budget := archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
			return available, 4096, nil
		}}
		_, err := budget.reservePush(t.Context(), state, "alice", 1000, size, depth, true)
		if !errors.Is(err, errArchiveSpace) || budget.held != (archiveUsage{}) {
			t.Fatalf("underfunded tree reservation %+v: %v", budget.held, err)
		}
	}
}

func TestPushTreeReservationCapsInodeEstimate(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	const size = maxPushBytes
	const nodes = 12 + 3*archiveInodeLimit
	b := archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor + 4*size + nodes*4096, inodes: archiveInodeFloor + nodes}, 4096, nil
	}}
	take(t)(b.reservePush(t.Context(), state, "alice", 1000, size, 2, true))
	if b.held.inodes != nodes {
		t.Fatalf("inode estimate = %d, want %d", b.held.inodes, nodes)
	}
}
