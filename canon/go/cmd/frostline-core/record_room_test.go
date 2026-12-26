package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/pyruntime"
	"frostline/adapters/workspace"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/domain/room"
	"frostline/schema"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

// zfsBlock is what a ZFS volume answers for its block: its largest record, not what a small file takes there.
const zfsBlock = 131072

// roomBox is a box with the product's own limits and a disk far from full.
type roomBox struct {
	b     *archiveBudget
	state string
	scope recordScope
	block uint64
}

var roomUser = principal.Principal{UID: 1000, Account: "user"}

func newRoomBox(t *testing.T, block uint64) *roomBox {
	t.Helper()
	state := t.TempDir()
	scope := writeRecordSessionFixture(t, state)
	return &roomBox{state: state, scope: scope, block: block, b: newRoomBudget(state, block)}
}

func newRoomBudget(state string, block uint64) *archiveBudget {
	return &archiveBudget{sessions: sessionsOf(state), probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: 1 << 40, inodes: 100_000_000}, block, nil
	}}
}

// scriptTake is the take d.record asks for: 512 MB at most, its layers kept.
func scriptTake(out string, seconds float64) *schema.RecordArgs {
	yes, mb := true, int64(512)
	return &schema.RecordArgs{Out: &out, Background: &yes, Layers: &yes, MaxMb: &mb, Seconds: &schema.NumberOrText{Number: &seconds}}
}

// smallTake is the least a take is held at.
func smallTake(out string) *schema.RecordArgs {
	args, mb := scriptTake(out, 1), int64(64)
	args.MaxMb = &mb
	return args
}

// start begins a take and lets the call that began it end, as `record --background` does.
func (r *roomBox) start(t *testing.T, args *schema.RecordArgs) (string, error) {
	t.Helper()
	d, err := r.b.beginRecording(t.Context(), r.state, roomUser, "dev", r.scope, args)
	if err != nil || d == nil {
		return "", err
	}
	workspace.NameTake(d.take, *args.Out, args.Background == nil)
	d.Close()
	return d.path, nil
}

func (r *roomBox) mustStart(t *testing.T, args *schema.RecordArgs) string {
	t.Helper()
	dir, err := r.start(t, args)
	if err != nil {
		t.Fatalf("%s was refused: %v", *args.Out, err)
	}
	return dir
}

// lease is the lock a take's recorder holds from before its first write until it exits.
func lease(t *testing.T, dir string) *os.File {
	t.Helper()
	lock, err := os.OpenFile(filepath.Join(dir, "worker.lock"), os.O_RDONLY, 0) //nolint:gosec // the test's own take
	must(t, err)
	must(t, syscall.Flock(int(lock.Fd()), syscall.LOCK_SH|syscall.LOCK_NB))
	return lock
}

// wrote plays what a recorder leaves in the take: its identity, a frame of size bytes, and its last word when it ended by itself.
func wrote(t *testing.T, dir string, size int, ended bool) {
	t.Helper()
	out := filepath.Join(dir, "output")
	must(t, os.WriteFile(filepath.Join(out, "recorder-identity.json"), []byte("{}"), 0o600))
	must(t, os.MkdirAll(filepath.Join(out, "frames"), 0o700))
	frame := filepath.Join(out, "frames", "000000.png")
	must(t, os.WriteFile(frame, nil, 0o600))
	must(t, os.Truncate(frame, int64(size)))
	if ended {
		must(t, os.WriteFile(filepath.Join(out, "recording-complete.json"), []byte("{}"), 0o600))
	}
}

// stop hands a take over as `record --stop DIR` does.
func (r *roomBox) stop(t *testing.T, out string) error {
	t.Helper()
	return r.handOver(t, out, &service.Request{Caller: service.Caller{Principal: roomUser},
		Artifact: func(_ wire.Artifact, body *os.File) error { _, err := io.Copy(io.Discard, body); return err }})
}

// handOver is a stop whose caller takes the artifact as call says.
func (r *roomBox) handOver(t *testing.T, out string, call *service.Request) error {
	t.Helper()
	yes := true
	d, err := openRecordDirectory(r.state, roomUser, "dev", r.scope, &schema.RecordArgs{Out: &out, Stop: &yes})
	if err != nil || d == nil {
		t.Fatalf("open the take: %v", err)
	}
	defer d.Close()
	bridge := &legacyBridge{r: &pyruntime.Runner{State: r.state}}
	bridge.archives.probe, bridge.archives.sessions = r.b.probe, r.b.sessions
	d.blobs = newBlobStore(r.state, r.b)
	return recordTake{recordDirectory: d, b: bridge}.Send(t.Context(), call)
}

func (r *roomBox) charged(t *testing.T) archiveUsage {
	t.Helper()
	charges, err := recordingUsage(t.Context(), r.state, roomUser.UID, r.block)
	must(t, err)
	return charges.owner
}

