package main

import (
	"archive/tar"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sync"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/adapters/legacy"
	"frostline/adapters/sqlite"
	"frostline/api/local"
	"frostline/api/wire"
	"frostline/schema"
	"frostline/service"
)

func TestDeferredRecordDirectoryBindsIdentityAcrossCalls(t *testing.T) {
	state := t.TempDir()
	caller := local.Principal{Account: "alice", UID: 1000}
	path, yes := "/callers/laptop/take", true
	scope := recordScope{SessionID: "session1", BootID: "boot1", Generation: 1}
	start := &schema.RecordArgs{Out: &path, Background: &yes}
	status := &schema.RecordArgs{Out: &path, Status: &yes}
	d, err := openRecordDirectory(state, caller, "d0", scope, start)
	if err != nil {
		t.Fatal(err)
	}
	wrongPath := "/callers/laptop/invalid-identity"
	wrongStart := &schema.RecordArgs{Out: &wrongPath, Background: &yes}
	for _, callerDevice := range []struct {
		device wire.DeviceID
		caller local.Principal
	}{
		{"d0", local.Principal{UID: caller.UID}},
		{"", caller},
	} {
		if _, openErr := openRecordDirectory(state, callerDevice.caller, callerDevice.device, scope, wrongStart); !errors.Is(openErr, errRecordDirectory) {
			t.Fatalf("missing caller or device accepted: %v", openErr)
		}
	}
	private := d.path
	if private == path || filepath.Dir(private) != filepath.Join(state, "core-io") {
		t.Fatalf("unexpected private directory %s", private)
	}
	if _, openErr := openRecordDirectory(state, caller, "d0", scope, status); !errors.Is(openErr, errRecordDirectory) {
		t.Fatalf("overlapping status: %v", openErr)
	}
	d.Close()
	for _, invalidScope := range []recordScope{
		{SessionID: scope.SessionID, BootID: scope.BootID, Generation: scope.Generation + 1},
		{SessionID: scope.SessionID, BootID: "another-boot", Generation: scope.Generation},
		{SessionID: "another-session", BootID: scope.BootID, Generation: scope.Generation},
	} {
		if _, openErr := openRecordDirectory(state, caller, "d0", invalidScope, status); !errors.Is(openErr, errRecordDirectory) {
			t.Fatalf("wrong recording scope accepted: %v", openErr)
		}
	}
	other := caller
	other.UID++
	if _, openErr := openRecordDirectory(state, other, "d0", scope, status); !errors.Is(openErr, errRecordDirectory) {
		t.Fatalf("other uid: %v", openErr)
	}
	other.UID = caller.UID
	other.Account = "recycled"
	if _, openErr := openRecordDirectory(state, other, "d0", scope, status); !errors.Is(openErr, errRecordDirectory) {
		t.Fatalf("recycled uid: %v", openErr)
	}
	if _, openErr := openRecordDirectory(state, caller, "elsewhere", scope, status); !errors.Is(openErr, errRecordDirectory) {
		t.Fatalf("other device: %v", openErr)
	}
	d, err = openRecordDirectory(state, caller, "d0", scope, status)
	if err != nil {
		t.Fatal(err)
	}
	if d.path != private {
		t.Fatalf("status used a different directory: %s", d.path)
	}
	d.Close()
	if _, openErr := openRecordDirectory(state, caller, "d0", scope, start); !errors.Is(openErr, errRecordDirectory) {
		t.Fatalf("reused start: %v", openErr)
	}
	if err := os.Remove(filepath.Join(private, "output")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(t.TempDir(), filepath.Join(private, "output")); err != nil {
		t.Fatal(err)
	}
	if _, openErr := openRecordDirectory(state, caller, "d0", scope, status); !errors.Is(openErr, errRecordDirectory) {
		t.Fatalf("linked output directory: %v", openErr)
	}
}

func TestLegacyDeferredRecordPublishesOnlyOnSuccessfulStop(t *testing.T) {
	state := t.TempDir()
	script := filepath.Join(state, "wrapper")
	must(t, writeExec(script, []byte(`#!/bin/sh
set -eu
case " $* " in
  *" --background "*) printf '{}' > "$FROSTLINE_CORE_IO_DIR/output/summary.json";;
  *" --status "*) test -s "$FROSTLINE_CORE_IO_DIR/output/summary.json";;
  *" --stop "*) test ! -e "$(dirname "$0")/stop-fails"; test -s "$FROSTLINE_CORE_IO_DIR/output/summary.json";;
  *) exit 2;;
esac
`), 0o600))
	must(t, os.Chmod(script, 0o700)) //nolint:gosec // private test wrapper
	bridge := legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{State: state, Wrapper: script},
		archives: archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
			return archiveUsage{bytes: 128 << 30, inodes: 1_000_000}, 4096, nil
		}}}
	decode := service.SchemaDecoder(catalog(), "record")
	peer := local.Principal{UID: 1000, Account: "alice"}
	writeRecordSessionFixture(t, state)
	bridge.archives.sessions = sessionsOf(state)
	bridge.owners = sessionsOf(state).(*sqlite.Store) //nolint:forcetypeassert // the fixture's store
	original := filepath.Join(state, "caller", "recording")
	published := 0
	var commit func() error
	call := func(caller local.Principal, action string) service.Reply {
		t.Helper()
		raw, err := json.Marshal(map[string]any{"out": original, action: true})
		must(t, err)
		args, err := decode(raw)
		must(t, err)
		return bridge.Run(t.Context(), &service.Request{
			Verb: "record", Device: "dev", Args: args, Principal: caller, Stdout: io.Discard, Stderr: io.Discard, Commit: commit,
			Artifact: func(frame wire.Artifact, file *os.File) error {
				published++
				if frame.Name != "out" || frame.Kind != wire.ArtifactDir || frame.Size <= 0 {
					t.Fatalf("bad recording artifact %+v", frame)
				}
				info, statErr := file.Stat()
				must(t, statErr)
				if info.Mode()&os.ModeNamedPipe == 0 {
					t.Fatal("artifact exposed a backing inode instead of a pipe")
				}
				reader := tar.NewReader(file)
				h, err := reader.Next()
				must(t, err)
				data, err := io.ReadAll(reader)
				must(t, err)
				if h.Name != "summary.json" || string(data) != "{}" {
					t.Fatalf("bad recording artifact entry: %+v %q", h, data)
				}
				return nil
			},
		})
	}
	procPeer := filepath.Join(bridge.procRoot, "123", "task", "123")
	must(t, os.MkdirAll(filepath.Join(procPeer, "ns"), 0o700))
	must(t, os.Symlink("mnt:[2]", filepath.Join(procPeer, "ns", "mnt")))
	uid := os.Geteuid()
	must(t, os.WriteFile(filepath.Join(procPeer, "status"), []byte(fmt.Sprintf("Uid: %d %d %d %d\n", uid, uid, uid, uid)), 0o600))
	must(t, os.WriteFile(filepath.Join(procPeer, "mountinfo"), []byte("26 1 0:19 / / rw - overlay overlay rw\n"), 0o600))
	if result := call(peer, "background"); result.Code == 0 || result.Started {
		t.Fatalf("unmasked namespace admitted a recording: %+v", result)
	}
	must(t, os.RemoveAll(procPeer))
	commit = func() error { return errors.New("sender revoked") }
	if result := call(peer, "background"); result.Code == 0 || result.Started {
		t.Fatalf("failed commit launched recorder: %+v", result)
	}
	commit = nil
	for _, action := range []string{"background", "status"} {
		if result := call(peer, action); result.Code != 0 || published != 0 {
			t.Fatalf("%s: exit %+v, artifacts %d", action, result, published)
		}
	}
	if result := call(local.Principal{UID: 1001, Account: "bob"}, "stop"); result.Code == 0 || result.Started {
		t.Fatalf("foreign stop dispatched: %+v", result)
	}
	if result := call(peer, "stop"); result.Code != 0 || published != 1 {
		t.Fatalf("stop: exit %+v, artifacts %d", result, published)
	}
	charges, usageErr := recordingUsage(t.Context(), state, peer.UID, 4096)
	must(t, usageErr)
	if charges.active.bytes != 0 || charges.owner.bytes == 0 || charges.owner.bytes >= takeReservation(4096).bytes {
		t.Fatalf("terminal take must be charged by actual retained disk usage: %+v", charges)
	}
	if result := call(peer, "stop"); result.Code != 0 || published != 2 {
		t.Fatalf("replayed stop: exit %+v, artifacts %d", result, published)
	}
	must(t, os.WriteFile(filepath.Join(state, "stop-fails"), nil, 0o600))
	if result := call(peer, "stop"); result.Code != 1 || !result.Started || published != 2 {
		t.Fatalf("failed stop: exit %+v, artifacts %d", result, published)
	}
	entries, entriesErr := os.ReadDir(filepath.Join(state, "core-io"))
	must(t, entriesErr)
	if len(entries) != 0 {
		t.Fatalf("failed stop retained an unpinned take: %v", entries)
	}
	if _, err := os.Lstat(original); !os.IsNotExist(err) {
		t.Fatalf("checked caller-local path: %v", err)
	}
}

