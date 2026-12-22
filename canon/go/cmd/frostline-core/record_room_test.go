package main

import (
	"context"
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
	yes := true
	d, err := openRecordDirectory(r.state, roomUser, "dev", r.scope, &schema.RecordArgs{Out: &out, Stop: &yes})
	if err != nil || d == nil {
		t.Fatalf("open the take: %v", err)
	}
	defer d.Close()
	bridge := &legacyBridge{r: &pyruntime.Runner{State: r.state}}
	bridge.archives.probe, bridge.archives.sessions = r.b.probe, r.b.sessions
	return recordTake{recordDirectory: d, b: bridge}.Send(t.Context(), &service.Request{Caller: service.Caller{Principal: roomUser},
		Artifact: func(_ wire.Artifact, body *os.File) error { _, err := io.Copy(io.Discard, body); return err }})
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

// Takes their caller has are kept while there is room, and make room when a call needs it: the oldest first, no more than it takes, and
// never one that records or that nobody has collected.
func TestTakesTheirCallerHasMakeRoom(t *testing.T) {
	r := newRoomBox(t, 4096)
	at := time.Now().Add(-time.Hour)
	dirs := map[string]string{}
	for i, name := range []string{"first", "second", "third", "nobody-has"} {
		out := "/caller/" + name
		dirs[name] = r.mustStart(t, scriptTake(out, 1))
		wrote(t, dirs[name], 20<<20, true)
		if name == "nobody-has" {
			continue
		}
		must(t, r.stop(t, out))
		when := at.Add(time.Duration(i) * time.Minute)
		must(t, os.Chtimes(filepath.Join(dirs[name], "collected"), when, when))
	}
	kept := func() (names []string) {
		for _, name := range []string{"first", "second", "third", "nobody-has"} {
			if there(dirs[name]) {
				names = append(names, name)
			}
		}
		return names
	}
	args := scriptTake("/caller/next", 1)
	need := holding(takeSize(args), 4096).bytes
	r.smallShare(need + 170<<20) // 140 MiB are there: it fits as it is
	r.mustStart(t, args)
	if got := kept(); len(got) != 4 {
		t.Fatalf("takes went with room to spare: %v are left", got)
	}

	other := scriptTake("/caller/other", 1)
	r.smallShare(2*need + 110<<20) // one take of 40 MiB (its frame and its archive) must go
	r.mustStart(t, other)
	if got := kept(); strings.Join(got, " ") != "second third nobody-has" {
		t.Fatalf("left: %v, want all but the oldest its caller has", got)
	}

	// Nothing goes when it would not be enough: the refusal is the same with the takes there.
	r.smallShare(2*need + 60<<20)
	if _, err := r.start(t, scriptTake("/caller/too-big", 1)); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("a take past the share started: %v", err)
	}
	if got := kept(); strings.Join(got, " ") != "second third nobody-has" {
		t.Fatalf("takes went for a call that was refused: %v are left", got)
	}
}

// A take that is being stopped is not its caller's yet, whatever its marks say, and a failed hand-over does not mark it.
func TestATakeInACallOrHalfSentDoesNotGo(t *testing.T) {
	r := newRoomBox(t, 4096)
	dir := r.mustStart(t, scriptTake("/caller/kept", 1))
	wrote(t, dir, 1<<20, true)
	yes, out := true, "/caller/kept"
	d, err := openRecordDirectory(r.state, roomUser, "dev", r.scope, &schema.RecordArgs{Out: &out, Stop: &yes})
	if err != nil || d == nil {
		t.Fatalf("open the take: %v", err)
	}
	bridge := &legacyBridge{r: &pyruntime.Runner{State: r.state}}
	bridge.archives.probe, bridge.archives.sessions = r.b.probe, r.b.sessions
	broken := errors.New("the caller went away")
	sendErr := recordTake{recordDirectory: d, b: bridge}.Send(t.Context(), &service.Request{Caller: service.Caller{Principal: roomUser},
		Artifact: func(wire.Artifact, *os.File) error { return broken }})
	if !errors.Is(sendErr, broken) || there(filepath.Join(dir, "collected")) {
		t.Fatalf("a hand-over that failed (%v) marked the take as its caller's", sendErr)
	}
	must(t, os.WriteFile(filepath.Join(dir, "collected"), nil, 0o600))
	args := scriptTake("/caller/next", 1)
	r.smallShare(holding(takeSize(args), 4096).bytes + 1<<20)
	if _, err := r.start(t, args); !errors.Is(err, errArchiveSpace) || !there(dir) {
		t.Fatalf("a take a call holds open went (there %t): %v", there(dir), err)
	}
	d.Close()
	r.mustStart(t, args)
	if there(dir) {
		t.Fatal("a take its caller has stayed in the way of the next one")
	}
}

