package main

import (
	"archive/tar"
	"encoding/json"
	"errors"
	"fmt"
	"frostline/adapters/workspace/workspacetest"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/adapters/pyruntime"
	"frostline/adapters/sqlite"
	"frostline/adapters/workspace"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/domain/room"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

func TestDeferredRecordDirectoryBindsIdentityAcrossCalls(t *testing.T) {
	state := t.TempDir()
	caller := principal.Principal{Account: "alice", UID: 1000}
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
		caller principal.Principal
	}{
		{"d0", principal.Principal{UID: caller.UID}},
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

// The custody the record verb asks for (lifecycleverbs.Takes): a take is the caller's own, bound to the device and the session it
// was started on, and its folder is handed over by a pipe and kept as handed over.
func TestTheRecordVerbsCustodyOfATake(t *testing.T) {
	state := t.TempDir()
	bridge := legacyBridge{procRoot: workspacetest.HostProc(t), r: &pyruntime.Runner{State: state},
		archives: archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
			return archiveUsage{bytes: 128 << 30, inodes: 1_000_000}, 4096, nil
		}}}
	writeRecordSessionFixture(t, state)
	bridge.archives.sessions = sessionsOf(state)
	bridge.owners = sessionsOf(state).(*sqlite.Store) //nolint:forcetypeassert // the fixture's store
	custody := recordTakes{&bridge}
	original := filepath.Join(state, "caller", "recording")
	peer := principal.Principal{UID: 1000, Account: "alice"}
	published := 0
	call := func(caller principal.Principal) *service.Request {
		raw, err := json.Marshal(map[string]any{"out": original})
		must(t, err)
		args, err := service.SchemaDecoder(catalog(), "record")(raw)
		must(t, err)
		return &service.Request{
			Caller: service.Caller{Principal: caller},
			Verb:   "record",
			Device: "dev",
			Args:   args,
			Stdout: io.Discard,
			Stderr: io.Discard,
			Artifact: func(frame wire.Artifact, file *os.File) error {
				published++
				if frame.Name != "out" || frame.Kind != wire.ArtifactDir || frame.Size <= 0 {
					t.Fatalf("bad recording artifact %+v", frame)
				}
				if info, statErr := file.Stat(); statErr != nil || info.Mode()&os.ModeNamedPipe == 0 {
					t.Fatalf("artifact exposed a backing inode instead of a pipe: %v", statErr)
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
		}
	}
	// a device process that no mount namespace masks gets no take
	procPeer := filepath.Join(bridge.procRoot, "123", "task", "123")
	must(t, os.MkdirAll(filepath.Join(procPeer, "ns"), 0o700))
	must(t, os.Symlink("mnt:[2]", filepath.Join(procPeer, "ns", "mnt")))
	uid := os.Geteuid()
	must(t, os.WriteFile(filepath.Join(procPeer, "status"), []byte(fmt.Sprintf("Uid: %d %d %d %d\n", uid, uid, uid, uid)), 0o600))
	must(t, os.WriteFile(filepath.Join(procPeer, "mountinfo"), []byte("26 1 0:19 / / rw - overlay overlay rw\n"), 0o600))
	must(t, os.WriteFile(filepath.Join(procPeer, "cgroup"), []byte("0::/user.slice/user@1000.service/app.slice/ios-linux-app-x.service\n"), 0o600))
	workspacetest.Cgroups(t, bridge.procRoot)
	if got, err := custody.Take(t.Context(), call(peer), true); err == nil {
		got.Close()
		t.Fatal("unmasked namespace admitted a recording")
	}
	must(t, os.RemoveAll(procPeer))
	workspacetest.Cgroups(t, bridge.procRoot)
	// nothing is started for a name that has no take, and nobody else's take is opened
	if _, openErr := custody.Take(t.Context(), call(peer), false); !errors.Is(openErr, lifecycleverbs.ErrTakeNone) {
		t.Fatalf("a stop of no take: %v", openErr)
	}
	started, err := custody.Take(t.Context(), call(peer), true)
	must(t, err)
	if started == nil {
		t.Fatal("no take")
	}
	if filepath.Dir(started.Path()) != filepath.Join(state, "core-io") || started.Path() == original {
		t.Fatalf("the take is in the core's private tree, never at the caller's path: %s", started.Path())
	}
	if started.Check() != nil {
		t.Fatalf("a take whose session is the device's: %v", started.Check())
	}
	if _, beginErr := custody.Take(t.Context(), call(peer), true); !errors.Is(beginErr, lifecycleverbs.ErrTakeExists) {
		t.Fatalf("a second take at the same name: %v", beginErr)
	}
	for _, other := range []principal.Principal{{UID: 1001, Account: "bob"}, {UID: 1000, Account: "recycled"}} {
		if _, otherErr := custody.Take(t.Context(), call(other), false); !errors.Is(otherErr, lifecycleverbs.ErrTakeNone) {
			t.Fatalf("%s opened alice's take: %v", other.Account, otherErr)
		}
	}
	// the recorder's output, handed over by pipe, once and again (a repeated stop), and kept
	must(t, os.WriteFile(filepath.Join(started.Path(), "output", "summary.json"), []byte("{}"), 0o600))
	started.Close()
	reopened, err := custody.Take(t.Context(), call(peer), false)
	must(t, err)
	if reopened == nil {
		t.Fatal("no take")
	}
	if reopened.Exported() {
		t.Fatal("nothing was handed over yet")
	}
	for i := 1; i <= 2; i++ {
		must(t, reopened.Send(t.Context(), call(peer)))
		if published != i || !reopened.Exported() {
			t.Fatalf("send %d: artifacts %d exported %t", i, published, reopened.Exported())
		}
	}
	charges, usageErr := recordingUsage(t.Context(), state, peer.UID, 4096)
	must(t, usageErr)
	if charges.active.bytes != 0 || charges.owner.bytes == 0 || charges.owner.bytes >= takeReservation(4096).bytes {
		t.Fatalf("terminal take must be charged by actual retained disk usage: %+v", charges)
	}
	// when the session is no longer the one the take recorded, its last check says so
	reopened.Close()
	clearRecordSession(t, state)
	bridge.owners = sessionsOf(state).(*sqlite.Store) //nolint:forcetypeassert // the fixture's store
	if _, err := custody.Take(t.Context(), call(peer), false); !errors.Is(err, lifecycleverbs.ErrTakeSession) {
		t.Fatalf("a take of a session that is gone: %v", err)
	}
	if _, err := os.Lstat(original); !os.IsNotExist(err) {
		t.Fatalf("checked caller-local path: %v", err)
	}
}

// A take handed over is let go by its verb once it need not be stopped again, and its name can be recorded into again.
func TestADiscardedTakeFreesItsName(t *testing.T) {
	state := t.TempDir()
	bridge := legacyBridge{procRoot: workspacetest.HostProc(t), r: &pyruntime.Runner{State: state},
		archives: archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
			return archiveUsage{bytes: 128 << 30, inodes: 1_000_000}, 4096, nil
		}}}
	writeRecordSessionFixture(t, state)
	bridge.archives.sessions = sessionsOf(state)
	bridge.owners = sessionsOf(state).(*sqlite.Store) //nolint:forcetypeassert // the fixture's store
	custody := recordTakes{&bridge}
	path := "/caller/again"
	raw, err := json.Marshal(map[string]any{"out": path})
	must(t, err)
	args, err := service.SchemaDecoder(catalog(), "record")(raw)
	must(t, err)
	req := &service.Request{Caller: service.Caller{Principal: principal.Principal{UID: 1000, Account: "alice"}}, Verb: "record", Device: "dev", Args: args}
	first, err := custody.Take(t.Context(), req, true)
	must(t, err)
	if first == nil {
		t.Fatal("no take")
	}
	must(t, first.Discard(t.Context()))
	first.Close()
	again, err := custody.Take(t.Context(), req, true)
	must(t, err)
	if again == nil {
		t.Fatal("no take")
	}
	again.Close()
}