func there(path string) bool { _, err := os.Lstat(path); return err == nil }

// The day this was found (12-22): two takes of 200 KB whose recorders had ended held 6.6 GiB each, 50,016 files of 128 KiB, and every
// further recording of the account was refused. Many short takes in a row, stopped or left behind by a script that died, all start.
func TestManyShortTakesInARowAllStart(t *testing.T) {
	r := newRoomBox(t, zfsBlock)
	for i := range 60 {
		out := fmt.Sprintf("/caller/short%d", i)
		dir := r.mustStart(t, scriptTake(out, 25))
		held := lease(t, dir)
		wrote(t, dir, 50_000, i%3 != 0) // each third recorder is killed before its last word
		must(t, held.Close())
		if i%2 == 0 {
			must(t, r.stop(t, out))
		}
	}
	if got := r.charged(t); got.bytes > 60*(1<<20) {
		t.Fatalf("60 takes of 50 KB are charged %d MiB", got.bytes>>20)
	}
}

// Takes that record at once on several devices each hold what their own call can write.
func TestTakesOfEightDevicesAtOnceFitOneShare(t *testing.T) {
	r := newRoomBox(t, zfsBlock)
	for i := range 8 {
		held := lease(t, r.mustStart(t, scriptTake(fmt.Sprintf("/caller/at-once%d", i), 25)))
		t.Cleanup(func() { _ = held.Close() })
	}
}

// Whatever ended before, the takes that record can never write past the share: what is charged is at least all of their --max-mb and
// what the others left, and the next one is refused.
func TestRecordingTakesCannotPassTheShare(t *testing.T) {
	r := newRoomBox(t, 4096)
	const left = 3 << 20
	for i := range 5 {
		dir := r.mustStart(t, scriptTake(fmt.Sprintf("/caller/left%d", i), 5))
		wrote(t, dir, left, true)
	}
	running := uint64(0)
	for i := range 100 {
		dir, err := r.start(t, scriptTake(fmt.Sprintf("/caller/running%d", i), 60))
		if err != nil {
			if !errors.Is(err, errArchiveSpace) {
				t.Fatal(err)
			}
			break
		}
		held := lease(t, dir)
		t.Cleanup(func() { _ = held.Close() })
		wrote(t, dir, 1000, false)
		running++
	}
	may := running*(512<<20) + 5*left
	if got := r.charged(t).bytes; got < may || got > archiveUIDBytes || running < 20 {
		t.Fatalf("%d running takes may reach %d MiB and are charged %d MiB of %d", running, may>>20, got>>20, archiveUIDBytes>>20)
	}
}

// A take that wrote more than it was held at is counted at what it wrote, while it still records.
func TestATakePastItsHoldCountsAtWhatItWrote(t *testing.T) {
	r := newRoomBox(t, 4096)
	dir := r.mustStart(t, smallTake("/caller/past"))
	held := lease(t, dir)
	defer func() { _ = held.Close() }()
	wrote(t, dir, 150<<20, false) // it is held at 64 MB, its layers and an entry a frame
	if got := r.charged(t).bytes; got < 150<<20 {
		t.Fatalf("a recording take with 150 MiB on disk is charged %d MiB", got>>20)
	}
}

// A core that stops in the middle of a take leaves it in one of three states; none may keep room nobody can write.
func TestACoreThatStopsInTheMiddleOfATake(t *testing.T) {
	most := holding(takeSize(scriptTake("/caller/mid", 25)), zfsBlock).bytes
	restarted := func(t *testing.T, r *roomBox) {
		t.Helper()
		must(t, sweepPrivateIO(r.state, sessionsOf(r.state)))
		r.b = newRoomBudget(r.state, zfsBlock)
	}
	t.Run("before its recorder began", func(t *testing.T) {
		r := newRoomBox(t, zfsBlock)
		dir := r.mustStart(t, scriptTake("/caller/mid", 25))
		restarted(t, r)
		if got := r.charged(t).bytes; got != most {
			t.Fatalf("a recorder may still be starting: charged %d, want %d", got, most)
		}
		old := time.Now().Add(-2 * time.Minute)
		must(t, os.Chtimes(filepath.Join(dir, "identity.json"), old, old))
		restarted(t, r)
		if there(dir) || r.charged(t) != (archiveUsage{}) {
			t.Fatalf("a take that never began is kept and charged %+v", r.charged(t))
		}
		r.mustStart(t, scriptTake("/caller/mid", 25)) // its name is free again
	})
	t.Run("while it records", func(t *testing.T) {
		r := newRoomBox(t, zfsBlock)
		dir := r.mustStart(t, scriptTake("/caller/mid", 25))
		held := lease(t, dir)
		recorder := exec.CommandContext(t.Context(), "sleep", "600") // it has the lock's descriptor, as a recorder has
		recorder.ExtraFiles = []*os.File{held}
		must(t, recorder.Start())
		must(t, held.Close())
		wrote(t, dir, 50_000, false)
		restarted(t, r)
		if got := r.charged(t).bytes; got != most {
			t.Fatalf("its recorder outlived the core and may still write: charged %d, want %d", got, most)
		}
		must(t, recorder.Process.Kill())
		_ = recorder.Wait()
		if got := r.charged(t).bytes; got < 50_000 || got > 1<<20 {
			t.Fatalf("its recorder was killed: charged %d bytes for a frame of 50,000", got)
		}
		must(t, r.stop(t, "/caller/mid")) // what it wrote is still its owner's
	})
	t.Run("while it is handed over", func(t *testing.T) {
		r := newRoomBox(t, zfsBlock)
		dir := r.mustStart(t, scriptTake("/caller/mid", 25))
		wrote(t, dir, 50_000, true)
		half := filepath.Join(dir, ".artifact-1.tar")
		must(t, os.WriteFile(half, make([]byte, 40_000), 0o600))
		restarted(t, r)
		if got := r.charged(t).bytes; there(half) || got < 50_000 || got > 1<<20 {
			t.Fatalf("half an archive is there %t, charged %d", there(half), got)
		}
		must(t, r.stop(t, "/caller/mid"))
	})
}