// The refusal names the takes that hold the room and the command that frees it, and the command does what it says.
func TestTheRefusalNamesTheTakesAndTheCommandThatWorks(t *testing.T) {
	r := newRoomBox(t, 4096)
	args := smallTake("/caller/next")
	need := holding(takeSize(args), 4096).bytes
	r.smallShare(need + 170<<20)
	big := r.mustStart(t, smallTake("/caller/my take"))
	wrote(t, big, 160<<20, true)
	small := r.mustStart(t, args)
	wrote(t, small, 20<<20, true)
	again := smallTake("/caller/again")
	_, err := r.start(t, again)
	var refused *room.Refusal
	if !errors.As(err, &refused) {
		t.Fatalf("not refused: %v", err)
	}
	for _, want := range []string{"2 recordings hold room", "'/caller/my take' on device dev 0.2 GiB", "/caller/next on device dev 20 MiB"} {
		if !strings.Contains(refused.What, want) {
			t.Errorf("the refusal does not say %q: %s", want, refused.What)
		}
	}
	if !strings.HasPrefix(refused.Next, "frostline record --stop '/caller/my take' --device dev   (") {
		t.Fatalf("next: %s", refused.Next)
	}
	must(t, r.stop(t, "/caller/my take"))
	r.mustStart(t, again)
	if there(big) || !there(small) {
		t.Fatalf("after the stop: the stopped take is there %t, the other %t", there(big), there(small))
	}
}

// A take whose archive does not fit is not told to stop itself.
func TestATakeWithNoRoomForItsArchiveIsNotToldToStopItself(t *testing.T) {
	r := newRoomBox(t, 4096)
	dir := r.mustStart(t, scriptTake("/caller/self", 1))
	wrote(t, dir, 30<<20, true)
	r.smallShare(50 << 20)
	yes, out := true, "/caller/self"
	d, err := openRecordDirectory(r.state, roomUser, "dev", r.scope, &schema.RecordArgs{Out: &out, Stop: &yes})
	if err != nil || d == nil {
		t.Fatalf("open the take: %v", err)
	}
	defer d.Close()
	_, err = r.b.reserveTar(t.Context(), r.state, roomUser, d)
	var refused *room.Refusal
	if !errors.Is(err, lifecycleverbs.ErrTakeSpace) || !errors.As(err, &refused) {
		t.Fatalf("not refused: %v", err)
	}
	if strings.Contains(refused.Next, "/caller/self") || strings.Contains(refused.What, "/caller/self") {
		t.Fatalf("told to stop the take that is being stopped: %v", refused)
	}
}

// A cancelled call removes nothing.
func TestACancelledCallLetsNothingGo(t *testing.T) {
	r := newRoomBox(t, 4096)
	dir := r.mustStart(t, scriptTake("/caller/has", 1))
	wrote(t, dir, 1<<20, true)
	must(t, r.stop(t, "/caller/has"))
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	r.smallShare(1 << 20)
	if _, err := r.b.reserve(ctx, r.state, "user", roomUser.UID, 512, 1); !errors.Is(err, context.Canceled) || !there(dir) {
		t.Fatalf("a cancelled call: %v, the take is there %t", err, there(dir))
	}
}