func TestDeferredRecordAndUploadShareTheFreeSpaceFloor(t *testing.T) {
	const block = 4096
	state := t.TempDir()
	archiveBytes := int64(1 << 29) // held at about 1.2 GiB: less than the take's 1.3 GiB, so either fits alone and not both
	path, yes := "/caller/take", true
	args := &schema.RecordArgs{Out: &path, Background: &yes}
	b := archiveBudget{sessions: sessionsOf(state), probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveDiskFloor + holding(takeSize(args), block).bytes, inodes: 1_000_000}, block, nil
	}}
	first := principal.Principal{UID: 1000, Account: "alice"}
	scope := writeRecordSessionFixture(t, state)
	hold := take(t)(b.reserve(t.Context(), state, "bob", 1001, archiveBytes, -1))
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
	if _, err := b.reserve(t.Context(), state, "bob", 1001, archiveBytes, -1); !errors.Is(err, errArchiveSpace) {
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
			caller := principal.Principal{Account: "alice", UID: 1000}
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
	if err := workspace.PublishTake(base, "staged", "existing", take, room.Take{MB: 64, Frames: 100}, errRecordDirectory); !errors.Is(err, errRecordDirectory) {
		t.Fatalf("publication replaced an existing directory: %v", err)
	}
}

// A take is held by what its call can write, not by the artifact's whole cap: four recordings of one account that ask for a few
// seconds at 5 frames a second are in progress together inside its 20 GiB share (the contract suite's `record --fps 5` was refused
// "there is no room for another recording" while three background takes of the same account ran). A take that may be as big as the
// artifact is still held at the cap of its folder (not of its tar too, #3010), so four of those fit beside them, and a fifth passes the
// share's bytes. Each is held at the files its ten seconds can write: at the 50,000 of any take, the fourth passed the share's 200000.
func TestConcurrentShortTakesFitTheAccountShare(t *testing.T) {
	const block = 4096
	state := t.TempDir()
	b := archiveBudget{sessions: sessionsOf(state), probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: 1 << 40, inodes: 10_000_000}, block, nil
	}}
	alice := principal.Principal{UID: 1000, Account: "alice"}
	scope := writeRecordSessionFixture(t, state)
	yes, fps, seconds := true, 5.0, &schema.NumberOrText{Text: new(string)}
	*seconds.Text = "wall:60s"
	var takes []*recordDirectory
	for i := range 4 {
		path := fmt.Sprintf("/caller/take%d", i)
		d, err := b.beginRecording(t.Context(), state, alice, "dev", scope, &schema.RecordArgs{Out: &path, Background: &yes, Fps: &fps, Seconds: seconds})
		if err != nil {
			t.Fatalf("take %d of 4 short takes was refused: %v", i, err)
		}
		takes = append(takes, d)
	}
	defer func() {
		for _, d := range takes {
			d.Close()
		}
	}()
	charges, err := recordingUsage(t.Context(), state, 1000, block)
	must(t, err)
	want := holding(takeSize(&schema.RecordArgs{Fps: &fps, Seconds: seconds}), block)
	if charges.owner.bytes != 4*want.bytes || charges.owner.bytes >= takeReservation(block).bytes {
		t.Fatalf("four short takes are charged %d bytes, want 4 x %d (and less than one full take)", charges.owner.bytes, want.bytes)
	}
	var biggest []*recordDirectory
	defer func() {
		for _, d := range biggest {
			d.Close()
		}
	}()
	fits := 0
	for i := range 6 {
		path, mb := fmt.Sprintf("/caller/big%d", i), int64(lifecycleverbs.TakeCapMB)
		d, err := b.beginRecording(t.Context(), state, alice, "dev", scope, &schema.RecordArgs{Out: &path, Background: &yes, MaxMb: &mb})
		if err != nil {
			if !errors.Is(err, errArchiveSpace) {
				t.Fatal(err)
			}
			break
		}
		biggest = append(biggest, d)
		fits++
	}
	if fits != 4 {
		t.Fatalf("%d takes of the artifact's full cap fit beside four short ones in a 20 GiB share, want 4", fits)
	}
}

