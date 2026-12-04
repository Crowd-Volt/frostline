package saveddata

import (
	"context"
	"os"
	"path/filepath"
	"strconv"
	"sync/atomic"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

// A live clone reads the home through the descriptor the fork's hold pinned (/proc/self/fd/N/.), fills only an empty store, and
// is never published when its context ends first (a copy that outlived the parent's hold).
func TestALiveCloneFillsAnEmptyStoreOnly(t *testing.T) {
	r := newRig(t)
	live := t.TempDir()
	r.write(filepath.Join(live, "Library", "Preferences", "app.plist"), "prefs")
	fd, err := unix.Open(live, unix.O_PATH|unix.O_DIRECTORY|unix.O_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = unix.Close(fd) }()
	home := "/proc/self/fd/" + strconv.Itoa(fd) + "/."
	into := ports.StoreRef{Key: "fork1", Bundle: bundle}
	report, err := r.data.CloneLive(t.Context(), &ports.LiveClone{Home: home, From: "parent", Into: into})
	if err != nil || report.Files != 1 {
		t.Fatalf("%+v %v", report, err)
	}
	if b, err := os.ReadFile(filepath.Join(r.store("fork1", bundle), "home", "Library", "Preferences", "app.plist")); err != nil || string(b) != "prefs" {
		t.Fatalf("the fork's store: %q %v", b, err)
	}
	if _, err := r.data.CloneLive(t.Context(), &ports.LiveClone{Home: home, From: "parent", Into: into}); savedKind(t, err).Kind != "usage" {
		t.Fatalf("a second clone into a store with data: %v", err)
	}
	if _, err := r.data.CloneLive(t.Context(), &ports.LiveClone{Home: home, From: "parent", Into: ports.StoreRef{Key: "@bob", Bundle: bundle}}); err == nil {
		t.Fatal("a clone replaced a store's saved data")
	}
	ended, cancel := context.WithDeadline(t.Context(), time.Now().Add(-time.Second))
	defer cancel()
	if _, err := r.data.CloneLive(ended, &ports.LiveClone{Home: home, From: "parent", Into: ports.StoreRef{Key: "fork2", Bundle: bundle}}); savedKind(t, err).Kind != "timeout" {
		t.Fatalf("a clone whose hold ended: %v (want a timeout, SEC-2028 F8)", err)
	}
	if _, err := os.Lstat(filepath.Join(r.store("fork2", bundle), "home")); !os.IsNotExist(err) {
		t.Fatalf("a torn clone left a home: %v", err)
	}
}

// A clone stage that a process which ended mid-clone left behind is removed when a core starts, under its store's lock; the
// store beside it is left as it is.
func TestDropStagesRemovesHalfMadeClonesOnly(t *testing.T) {
	r := newRig(t)
	r.write(filepath.Join(r.store("fork1", bundle), "home", "kept.txt"), "data")
	stage := filepath.Join(filepath.Dir(r.store("fork1", bundle)), "."+bundle+".fork-new")
	r.write(filepath.Join(stage, "home", "partial.txt"), "half")
	n, err := r.data.DropStages(t.Context())
	if err != nil || n != 1 {
		t.Fatalf("DropStages = %d, %v", n, err)
	}
	if _, err := os.Lstat(stage); !os.IsNotExist(err) {
		t.Fatalf("the stage is still there: %v", err)
	}
	if b, err := os.ReadFile(filepath.Join(r.store("fork1", bundle), "home", "kept.txt")); err != nil || string(b) != "data" {
		t.Fatalf("the store beside the stage: %q %v", b, err)
	}
	if n, err := r.data.DropStages(t.Context()); err != nil || n != 0 {
		t.Fatalf("a second sweep: %d %v", n, err)
	}
}

// lateCtx ends after its first n reads of Err: a hold that runs out while the copy walks the home.
type lateCtx struct {
	context.Context
	n atomic.Int32
}

func (c *lateCtx) Err() error {
	if c.n.Add(-1) < 0 {
		return context.DeadlineExceeded
	}
	return nil
}

// A copy the hold's end cuts short answers timeout (its Next says what to do), not internal.
func TestALiveCloneCutShortIsATimeout(t *testing.T) {
	r := newRig(t)
	live := t.TempDir()
	for i := range 20 {
		r.write(filepath.Join(live, "Documents", "f"+strconv.Itoa(i)), "x")
	}
	ctx := &lateCtx{Context: t.Context()}
	ctx.n.Store(4)
	_, err := r.data.CloneLive(ctx, &ports.LiveClone{Home: live, From: "parent", Into: ports.StoreRef{Key: "fork3", Bundle: bundle}})
	if savedKind(t, err).Kind != "timeout" {
		t.Fatalf("a clone cut short: %v", err)
	}
	if _, err := os.Lstat(filepath.Join(r.store("fork3", bundle), "home")); !os.IsNotExist(err) {
		t.Fatalf("a torn clone left a home: %v", err)
	}
}