func TestDeferredRecordAndUploadShareTheFreeSpaceFloor(t *testing.T) {
	const block = 4096
	state := t.TempDir()
	archiveBytes := int64(1 << 30)
	b := archiveBudget{sessions: sessionsOf(state), probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor + takeReservation(block).bytes, inodes: 1_000_000}, block, nil
	}}
	first := local.Principal{UID: 1000, Account: "alice"}
	path, yes := "/caller/take", true
	args := &schema.RecordArgs{Out: &path, Background: &yes}
	scope := writeRecordSessionFixture(t, state)
	hold := take(t)(b.reserve(t.Context(), state, "bob", 1001, archiveBytes))
	if _, err := b.beginRecording(t.Context(), state, first, "dev", scope, args); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("recording crossed floor while archive reserved: %v", err)
	}
	if _, err := os.Stat(filepath.Join(state, "core-io")); !os.IsNotExist(err) {
		t.Fatalf("refused recording created directory: %v", err)
	}
	b.release(hold)
	recording, err := b.beginRecording(t.Context(), state, first, "dev", scope, args)
	if err != nil {
		t.Fatal(err)
	}
	recording.Close()
	if _, err := b.reserve(t.Context(), state, "bob", 1001, archiveBytes); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("archive crossed floor while recording reserved: %v", err)
	}
}