// A take whose sizing note is missing or unreadable is charged at the cap; one with a note is charged what it says.
func TestATakeIsChargedWhatItsSizingNoteSays(t *testing.T) {
	const block = 4096
	state := t.TempDir()
	scope := writeRecordSessionFixture(t, state)
	alice := principal.Principal{UID: 1000, Account: "alice"}
	yes, seconds := true, &schema.NumberOrText{Number: new(float64)}
	*seconds.Number = 5
	path := "/caller/noted"
	d, err := openRecordDirectory(state, alice, "dev", scope, &schema.RecordArgs{Out: &path, Background: &yes, Seconds: seconds})
	if err != nil || d == nil {
		t.Fatal(err)
	}
	dir := d.path
	d.Close()
	charges, err := recordingUsage(t.Context(), state, 1000, block)
	must(t, err)
	if want := holding(takeSize(&schema.RecordArgs{Seconds: seconds}), block); charges.owner != want {
		t.Fatalf("a take of 5 s is charged %+v, want %+v", charges.owner, want)
	}
	must(t, os.WriteFile(filepath.Join(dir, "sizing"), []byte("not a note"), 0o600))
	charges, err = recordingUsage(t.Context(), state, 1000, block)
	must(t, err)
	if charges.owner != takeReservation(block) {
		t.Fatalf("a take with an unreadable note is charged %+v, want the cap %+v", charges.owner, takeReservation(block))
	}
	must(t, os.Remove(filepath.Join(dir, "sizing")))
	charges, err = recordingUsage(t.Context(), state, 1000, block)
	must(t, err)
	if charges.owner != takeReservation(block) {
		t.Fatalf("a take with no note is charged %+v, want the cap", charges.owner)
	}
}

