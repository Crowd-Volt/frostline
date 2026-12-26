//go:build linux

//nolint:gosec // fixtures of saved homes in a folder of the test's own
package saveddata

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

// watch reports what happens in folders from here on: the returned call gives the events so far in their order, each as KIND NAME
// (open "" is the folder itself being opened to be listed).
func watch(t *testing.T, mask uint32, folders ...string) func() []string {
	t.Helper()
	fd, err := unix.InotifyInit1(unix.IN_CLOEXEC | unix.IN_NONBLOCK)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = unix.Close(fd) })
	for _, folder := range folders {
		if _, err := unix.InotifyAddWatch(fd, folder, mask); err != nil {
			t.Fatal(err)
		}
	}
	kinds := []struct {
		name string
		bit  uint32
	}{{"open", unix.IN_OPEN}, {"make", unix.IN_CREATE}, {"move", unix.IN_MOVED_FROM}, {"drop", unix.IN_DELETE}, {"close", unix.IN_CLOSE}}
	return func() []string {
		var out []string
		buf := make([]byte, 1<<20)
		for {
			n, err := unix.Read(fd, buf)
			if errors.Is(err, unix.EAGAIN) {
				return out
			}
			if err != nil {
				t.Fatal(err)
			}
			for b := buf[:n]; len(b) > 0; {
				bits, size := binary.NativeEndian.Uint32(b[4:]), binary.NativeEndian.Uint32(b[12:])
				if bits&unix.IN_Q_OVERFLOW != 0 {
					t.Fatal("events were lost")
				}
				name := string(bytes.TrimRight(b[16:16+size], "\x00"))
				for _, k := range kinds {
					if bits&k.bit != 0 {
						out = append(out, k.name+" "+name)
					}
				}
				b = b[16+size:]
			}
		}
	}
}

// note and stage are the note and the half of a clone into key's store of bundle.
func (r *rig) note(key string) string {
	return filepath.Join(r.state, "appdata", ".copies", bundle+","+key)
}

func (r *rig) stage(key string) string {
	return filepath.Join(r.state, "appdata", key, "."+bundle+".fork-new")
}

func (r *rig) there(path string) bool {
	r.t.Helper()
	_, err := os.Lstat(path)
	if err != nil && !os.IsNotExist(err) {
		r.t.Fatal(err)
	}
	return err == nil
}

func (r *rig) devices(n int) {
	r.t.Helper()
	for i := range n {
		if err := os.MkdirAll(r.store(fmt.Sprintf("a-%04d", i), bundle), 0o755); err != nil {
			r.t.Fatal(err)
		}
	}
}

// What a core opens in the saved data as it starts does not grow with what is saved.
func TestAStartOpensNoMoreWhenAThousandDevicesAreKept(t *testing.T) {
	opened := func(devices int) []string {
		r := newRig(t)
		r.devices(devices)
		r.write(r.note("fork1"), "")
		r.write(filepath.Join(r.stage("fork1"), "home", "partial.txt"), "half")
		seen := watch(t, unix.IN_OPEN, filepath.Join(r.state, "appdata"))
		if n, err := r.data.DropStages(t.Context()); err != nil || n != 1 {
			t.Fatalf("DropStages = %d, %v", n, err)
		}
		return slices.Compact(seen()) // the kernel makes one of like events in a row, unless they were read in between
	}
	none, many := opened(0), opened(1000)
	if len(none) == 0 || !slices.Equal(none, many) {
		t.Fatalf("a start opened %d with no old devices and %d with 1000: %q", len(none), len(many), many[:min(len(many), 9)])
	}
	if slices.Contains(many, "open ") {
		t.Fatalf("a start listed the saved data: %q", many)
	}
}

