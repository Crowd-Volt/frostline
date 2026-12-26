package main

import (
	"errors"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/domain/room"
	"frostline/ports"
)

func roomOf(t *testing.T, err error) *ports.RoomError {
	t.Helper()
	var full *ports.RoomError
	if !errors.As(err, &full) || !errors.Is(err, errArchiveSpace) || !errors.Is(err, ports.ErrNoRoom) {
		t.Fatalf("not the budget's refusal: %v", err)
	}
	return full
}

// savedStoreOf writes one app's saved data as the runtime keeps it: STATE/appdata/KEY/BUNDLE/{home,meta.json}.
func savedStoreOf(t *testing.T, state, key, bundle string, size int64) {
	t.Helper()
	store := filepath.Join(state, "appdata", key, bundle)
	must(t, os.MkdirAll(filepath.Join(store, "home"), 0o700))
	file := filepath.Join(store, "home", "data")
	must(t, os.WriteFile(file, nil, 0o600))
	must(t, os.Truncate(file, size))
	must(t, os.WriteFile(filepath.Join(store, "meta.json"), []byte(`{"files":1,"bytes":`+strconv.FormatInt(size, 10)+`}`), 0o600))
}

// A long-used account (11-30, lab 6: 807 stores, 35 GB) was refused `add` and `test`, which write no saved data, because
// every call was judged against everything the account had ever saved. Only the push that writes there counts it, and its
// refusal names the biggest stores and the command that erases one.
func TestSavedAppDataCountsOnlyAgainstThePushThatWritesIt(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	savedStoreOf(t, state, "@alice", "com.example.small", testUIDBytes/4)
	savedStoreOf(t, state, "@alice@t3", "com.example.big", testUIDBytes)
	savedStoreOf(t, state, "@bob", "com.example.other", testUIDBytes*2)
	free := archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}
	b := &archiveBudget{uidLimit: testUIDBytes, probe: func(string) (archiveUsage, uint64, error) { return free, 4096, nil }}

	hold := take(t)(b.reserve(t.Context(), state, "alice", 1000, 4096, -1))
	must(t, b.resize(t.Context(), state, "alice", hold, 8192))
	must(t, b.fit(t.Context(), state, "alice", hold, 8192, 40))
	b.release(hold)

	_, err := b.reservePush(t.Context(), state, "alice", 1000, 1, 1, false)
	full := roomOf(t, err)
	for _, want := range []string{"your saved app data alone takes", "2 saved stores", "com.example.big on device t3", "com.example.small on your default device"} {
		if !strings.Contains(full.What, want) {
			t.Errorf("%q is not in %q", want, full.What)
		}
	}
	if strings.Contains(full.What, "com.example.other") {
		t.Errorf("another account's data is named: %q", full.What)
	}
	if full.Step.Said("").Next != "frostline state list" { // what erases saved data is no next step: the list says what each device keeps
		t.Errorf("next %q", full.Step.Said("").Next)
	}
}