// recordStores maps a test's state folder to the session store its recording fixture seeded.
var recordStores sync.Map

func sessionsOf(state string) hostfacts.SessionBook {
	if store, ok := recordStores.Load(state); ok {
		return store.(*sqlite.Store) //nolint:forcetypeassert // only writeRecordSessionFixture stores here
	}
	return nil
}

func writeRecordSessionFixture(t *testing.T, state string) recordScope {
	t.Helper()
	boot, err := recordBootID()
	must(t, err)
	metadata, err := json.Marshal(recordSession{ID: "session", State: "ready", Boot: boot})
	must(t, err)
	store := testOwners(t)
	seedSession(t, store, "dev", metadata)
	recordStores.Store(state, store)
	return recordScope{SessionID: "session", BootID: boot}
}

func clearRecordSession(t *testing.T, state string) {
	t.Helper()
	recordStores.Store(state, testOwners(t)) // a store with no record
}

func TestTakeIdentityRefusesTamperedFilesystemMetadata(t *testing.T) {
	for _, fault := range []string{"directory-mode", "directory-link", "identity-mode", "identity-size", "identity-link", "identity-hardlink", "cancelled", "export-marker"} {
		t.Run(fault, func(t *testing.T) {
			state := t.TempDir()
			scope := writeRecordSessionFixture(t, state)
			caller := local.Principal{Account: "alice", UID: 1000}
			path, yes := "/caller/take", true
			d, err := openRecordDirectory(state, caller, "dev", scope, &schema.RecordArgs{Out: &path, Background: &yes})
			must(t, err)
			dir := d.path
			d.Close()
			id := filepath.Join(dir, "identity.json")
			switch fault {
			case "directory-mode":
				must(t, os.Chmod(dir, 0o755)) //nolint:gosec // test rejection of public mode
			case "directory-link":
				sibling := filepath.Join(filepath.Dir(dir), "renamed")
				must(t, os.Rename(dir, sibling))
				must(t, os.Symlink(sibling, dir))
			case "identity-mode":
				must(t, os.Chmod(id, 0o644)) //nolint:gosec // test rejection of public mode
			case "identity-size":
				must(t, os.WriteFile(id, make([]byte, 4097), 0o600))
			case "identity-link":
				sibling := filepath.Join(dir, "renamed.json")
				must(t, os.Rename(id, sibling))
				must(t, os.Symlink(filepath.Base(sibling), id))
			case "identity-hardlink":
				must(t, os.Link(id, filepath.Join(dir, "alias.json")))
			case "cancelled":
				must(t, os.WriteFile(filepath.Join(dir, "cancelled"), nil, 0o600))
			case "export-marker":
				must(t, os.WriteFile(filepath.Join(dir, "exported"), []byte("forged"), 0o600))
				_, chargeErr := recordingUsage(t.Context(), state, caller.UID, 4096)
				if !errors.Is(chargeErr, errRecordDirectory) {
					t.Fatalf("malformed marker released quota: %v", chargeErr)
				}
				return
			}
			if _, openErr := openRecordDirectory(state, caller, "dev", scope, &schema.RecordArgs{Out: &path, Status: &yes}); !errors.Is(openErr, errRecordDirectory) {
				t.Fatalf("tampered metadata accepted: %v", openErr)
			}
		})
	}
}

func TestPublishTakeCannotReplaceAnEmptyDirectory(t *testing.T) {
	base := t.TempDir()
	old := filepath.Join(base, "existing")
	staged := filepath.Join(base, "staged")
	must(t, os.Mkdir(old, 0o700))
	must(t, os.Mkdir(staged, 0o700))
	take, err := os.OpenRoot(staged)
	must(t, err)
	defer func() { _ = take.Close() }()
	if err := publishTake(base, "staged", "existing", take); !errors.Is(err, errRecordDirectory) {
		t.Fatalf("publication replaced an existing directory: %v", err)
	}
}