// smallShare makes the account's share size bytes, so a test fills it with small files.
func (r *roomBox) smallShare(size uint64) { r.b.uidLimit = size }

// No take goes because another call wants room, whatever the core believes of its hand-over: bytes that went into a pipe, or a blob that
// was announced, are no proof that the caller has the recording, and the take may be the only copy.
func TestATakeStaysWhenAnotherCallWantsRoom(t *testing.T) {
	remote := &remoteStop{}
	for name, tc := range map[string]struct {
		call   *service.Request
		size   int
		beside uint64 // room for the next take beside what the hand-over left in the caller's store, never beside the take as well
	}{
		"the caller was killed before it read a byte": {&service.Request{Caller: service.Caller{Principal: roomUser},
			Artifact: func(wire.Artifact, *os.File) error { return nil }}, 100, 4096}, // it all fits the pipe, also the 8 KiB one of an account with many pipes
		"the caller read it and could not write it down": {&service.Request{Caller: service.Caller{Principal: roomUser},
			Artifact: func(_ wire.Artifact, body *os.File) error { _, err := io.Copy(io.Discard, body); return err }}, 3 << 20, 4096},
		"a remote caller never fetched it": {remote.call(roomUser), 5 << 20, 6 << 20},
	} {
		t.Run(name, func(t *testing.T) {
			r := newRoomBox(t, 4096)
			remote.store = newBlobStore(r.state, r.b)
			dir := r.mustStart(t, scriptTake("/caller/only-copy", 1))
			wrote(t, dir, tc.size, true)
			must(t, r.handOver(t, "/caller/only-copy", tc.call)) // the core saw nothing wrong
			next := scriptTake("/caller/next", 1)
			r.smallShare(holding(takeSize(next), 4096).bytes + tc.beside)
			if _, err := r.start(t, next); !errors.Is(err, errArchiveSpace) {
				t.Fatalf("a take started past the share: %v", err)
			}
			if !there(dir) {
				t.Fatal("the only copy of the recording was removed for another call's room")
			}
			var again int64
			must(t, r.handOver(t, "/caller/only-copy", &service.Request{Caller: service.Caller{Principal: roomUser},
				Artifact: func(_ wire.Artifact, body *os.File) (err error) { again, err = io.Copy(io.Discard, body); return err }}))
			if again < int64(tc.size) {
				t.Fatalf("a second stop handed over %d bytes of a frame of %d", again, tc.size)
			}
		})
	}
}

// refusal is the budget's answer to a start that must not fit.
func (r *roomBox) refusal(t *testing.T, args *schema.RecordArgs) *room.Refusal {
	t.Helper()
	_, err := r.start(t, args)
	var refused *room.Refusal
	if !errors.As(err, &refused) {
		t.Fatalf("not refused: %v", err)
	}
	return refused
}

