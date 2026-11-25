package hostfacts

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/domain/model"
)

func hit(name string) string { return "frostline-limit-hit name=" + name + " proc=App n=1\n" }

func put(t *testing.T, path, body string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

type runTree struct{ state, run, app, frames string }

func newRunTree(t *testing.T) runTree {
	t.Helper()
	s := t.TempDir()
	return runTree{state: s, run: filepath.Join(s, "runs", "r1"), app: filepath.Join(s, "launch", "r", "a1"),
		frames: filepath.Join(s, "launch", "p", "frames")}
}

func (r runTree) read(t *testing.T, c *LimitCache) RunLimitsResult {
	t.Helper()
	res, err := Host{State: r.state}.RunLimits(t.Context(), r.run, model.NewGuestPath(r.app), model.NewGuestPath(r.frames), c)
	if err != nil {
		t.Fatal(err)
	}
	return res
}

func names(res RunLimitsResult) map[string]int {
	out := map[string]int{}
	for i := range res.Rows {
		out[res.Rows[i].Name]++
	}
	return out
}

func lowered(edit func(*limitBounds)) *LimitCache {
	c := NewLimitCache()
	edit(&c.bounds)
	return c
}

// With a cache each call reads only what was written since the last one: bytes already read are not read again.
func TestRunLimitsReadOnlyNewBytesWithACache(t *testing.T) {
	r := newRunTree(t)
	log := filepath.Join(r.app, "stderr.log")
	put(t, log, hit("live-scenes"))
	c := NewLimitCache()
	if n := names(r.read(t, c)); n["live-scenes"] != 1 {
		t.Fatalf("%v", n)
	}
	// the same bytes rewritten in place (same inode, same size): a cached reader does not read them again
	f, err := os.OpenFile(log, os.O_WRONLY, 0) //nolint:gosec // the test's own fixture
	if err != nil {
		t.Fatal(err)
	}
	if _, err := f.WriteAt([]byte(hit("scene-layers")[:len(hit("live-scenes"))]), 0); err != nil {
		t.Fatal(err)
	}
	if _, err := f.WriteAt([]byte(hit("workloop-table")), int64(len(hit("live-scenes")))); err != nil {
		t.Fatal(err)
	}
	_ = f.Close()
	n := names(r.read(t, c))
	if n["live-scenes"] != 1 || n["workloop-table"] != 1 || n["scene-layers"] != 0 {
		t.Fatalf("cached read: %v", n)
	}
	if n := names(r.read(t, nil)); n["live-scenes"] != 0 {
		t.Fatalf("uncached read: %v", n)
	}
	// a cut log is read again from its start; a dropped run starts over
	put(t, log, hit("metal-drawable-pool"))
	if n := names(r.read(t, c)); n["metal-drawable-pool"] != 1 || n["live-scenes"] != 0 {
		t.Fatalf("after a cut: %v", n)
	}
	// the line blanked in place: the cache still holds its row (an ended run's answer stays) until the run is evicted
	blank(t, log, len(hit("metal-drawable-pool")))
	if n := names(r.read(t, c)); n["metal-drawable-pool"] != 1 {
		t.Fatalf("before eviction: %v", n)
	}
	c.bounds.cacheRuns = 1
	other := newRunTree(t)
	other.read(t, c)
	if n := names(r.read(t, c)); len(n) != 0 {
		t.Fatalf("after eviction: %v", n)
	}
}

// The cache's bytes are bounded across runs: the least recently read go first, never the run being read.
func TestLimitCacheEvictsByBytes(t *testing.T) {
	c := lowered(func(b *limitBounds) { b.cacheBytes = 1 })
	runs := make([]runTree, 0, 3)
	for range 3 {
		r := newRunTree(t)
		put(t, filepath.Join(r.run, "run-sh.log"), hit("live-scenes"))
		if n := names(r.read(t, c)); n["live-scenes"] != 1 {
			t.Fatalf("%v", n)
		}
		runs = append(runs, r)
	}
	if _, ok := c.runs[runs[2].run]; len(c.runs) != 1 || !ok {
		t.Fatalf("kept %v", c.order)
	}
	// a run that grows in place pushes the older ones out after its read, not only when a new run comes
	c = lowered(func(b *limitBounds) { b.cacheBytes = 2000 })
	old, grow := newRunTree(t), newRunTree(t)
	put(t, filepath.Join(old.run, "run-sh.log"), hit("live-scenes"))
	old.read(t, c)
	put(t, filepath.Join(grow.run, "run-sh.log"), "")
	grow.read(t, c)
	if len(c.runs) != 2 {
		t.Fatalf("small: %v", c.order)
	}
	put(t, filepath.Join(grow.run, "run-sh.log"), strings.Repeat(hit("scene-layers"), 20))
	grow.read(t, c)
	if _, ok := c.runs[old.run]; ok || len(c.runs) != 1 {
		t.Fatalf("grown: %v", c.order)
	}
}

// A call waits for another call on the same run only until its own deadline.
func TestRunLimitsWaitsForTheRunOnlyToItsDeadline(t *testing.T) {
	r := newRunTree(t)
	c := NewLimitCache()
	rc := c.run(r.run)
	rc.lock <- struct{}{}
	defer func() { <-rc.lock }()
	ctx, cancel := context.WithTimeout(t.Context(), 50*time.Millisecond)
	defer cancel()
	t0 := time.Now()
	if _, err := (Host{State: r.state}).RunLimits(ctx, r.run, model.NewGuestPath(r.app), model.NewGuestPath(r.frames), c); err == nil || time.Since(t0) > 5*time.Second {
		t.Fatalf("%v after %v", err, time.Since(t0))
	}
}

func blank(t *testing.T, path string, n int) {
	t.Helper()
	f, err := os.OpenFile(path, os.O_WRONLY, 0) //nolint:gosec // the test's own fixture
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	if _, err := f.WriteAt([]byte(strings.Repeat(" ", n-1)+"\n"), 0); err != nil {
		t.Fatal(err)
	}
}

// One call reads at most limitCallBytes of new log; the read says it is partial and the next calls go on to the end.
func TestRunLimitsBudgetGoesOnNextCall(t *testing.T) {
	r := newRunTree(t)
	put(t, filepath.Join(r.run, "run-sh.log"), hit("live-scenes")+strings.Repeat("x\n", 2000)+hit("scene-layers"))
	c := lowered(func(b *limitBounds) { b.callBytes = 1024 })
	first := r.read(t, c)
	if !first.Partial || names(first)["live-scenes"] != 1 || names(first)["scene-layers"] != 0 {
		t.Fatalf("first: %v %v", first.Partial, names(first))
	}
	var last RunLimitsResult
	for range 8 {
		if last = r.read(t, c); !last.Partial {
			break
		}
	}
	if last.Partial || names(last)["scene-layers"] != 1 || names(last)["live-scenes"] != 1 {
		t.Fatalf("last: %v %v", last.Partial, names(last))
	}
}

// A cancelled call reads nothing new and says so.
func TestRunLimitsCancelledIsPartial(t *testing.T) {
	r := newRunTree(t)
	put(t, filepath.Join(r.run, "run-sh.log"), hit("live-scenes"))
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	res, err := Host{State: r.state}.RunLimits(ctx, r.run, model.NewGuestPath(r.app), model.NewGuestPath(r.frames), NewLimitCache())
	if err == nil && !res.Partial {
		t.Fatalf("%v %v", res, err)
	}
}

// One call lists at most callEntries folder entries across every folder, the run folder first, and visits at most
// subdirs subfolders; the read says it is partial when either binds.
func TestRunLimitsBoundFolderListing(t *testing.T) {
	r := newRunTree(t)
	for i := range 80 {
		put(t, filepath.Join(r.frames, fmt.Sprintf("svc%03d.stderr", i)), "")
	}
	put(t, filepath.Join(r.run, "run-sh.log"), hit("live-scenes"))
	res := r.read(t, lowered(func(b *limitBounds) { b.callEntries = 50 }))
	if !res.Partial || names(res)["live-scenes"] != 1 {
		t.Fatalf("one folder: %v %v", res.Partial, names(res))
	}
	// nested generations: the budget is the call's, not each folder's, and the run's own folder is listed before it
	// runs out
	r2 := newRunTree(t)
	for g := range 10 {
		for i := range 5 {
			put(t, filepath.Join(r2.app, fmt.Sprintf("gen-%03d", g), fmt.Sprintf("x%02d.log", i)), "")
		}
	}
	put(t, filepath.Join(r2.run, "supervisor.log"), hit("live-scenes"))
	res = r2.read(t, lowered(func(b *limitBounds) { b.callEntries = 50 }))
	if !res.Partial || names(res)["live-scenes"] != 1 {
		t.Fatalf("nested: %v %v", res.Partial, names(res))
	}
	if res = r2.read(t, nil); res.Partial {
		t.Fatalf("nested, whole budget: partial")
	}
	// the subfolder count
	r3 := newRunTree(t)
	for g := range 10 {
		put(t, filepath.Join(r3.app, fmt.Sprintf("gen-%03d", g), "a.log"), hit("scene-layers"))
	}
	res = r3.read(t, lowered(func(b *limitBounds) { b.subdirs = 3 }))
	if !res.Partial || names(res)["scene-layers"] != 3 {
		t.Fatalf("subfolders: %v %v", res.Partial, names(res))
	}
}

// Every mark line parsed counts toward its side's tries, valid or not: a guest's invalid lines stop its own parsing,
// never the run's.
func TestRunLimitsBoundParseTries(t *testing.T) {
	r := newRunTree(t)
	put(t, filepath.Join(r.app, "stderr.log"), strings.Repeat("frostline-limit-hit name=BAD_NAME a=b\n", 50)+hit("scene-layers"))
	put(t, filepath.Join(r.run, "run-sh.log"), strings.Repeat("frostline-limit-hit name=BAD_NAME a=b\n", 5)+hit("live-scenes"))
	n := names(r.read(t, lowered(func(b *limitBounds) { b.triesMax = 10 })))
	if n["scene-layers"] != 0 || n["live-scenes"] != 1 {
		t.Fatalf("lowered: %v", n)
	}
	if n := names(r.read(t, nil)); n["scene-layers"] != 1 || n["live-scenes"] != 1 {
		t.Fatalf("default: %v", n)
	}
}

// The run folder's subfolders hold copies of the guest's logs (frames-logs): their rows are the guest's, so they cannot
// fill the run's own row cap (REVIEW-1595 S1).
func TestRunLimitsFrameLogsCopyIsTheGuests(t *testing.T) {
	r := newRunTree(t)
	c := lowered(func(b *limitBounds) { b.rowsMax = 10 })
	put(t, filepath.Join(r.run, "frames-logs", "svc.stderr"), strings.Repeat(hit("scene-layers"), 10))
	put(t, filepath.Join(r.run, "run-sh.log"), "")
	if n := names(r.read(t, c)); n["scene-layers"] != 10 {
		t.Fatalf("first: %v", n)
	}
	put(t, filepath.Join(r.run, "run-sh.log"), hit("unit-pids"))
	if n := names(r.read(t, c)); n["unit-pids"] != 1 || n["scene-layers"] != 9 {
		t.Fatalf("later: %v", n)
	}
}

// A full run of the widest rows holds little: each row keeps its cut text only, and the cache counts it (REVIEW-1595 B5).
func TestRunLimitsRetainedBytesOfAFullRun(t *testing.T) {
	r := newRunTree(t)
	wide := "frostline-limit-hit name=a lane=" + strings.Repeat("\xff", 280) + " proc=" + strings.Repeat("\xff", 280) + "\n"
	put(t, filepath.Join(r.app, "stderr.log"), strings.Repeat(wide, 4000))
	put(t, filepath.Join(r.run, "run-sh.log"), strings.Repeat(wide, 4000))
	var m0, m1 runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&m0)
	c := NewLimitCache()
	if res := r.read(t, c); len(res.Rows) != 4000 {
		t.Fatalf("%d rows", len(res.Rows))
	}
	runtime.GC()
	runtime.ReadMemStats(&m1)
	held := int64(m1.HeapAlloc) - int64(m0.HeapAlloc) //nolint:gosec // heap sizes
	rc, ok := c.runs[r.run]
	if !ok || rc == nil {
		t.Fatal("the run left the cache")
	}
	cost := rc.bytes.Load()
	runtime.KeepAlive(c)
	if held > 8<<20 || cost < held/2 || cost > 8<<20 {
		t.Fatalf("held %d bytes, counted %d", held, cost)
	}
}