// The note is there before the half-made copy and goes after it, whether the copy is published or cut short; a snapshot leaves none.
func TestACopyIsWrittenDownBeforeItBegins(t *testing.T) {
	r := newRig(t)
	live := t.TempDir()
	for i := range 20 {
		r.write(filepath.Join(live, "Documents", fmt.Sprint("f", i)), "x")
	}
	clone := func(ctx context.Context) error {
		_, err := r.data.CloneLive(ctx, &ports.LiveClone{Home: live, From: "parent", Into: ports.StoreRef{Key: "fork1", Bundle: bundle}})
		return err
	}
	stage, note := filepath.Base(r.stage("fork1")), filepath.Base(r.note("fork1"))
	only := func(events []string) (out []string) {
		for _, e := range events {
			if strings.HasSuffix(e, " "+stage) || strings.HasSuffix(e, " "+note) {
				out = append(out, e)
			}
		}
		return out
	}
	for _, folder := range []string{filepath.Dir(r.note("fork1")), filepath.Dir(r.stage("fork1"))} {
		if err := os.MkdirAll(folder, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	seen := watch(t, unix.IN_CREATE|unix.IN_DELETE|unix.IN_MOVED_FROM, filepath.Dir(r.note("fork1")), filepath.Dir(r.stage("fork1")))
	short := &lateCtx{Context: t.Context()}
	short.n.Store(4)
	if err := clone(short); err == nil {
		t.Fatal("a copy cut short was published")
	}
	if got, want := only(seen()), []string{"make " + note, "make " + stage, "drop " + stage, "drop " + note}; !slices.Equal(got, want) {
		t.Fatalf("a copy cut short: %q, want %q", got, want)
	}
	if err := clone(t.Context()); err != nil {
		t.Fatal(err)
	}
	if got, want := only(seen()), []string{"make " + note, "make " + stage, "move " + stage, "drop " + note}; !slices.Equal(got, want) {
		t.Fatalf("a copy: %q, want %q", got, want)
	}
	save := &ports.SnapshotSave{Member: "@bob", Name: "login", App: bundle, From: ports.StoreRef{Key: "@bob", Bundle: bundle}}
	if _, err := r.data.Save(t.Context(), save); err != nil {
		t.Fatal(err)
	}
	into := &ports.SnapshotRestore{Member: "@bob", Name: "login", Into: ports.StoreRef{Key: "fork2", Bundle: bundle}, InUse: func(context.Context) (bool, error) { return false, nil }}
	if _, err := r.data.Restore(t.Context(), into); err != nil {
		t.Fatal(err)
	}
	if got, want := seen(), []string{"make " + filepath.Base(r.note("fork2")), "drop " + filepath.Base(r.note("fork2"))}; !slices.Equal(got, want) {
		t.Fatalf("a snapshot and a restore wrote down %q, want %q", got, want)
	}
	into.Into.Key, into.LimitMiB = "fork3", 1
	r.write(filepath.Join(r.store("@bob", bundle), "home", "Documents", "big"), strings.Repeat("x", 2<<20))
	save.Name, into.Name = "big", "big"
	if _, err := r.data.Save(t.Context(), save); err != nil {
		t.Fatal(err)
	}
	seen()
	if _, err := r.data.Restore(t.Context(), into); err == nil {
		t.Fatal("a snapshot over the limit was put back")
	}
	if r.there(r.stage("fork3")) || r.there(r.note("fork3")) || !slices.Equal(seen(), []string{"make " + filepath.Base(r.note("fork3")), "drop " + filepath.Base(r.note("fork3"))}) {
		t.Fatalf("a restore cut short left its half %v, its note %v", r.there(r.stage("fork3")), r.there(r.note("fork3")))
	}
}

// blockCtx tells that the copy asked for its end once the half-made copy is there, and never answers.
type blockCtx struct {
	context.Context
	stage string
}

func (c blockCtx) Err() error {
	if _, err := os.Lstat(filepath.Join(c.stage, "home")); err == nil {
		_, _ = os.Stdout.WriteString("copying\n")
		select {}
	}
	return nil
}

// A process killed in the middle of a copy leaves its half and the note; the next core removes both, and nothing else.
func TestACopyKilledInTheMiddleIsRemovedAtTheNextStart(t *testing.T) {
	if state := os.Getenv("SAVEDDATA_KILLED_COPY"); state != "" {
		r := &rig{t: t, state: state, data: Data{State: state}}
		_, err := r.data.CloneLive(blockCtx{t.Context(), r.stage("fork1")}, &ports.LiveClone{Home: filepath.Join(r.store("@bob", bundle), "home"),
			From: "parent", Into: ports.StoreRef{Key: "fork1", Bundle: bundle}})
		t.Fatalf("the copy ended: %v", err)
	}
	r := newRig(t)
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestACopyKilledInTheMiddleIsRemovedAtTheNextStart$")
	cmd.Env = append(os.Environ(), "SAVEDDATA_KILLED_COPY="+r.state)
	out, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	said := make([]byte, 64)
	n, _ := out.Read(said)
	_ = cmd.Process.Kill()
	_ = cmd.Wait()
	if !strings.Contains(string(said[:n]), "copying") || !r.there(r.stage("fork1")) || !r.there(r.note("fork1")) {
		t.Fatalf("the killed copy said %q, half %v, note %v", said[:n], r.there(r.stage("fork1")), r.there(r.note("fork1")))
	}
	if n, err := r.data.DropStages(t.Context()); err != nil || n != 1 {
		t.Fatalf("DropStages = %d, %v", n, err)
	}
	if r.there(r.stage("fork1")) || r.there(r.note("fork1")) || !r.there(filepath.Join(r.store("@bob", bundle), "home")) {
		t.Fatal("the half or its note stayed, or saved data went")
	}
	if n, err := r.data.DropStages(t.Context()); err != nil || n != 0 {
		t.Fatalf("a second start: %d %v", n, err)
	}
}

// A note without a half (the power went between the two, or right after the copy was published) is removed; the store stays.
func TestANoteWithoutAHalfIsHarmless(t *testing.T) {
	r := newRig(t)
	r.write(r.note("@bob"), "")
	r.write(r.note("nobody"), "")
	r.write(filepath.Join(r.state, "appdata", ".copies", "no note of ours"), "")
	if n, err := r.data.DropStages(t.Context()); err != nil || n != 0 {
		t.Fatalf("DropStages = %d, %v", n, err)
	}
	if r.there(r.note("@bob")) || r.there(r.note("nobody")) || !r.there(filepath.Join(r.store("@bob", bundle), "home")) {
		t.Fatal("a note stayed, or saved data went")
	}
}

// The note of a removed half goes while the store's lock is still held: a copy that begins right after writes its own.
func TestAStartStrikesTheNoteUnderTheStoresLock(t *testing.T) {
	r := newRig(t)
	r.write(r.note("fork1"), "")
	r.write(filepath.Join(r.stage("fork1"), "home", "partial.txt"), "half")
	lock := "." + bundle + ".lock"
	r.write(filepath.Join(r.state, "appdata", "fork1", lock), "")
	seen := watch(t, unix.IN_DELETE|unix.IN_CLOSE, filepath.Dir(r.note("fork1")), filepath.Dir(r.stage("fork1")))
	if n, err := r.data.DropStages(t.Context()); err != nil || n != 1 {
		t.Fatalf("DropStages = %d, %v", n, err)
	}
	var got []string
	for _, e := range seen() {
		if e == "close "+lock || strings.HasPrefix(e, "drop ") {
			got = append(got, e)
		}
	}
	if want := []string{"drop " + filepath.Base(r.stage("fork1")), "drop " + filepath.Base(r.note("fork1")), "close " + lock}; !slices.Equal(got, want) {
		t.Fatalf("a start did %q, want %q", got, want)
	}
}

// A copy that is being made holds its store's lock: a start waits for it and never takes its half or its note away.
func TestAStartLeavesACopyThatIsBeingMade(t *testing.T) {
	r := newRig(t)
	release, err := lockStore(t.Context(), r.store("fork1", bundle), false)
	if err != nil {
		t.Fatal(err)
	}
	defer release()
	r.write(r.note("fork1"), "")
	r.write(filepath.Join(r.stage("fork1"), "home", "partial.txt"), "half")
	ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
	defer cancel()
	if n, err := r.data.DropStages(ctx); err == nil || n != 0 {
		t.Fatalf("DropStages = %d, %v", n, err)
	}
	if n, err := r.data.DropLostStages(ctx); err == nil || n != 0 {
		t.Fatalf("DropLostStages = %d, %v", n, err)
	}
	if !r.there(filepath.Join(r.stage("fork1"), "home", "partial.txt")) || !r.there(r.note("fork1")) {
		t.Fatal("a copy that is being made lost its half or its note")
	}
}

// The look through every folder finds a half nothing wrote down; it is not repeated for a week, and one that did not come to its
// end counts for nothing.
func TestTheLookThroughEveryFolderFindsWhatNothingWroteDown(t *testing.T) {
	r := newRig(t)
	r.devices(50)
	root, looked := filepath.Join(r.state, "appdata"), filepath.Join(r.state, "appdata", ".copies", ".looked")
	lost := r.stage("old")
	r.write(filepath.Join(lost, "home", "partial.txt"), "half")
	if n, err := r.data.DropStages(t.Context()); err != nil || n != 0 || !r.there(lost) {
		t.Fatalf("a start took a half nothing wrote down: %d %v", n, err)
	}
	cut := &lateCtx{Context: t.Context()}
	cut.n.Store(5)
	if _, err := r.data.DropLostStages(cut); err == nil || r.there(looked) || !r.there(lost) {
		t.Fatalf("a look cut short: %v, counted %v, the half is there %v", err, r.there(looked), r.there(lost))
	}
	seen := watch(t, unix.IN_OPEN, root)
	if n, err := r.data.DropLostStages(t.Context()); err != nil || n != 1 || r.there(lost) || !r.there(looked) {
		t.Fatalf("DropLostStages = %d, %v, counted %v", n, err, r.there(looked))
	}
	if got := seen(); len(got) < 50 {
		t.Fatalf("a look opened %d folders of 52", len(got))
	}
	r.write(filepath.Join(lost, "home", "partial.txt"), "half")
	seen()
	if n, err := r.data.DropLostStages(t.Context()); err != nil || n != 0 || len(seen()) != 0 {
		t.Fatalf("a second look in the same week: %d %v", n, err)
	}
	old := time.Now().Add(-8 * 24 * time.Hour)
	if err := os.Chtimes(looked, old, old); err != nil {
		t.Fatal(err)
	}
	if n, err := r.data.DropLostStages(t.Context()); err != nil || n != 1 || r.there(lost) {
		t.Fatalf("a look after a week: %d %v", n, err)
	}
	if n, err := r.data.DropLostStages(t.Context()); err != nil || n != 0 || len(seen()) == 0 {
		t.Fatalf("the look after that: %d %v", n, err)
	}
	ahead := time.Now().Add(24 * time.Hour) // the clock was wrong when it was written
	if err := os.Chtimes(looked, ahead, ahead); err != nil {
		t.Fatal(err)
	}
	seen()
	if n, err := r.data.DropLostStages(t.Context()); err != nil || n != 0 || len(seen()) == 0 {
		t.Fatalf("a look dated in the future counted: %d %v", n, err)
	}
}

// A half that could not be removed keeps its note for the next start, and a look that left one behind counts for nothing.
func TestAHalfThatCannotBeRemovedIsTriedAgain(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("nothing is refused to root")
	}
	r := newRig(t)
	r.write(r.note("fork1"), "")
	r.write(filepath.Join(r.stage("fork1"), "home", "partial.txt"), "half")
	r.write(filepath.Join(r.state, "appdata", "fork1", "."+bundle+".lock"), "")
	device := filepath.Join(r.state, "appdata", "fork1")
	if err := os.Chmod(device, 0o500); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(device, 0o700) })
	if n, err := r.data.DropStages(t.Context()); err == nil || n != 0 || !r.there(r.note("fork1")) {
		t.Fatalf("DropStages = %d, %v, the note is there %v", n, err, r.there(r.note("fork1")))
	}
	if n, err := r.data.DropLostStages(t.Context()); err == nil || n != 0 || r.there(filepath.Join(r.state, "appdata", ".copies", ".looked")) {
		t.Fatalf("DropLostStages = %d, %v", n, err)
	}
	if err := os.Chmod(device, 0o700); err != nil {
		t.Fatal(err)
	}
	if n, err := r.data.DropStages(t.Context()); err != nil || n != 1 || r.there(r.stage("fork1")) || r.there(r.note("fork1")) {
		t.Fatalf("the next start: %d, %v", n, err)
	}
}

// A device and an app whose names together make no file name are copied all the same, without a note.
func TestACopyWithNamesTooLongForANoteIsMade(t *testing.T) {
	r := newRig(t)
	long := "com.example." + strings.Repeat("a", 200)
	into := ports.StoreRef{Key: "@" + strings.Repeat("b", 60), Bundle: long}
	if _, err := r.data.CloneLive(t.Context(), &ports.LiveClone{Home: filepath.Join(r.store("@bob", bundle), "home"), From: "parent", Into: into}); err != nil {
		t.Fatal(err)
	}
	if !r.there(filepath.Join(r.store(into.Key, long), "home")) {
		t.Fatal("no copy")
	}
}