// The share can also fill with saved data and the push together: the refusal says what each part holds and, saved data
// being the biggest, names the command for it; installed apps being the biggest, it names remove.
func TestAShareRefusalNamesWhatHoldsTheRoomAndTheCommandForTheBiggestPart(t *testing.T) {
	t.Parallel()
	free := archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}
	budget := func() *archiveBudget {
		return &archiveBudget{uidLimit: testUIDBytes, probe: func(string) (archiveUsage, uint64, error) { return free, 4096, nil }}
	}
	state := t.TempDir()
	savedStoreOf(t, state, "@alice", "com.example.mid", testUIDBytes-8*4096)
	_, err := budget().reservePush(t.Context(), state, "alice", 1000, 3*4096, 1, false)
	full := roomOf(t, err)
	if !strings.Contains(full.What, "your account would hold more than its") || !strings.Contains(full.What, "saved app data") ||
		!strings.Contains(full.What, "this call") || full.Step.Said("").Next != "frostline state list" {
		t.Errorf("what %q next %q", full.What, full.Step.Said("").Next)
	}

	apps := t.TempDir()
	dir := filepath.Join(apps, "apps", "alice", "Existing.app")
	must(t, os.MkdirAll(dir, 0o700))
	must(t, os.WriteFile(filepath.Join(dir, "large"), nil, 0o600))
	must(t, os.Truncate(filepath.Join(dir, "large"), testUIDBytes-4096*4))
	_, err = budget().reserve(t.Context(), apps, "alice", 1000, 4096, -1)
	full = roomOf(t, err)
	if !strings.Contains(full.What, "installed apps") || full.Step.Said("").Next != "frostline app list" {
		t.Errorf("what %q next %q", full.What, full.Step.Said("").Next)
	}

	// one call that is itself the biggest part is told to send less, not to erase something
	_, err = budget().reserve(t.Context(), t.TempDir(), "alice", 1000, testUIDBytes, -1)
	if full = roomOf(t, err); full.Step.Said("").Next != "" || full.Step.Said("").Hint != room.Smaller().Said("").Hint {
		t.Errorf("what %q next %q", full.What, full.Step.Said("").Next)
	}

	// a box short of free disk is the caller's own to clear when it is one account's
	low := &archiveBudget{team: hostfacts.Team{Says: func() bool { return false }}, probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor, inodes: archiveBoxInodes}, 4096, nil
	}}
	_, err = low.reserve(t.Context(), t.TempDir(), "alice", 1000, 512, -1)
	if full = roomOf(t, err); !strings.Contains(full.What, "short of disk") || full.Free != archiveDiskFloor || full.Want <= full.Free ||
		full.Step.Said("").Next != room.Disk(full.Want).Said("").Next {
		t.Errorf("what %q free %d want %d next %q", full.What, full.Free, full.Want, full.Step.Said("").Next)
	}
	// on a machine of several accounts an admin makes the room
	low.team.Says = func() bool { return true }
	_, err = low.reserve(t.Context(), t.TempDir(), "alice", 1000, 512, -1)
	if full = roomOf(t, err); !full.Admin || full.Step.Said("").Hint != room.AdminDisk().Said("").Hint {
		t.Errorf("several accounts: admin %v, hint %q", full.Admin, full.Step.Said("").Hint)
	}
}

// Each --same-path tree is held by the entries it really makes. One archive's guess stops at 50,000 inodes, so four trees of
// 60,000 entries between them used to be held as 50,016; they are held as their sum, and what passes the caller's inode
// share is refused with the hold as it was.
func TestManyTreesAreHeldByTheSumOfTheirEntries(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	free := archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}
	b := &archiveBudget{probe: func(string) (archiveUsage, uint64, error) { return free, 4096, nil }}
	hold := take(t)(b.reserve(t.Context(), state, "alice", 1000, 64<<20, -1))
	if b.held.inodes != archiveInodeLimit+16 {
		t.Fatalf("the guess before the trees are read: %+v", b.held)
	}
	must(t, b.fit(t.Context(), state, "alice", hold, 64<<20, 4*45_000))
	if b.held.inodes != 180_000 || b.held.bytes != 128<<20+180_000*4096 {
		t.Fatalf("four trees are held as %+v", b.held)
	}
	was := b.held
	full := roomOf(t, b.fit(t.Context(), state, "alice", hold, 64<<20, archiveUIDInodes+1))
	if b.held != was || !strings.Contains(full.What, "files and folders: this call 200001") {
		t.Fatalf("held %+v, %q", b.held, full.What)
	}
	// the free-inode floor counts the same sum
	free.inodes = archiveInodeFloor + 100_000
	if full = roomOf(t, b.fit(t.Context(), state, "alice", hold, 64<<20, 100_001)); !strings.Contains(full.What, "short of inodes") {
		t.Fatalf("%q", full.What)
	}
	b.release(hold)
	if b.held != (archiveUsage{}) {
		t.Fatalf("left %+v", b.held)
	}
}