// A take's folder the box's own setup refuses (a /proc mounted with hidepid) is answered with that refusal, whose words are the cause
// and the administrator's fix, not the custody's own "unavailable".
func TestARecordOnAHidepidBoxAnswersTheBoxsRefusal(t *testing.T) {
	state := t.TempDir()
	bridge := legacyBridge{procRoot: workspacetest.HidepidProc(t), r: &pyruntime.Runner{State: state},
		archives: archiveBudget{probe: func(string) (archiveUsage, uint64, error) {
			return archiveUsage{bytes: 128 << 30, inodes: 1_000_000}, 4096, nil
		}}}
	writeRecordSessionFixture(t, state)
	bridge.archives.sessions = sessionsOf(state)
	bridge.owners = sessionsOf(state).(*sqlite.Store) //nolint:forcetypeassert // the fixture's store
	raw, err := json.Marshal(map[string]any{"out": "/caller/take"})
	must(t, err)
	args, err := service.SchemaDecoder(catalog(), "record")(raw)
	must(t, err)
	req := &service.Request{Caller: service.Caller{Principal: principal.Principal{UID: 1000, Account: "alice"}}, Verb: "record", Device: "dev", Args: args}
	for name, take := range map[string]func() (lifecycleverbs.Take, error){
		"begin": func() (lifecycleverbs.Take, error) { return recordTakes{&bridge}.Take(t.Context(), req, true) },
		"open":  func() (lifecycleverbs.Take, error) { return recordTakes{&bridge}.Take(t.Context(), req, false) },
	} {
		got, err := take()
		var host *ports.HostRefusal
		if got != nil || !errors.As(err, &host) || !strings.Contains(host.Message, "is mounted hidepid=noaccess") ||
			!strings.Contains(host.Message, "--options-source=mtab -o remount,hidepid=invisible") || strings.Contains(host.Message, "hidepid=off") {
			t.Fatalf("%s: take %v, %v", name, got, err)
		}
	}
}