// A rewritten record is read again; one past its bound is not read.
func TestRunLimitsRecordsFollowTheirFile(t *testing.T) {
	r := newRunTree(t)
	rec := func(oom int) string {
		return fmt.Sprintf(`{"cgroup":{"files":{"memory.events":"oom_kill %d\n","memory.peak":"10","memory.max":"100"}}}`, oom)
	}
	result := filepath.Join(r.app, "result.json")
	put(t, result, rec(0))
	c := NewLimitCache()
	if n := names(r.read(t, c)); len(n) != 0 {
		t.Fatalf("no kill: %v", n)
	}
	put(t, result, rec(2))
	if n := names(r.read(t, c)); n["unit-memory"] != 1 {
		t.Fatalf("killed: %v", n)
	}
	put(t, result, rec(2)+strings.Repeat(" ", guestRecordLimit))
	if n := names(r.read(t, c)); len(n) != 0 {
		t.Fatalf("past the bound: %v", n)
	}
}

// The run's own logs keep their file slots and their rows however many logs and lines a guest writes.
func TestRunLimitsHostLogsComeFirst(t *testing.T) {
	r := newRunTree(t)
	for i := range limitScanFiles + 10 {
		put(t, filepath.Join(r.app, fmt.Sprintf("a%03d.log", i)), hit("scene-layers"))
	}
	put(t, filepath.Join(r.run, "run-sh.log"), hit("live-scenes"))
	if res := r.read(t, nil); names(res)["live-scenes"] != 1 || !res.Partial {
		t.Fatalf("slots: %v %v", names(res), res.Partial)
	}
	// the budget: a guest's long log, listed first, does not hold the run's own line back to a later call
	rb := newRunTree(t)
	put(t, filepath.Join(rb.app, "stderr.log"), strings.Repeat("x\n", 2000))
	put(t, filepath.Join(rb.run, "run-sh.log"), hit("live-scenes"))
	if n := names(rb.read(t, lowered(func(b *limitBounds) { b.callBytes = 1024 }))); n["live-scenes"] != 1 {
		t.Fatalf("budget: %v", n)
	}
	r2 := newRunTree(t)
	put(t, filepath.Join(r2.app, "stderr.log"), strings.Repeat(hit("scene-layers"), 50))
	put(t, filepath.Join(r2.run, "run-sh.log"), hit("live-scenes"))
	n := names(r2.read(t, lowered(func(b *limitBounds) { b.rowsMax = 10 })))
	if n["live-scenes"] != 1 || n["scene-layers"] != 9 {
		t.Fatalf("rows: %v", n)
	}
	// a cached reader: the guest filled the cap on an earlier call, and the run's line written after still counts
	r3 := newRunTree(t)
	c := lowered(func(b *limitBounds) { b.rowsMax = 10 })
	put(t, filepath.Join(r3.app, "stderr.log"), strings.Repeat(hit("scene-layers"), 50))
	put(t, filepath.Join(r3.run, "run-sh.log"), "")
	if n := names(r3.read(t, c)); n["scene-layers"] != 10 {
		t.Fatalf("first call: %v", n)
	}
	put(t, filepath.Join(r3.run, "run-sh.log"), hit("live-scenes"))
	if n := names(r3.read(t, c)); n["live-scenes"] != 1 || n["scene-layers"] != 9 {
		t.Fatalf("later call: %v", n)
	}
}

// The run's own logs are read whatever links they have: only the host can name a file in the run folder.
func TestRunLimitsReadTheRunsLinkedLog(t *testing.T) {
	r := newRunTree(t)
	log := filepath.Join(r.run, "run-sh.log")
	put(t, log, hit("live-scenes"))
	if err := os.Link(log, filepath.Join(r.state, "kept.log")); err != nil {
		t.Fatal(err)
	}
	if n := names(r.read(t, nil)); n["live-scenes"] != 1 {
		t.Fatalf("%v", n)
	}
}

// A FIFO and a guest's hard-linked file are never read.
func TestRunLimitsReadOnlyPlainSingleLinkFiles(t *testing.T) {
	r := newRunTree(t)
	if err := os.MkdirAll(r.frames, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(r.frames, "pipe.stderr"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(r.app, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(r.app, "pipe.log"), 0o600); err != nil {
		t.Fatal(err)
	}
	other := filepath.Join(r.state, "elsewhere", "secret.log")
	put(t, other, hit("app-descriptors"))
	if err := os.Link(other, filepath.Join(r.app, "linked.log")); err != nil {
		t.Fatal(err)
	}
	if n := names(r.read(t, nil)); len(n) != 0 {
		t.Fatalf("read %v", n)
	}
}