// A refusal names the takes that hold the room, and a command that frees it: the stop of a take that records gives back what it did
// not write. A stop of one that ended gives nothing back, so it is not told.
func TestTheStopARefusalNamesFreesRoom(t *testing.T) {
	r := newRoomBox(t, 4096)
	next := smallTake("/caller/next")
	need := holding(takeSize(next), 4096).bytes
	ended := r.mustStart(t, smallTake("/caller/ended"))
	wrote(t, ended, 20<<20, true)
	running := r.mustStart(t, smallTake("/caller/still running"))
	held := lease(t, running)
	wrote(t, running, 1<<20, false)
	before := r.charged(t).bytes
	r.smallShare(before + need - 40<<20)
	refused := r.refusal(t, next)
	for _, want := range []string{"Recordings that hold room: 2", "'/caller/still running' on device dev 0.1 GiB (still recording)", "/caller/ended on device dev 20 MiB"} {
		if !strings.Contains(refused.What, want) {
			t.Errorf("the refusal does not say %q: %s", want, refused.What)
		}
	}
	if refused.Step.Said("").Next != "frostline --device dev record --stop '/caller/still running'" || refused.Removes {
		t.Fatalf("next: %s", refused.Step.Said("").Next)
	}
	must(t, held.Close()) // the stop ends the recorder, then hands the take over
	must(t, r.stop(t, "/caller/still running"))
	if now := r.charged(t).bytes; now+40<<20 > before {
		t.Fatalf("the stop left %d MiB charged of %d", now>>20, before>>20)
	}
	r.mustStart(t, next)
}

// With takes that ended alone, the device's next start is what frees their room.
func TestTheDeviceStartARefusalNamesFreesRoom(t *testing.T) {
	r := newRoomBox(t, 4096)
	next := smallTake("/caller/next")
	dir := r.mustStart(t, smallTake("/caller/ended"))
	wrote(t, dir, 100<<20, true)
	must(t, r.stop(t, "/caller/ended")) // the stop keeps the take and its archive beside it
	r.smallShare(holding(takeSize(next), 4096).bytes + 100<<20)
	refused := r.refusal(t, next)
	if hint := refused.Step.Said("").Hint; refused.Step.Said("").Next != "frostline device list" || !refused.Removes || // the device may be another agent's work: no command ends it
		!strings.Contains(hint, "the next start of device dev removes the recordings of its last session and frees 0.2 GiB") || strings.Contains(hint, "/caller/ended") {
		t.Fatalf("next: %s, %s", refused.Step.Said("").Next, hint)
	}
	boot, err := recordBootID()
	must(t, err)
	session, err := json.Marshal(recordSession{ID: "after", State: "ready", Boot: boot})
	must(t, err)
	store := testOwners(t)
	seedSession(t, store, "dev", session) // the device was started again
	recordStores.Store(r.state, store)
	r.scope.SessionID, r.b.sessions = "after", sessionsOf(r.state)
	r.mustStart(t, next)
	if there(dir) {
		t.Fatal("the last session's take is still there")
	}
}

// A take that writes a second copy outside its folder while it records (the raw frames of --native, the whole frames an --element or
// --rect take is cut from) holds that copy against the disk's floor, and not in the account's share (#3010 needs two open native takes
// and two others in one). It lets go of it when its recorder is gone.
func TestTheCopyATakeWritesOutsideItsFolderIsHeldAgainstTheDiskAlone(t *testing.T) {
	yes, some, most := true, "0,0,10,10", int64(lifecycleverbs.TakeCapMB)
	for name, open := range map[string]schema.RecordArgs{
		"--native":  {Background: &yes, Native: &yes},
		"--element": {Background: &yes, Element: &some, MaxMb: &most},
		"--rect":    {Background: &yes, Rect: &some, MaxMb: &most},
	} {
		t.Run(name, func(t *testing.T) {
			start := func(r *roomBox, i int) (string, error) {
				args, out := open, fmt.Sprintf("/caller/copy%d", i)
				args.Out = &out
				return r.start(t, &args)
			}
			const folder = lifecycleverbs.TakeCapMB << 20
			roomy := newRoomBox(t, zfsBlock)
			for i := range 4 {
				if _, err := start(roomy, i); err != nil {
					t.Fatalf("take %d has no room on a disk far from full: %v", i, err)
				}
			}
			if got := roomy.charged(t).bytes; got < 4*folder || got > 5*folder {
				t.Fatalf("four takes are charged %d MiB to the share, want their folders alone", got>>20)
			}

			r := newRoomBox(t, zfsBlock)
			r.b.probe = func(string) (archiveUsage, uint64, error) { // room for two takes and their copies above the floor, not for three
				return archiveUsage{bytes: archiveDiskFloor + 5*folder, inodes: 100_000_000}, zfsBlock, nil
			}
			dirs := []string{}
			for i := range 2 {
				dir, err := start(r, i)
				must(t, err)
				dirs = append(dirs, dir)
			}
			var refused *room.Refusal
			if _, err := start(r, 2); !errors.As(err, &refused) || !strings.Contains(refused.What, "the box is short of disk") {
				t.Fatalf("a third take could write past the disk's floor: %v", err)
			}
			wrote(t, dirs[0], 50_000, true) // its recorder is gone, and its copy with it
			_, err := start(r, 2)
			must(t, err)
		})
	}
}
