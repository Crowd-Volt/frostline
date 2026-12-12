package hostfacts

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"syscall"
	"testing"

	"golang.org/x/sys/unix"
	"time"

	"frostline/adapters/guest"
	"frostline/adapters/guest/guesttest"
	"frostline/domain/limits"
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
	res, err := Host{State: r.state}.RunLimits(t.Context(), r.run, "", model.NewGuestPath(r.app), model.NewGuestPath(r.frames), ownUID(), c)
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
	const filler = "an ordinary line after the hit, longer than a kept mark start and the tail before it\n" // the bytes before the mark
	put(t, log, hit("live-scenes")+filler)
	c := NewLimitCache()
	if n := names(r.read(t, c)); n["live-scenes"] != 1 {
		t.Fatalf("%v", n)
	}
	// the first line rewritten in place (same inode; the bytes before the mark unchanged): a cached reader does not read
	// it again
	f, err := os.OpenFile(log, os.O_WRONLY, 0) //nolint:gosec // the test's own fixture
	if err != nil {
		t.Fatal(err)
	}
	if _, err := f.WriteAt([]byte(hit("scene-layers")[:len(hit("live-scenes"))]), 0); err != nil {
		t.Fatal(err)
	}
	if _, err := f.WriteAt([]byte(hit("workloop-table")), int64(len(hit("live-scenes")+filler))); err != nil {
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
	put(t, log, hit("metal-drawable-pool")+filler)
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
	if _, err := (Host{State: r.state}).RunLimits(ctx, r.run, "", model.NewGuestPath(r.app), model.NewGuestPath(r.frames), ownUID(), c); err == nil || time.Since(t0) > 5*time.Second {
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
	put(t, filepath.Join(r.run, "run-sh.log"), hit("live-scenes")+strings.Repeat("x\n", 40000)+hit("scene-layers"))
	c := lowered(func(b *limitBounds) { b.callBytes = guest.MaxKeep + 1024 }) // the least a call moves a long log on with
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
	res, err := Host{State: r.state}.RunLimits(ctx, r.run, "", model.NewGuestPath(r.app), model.NewGuestPath(r.frames), ownUID(), NewLimitCache())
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
	if res.Partial || !res.GuestPartial || names(res)["live-scenes"] != 1 {
		t.Fatalf("one folder: %v %v %v", res.Partial, res.GuestPartial, names(res))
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
	if res.Partial || !res.GuestPartial || names(res)["live-scenes"] != 1 {
		t.Fatalf("nested: %v %v %v", res.Partial, res.GuestPartial, names(res))
	}
	if res = r2.read(t, nil); res.Partial || res.GuestPartial {
		t.Fatalf("nested, whole budget: partial")
	}
	// the subfolder count
	r3 := newRunTree(t)
	for g := range 10 {
		put(t, filepath.Join(r3.app, fmt.Sprintf("gen-%03d", g), "a.log"), hit("scene-layers"))
	}
	res = r3.read(t, lowered(func(b *limitBounds) { b.subdirs = 3 }))
	if !res.GuestPartial || names(res)["scene-layers"] != 3 {
		t.Fatalf("subfolders: %v %v", res.Partial, names(res))
	}
}

// Every mark line parsed counts toward its side's tries, valid or not: a guest's invalid lines stop its own parsing,
// never the run's. A line with no plausible name is not even parsed (r3 S2); one that only looks valid is a try.
func TestRunLimitsBoundParseTries(t *testing.T) {
	r := newRunTree(t)
	looksValid := "frostline-limit-hit name=ok name=BAD_NAME a=b\n" // the last name wins, and it is not valid
	put(t, filepath.Join(r.app, "stderr.log"), strings.Repeat(looksValid, 50)+hit("scene-layers"))
	put(t, filepath.Join(r.run, "run-sh.log"), strings.Repeat(looksValid, 5)+hit("live-scenes"))
	n := names(r.read(t, lowered(func(b *limitBounds) { b.triesMax = 10 })))
	if n["scene-layers"] != 0 || n["live-scenes"] != 1 {
		t.Fatalf("lowered: %v", n)
	}
	if n := names(r.read(t, nil)); n["scene-layers"] != 1 || n["live-scenes"] != 1 {
		t.Fatalf("default: %v", n)
	}
	// no plausible name: never a try, however many
	r2 := newRunTree(t)
	put(t, filepath.Join(r2.app, "stderr.log"), strings.Repeat("frostline-limit-hit name=BAD_NAME a=b\n", 50)+hit("scene-layers"))
	if n := names(r2.read(t, lowered(func(b *limitBounds) { b.triesMax = 10 }))); n["scene-layers"] != 1 {
		t.Fatalf("implausible: %v", n)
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
	// the count's floor, independent of how the heap is measured: a Row, a quarter more for append's growth, and its
	// four numbers boxed
	if floor := int(reflect.TypeFor[limits.Row]().Size())*5/4 + 4*8; rowCost < floor {
		t.Fatalf("rowCost %d is under a row's own size %d", rowCost, floor)
	}
	for shape, line := range map[string]string{
		"wide":      "frostline-limit-hit name=a lane=" + strings.Repeat("\xff", 280) + " proc=" + strings.Repeat("\xff", 280) + "\n",
		"four-nums": "frostline-limit-hit name=a value=1 limit=2 pid=3 t_us=4 n=5\n",
	} {
		r := newRunTree(t)
		put(t, filepath.Join(r.app, "stderr.log"), strings.Repeat(line, 4000))
		put(t, filepath.Join(r.run, "run-sh.log"), strings.Repeat(line, 4000))
		var m0, m1 runtime.MemStats
		runtime.GC()
		runtime.ReadMemStats(&m0)
		c := NewLimitCache()
		if res := r.read(t, c); len(res.Rows) != 4000 {
			t.Fatalf("%s: %d rows", shape, len(res.Rows))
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
		// the count covers the heap it holds (r3 N13; 5% for the measurement's own noise, -race included), and is not
		// far above it
		if held > 8<<20 || cost < held*19/20 || cost > held*3/2 {
			t.Fatalf("%s: held %d bytes, counted %d", shape, held, cost)
		}
	}
}

// Both sides read within one byte budget: the guest gets what the run's own logs left.
func TestRunLimitsOneBudgetForBothSides(t *testing.T) {
	r := newRunTree(t)
	put(t, filepath.Join(r.run, "run-sh.log"), strings.Repeat("h\n", 300)+hit("live-scenes")) // 600 B, then the hit
	put(t, filepath.Join(r.app, "stderr.log"), strings.Repeat("g\n", 300)+hit("scene-layers"))
	res := r.read(t, lowered(func(b *limitBounds) { b.callBytes = 1000 }))
	if n := names(res); n["live-scenes"] != 1 || n["scene-layers"] != 0 || !res.GuestPartial {
		t.Fatalf("%v %v", n, res.GuestPartial)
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
	slots := NewLimitCache()
	if res := r.read(t, slots); names(res)["live-scenes"] != 1 || res.Partial || !res.GuestPartial {
		t.Fatalf("slots: %v %v %v", names(res), res.Partial, res.GuestPartial)
	}
	if rc := slots.runs[r.run]; rc == nil {
		t.Fatal("no run cache")
	} else if len(rc.files) > limitScanFiles { // both sides share the run's slots
		t.Fatalf("slots held: %d", len(rc.files))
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
	c2 := lowered(func(b *limitBounds) { b.rowsMax = 10 })
	n := names(r2.read(t, c2))
	if n["live-scenes"] != 1 || n["scene-layers"] != 9 {
		t.Fatalf("rows: %v", n)
	}
	rc2, ok := c2.runs[r2.run]
	if !ok || rc2 == nil {
		t.Fatal("the run left the cache")
	}
	kept := 0
	for _, fc := range rc2.files {
		kept += len(fc.rows)
	}
	if kept != 11 { // each side keeps at most the cap: the guest's 10, the run's 1
		t.Fatalf("cached rows: %d", kept)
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

// Every log, the run's own included, is read through the door: a file with a second link is not read (only the host can
// name a file in the run folder, so this hides nothing a guest could reach; the door has one rule for every side).
func TestRunLimitsReadNoLinkedLog(t *testing.T) {
	r := newRunTree(t)
	log := filepath.Join(r.run, "run-sh.log")
	put(t, log, hit("live-scenes"))
	if err := os.Link(log, filepath.Join(r.state, "kept.log")); err != nil {
		t.Fatal(err)
	}
	if n := names(r.read(t, nil)); len(n) != 0 {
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

func ownUID() uint32 { return uint32(os.Getuid()) } //nolint:gosec // the test's own uid

// A log cut since the last call gives back its rows and tries before the call parses: the rows written after the cut
// count, even when the old ones had filled the cap (r3 N14).
func TestRunLimitsCutLogGivesBackItsRows(t *testing.T) {
	r := newRunTree(t)
	c := lowered(func(b *limitBounds) { b.rowsMax = 10 })
	log := filepath.Join(r.app, "stderr.log")
	put(t, log, strings.Repeat(hit("scene-layers"), 10))
	if n := names(r.read(t, c)); n["scene-layers"] != 10 {
		t.Fatalf("first: %v", n)
	}
	put(t, log, hit("unit-pids")) // the same file, cut and written again
	if n := names(r.read(t, c)); n["unit-pids"] != 1 || n["scene-layers"] != 0 {
		t.Fatalf("after the cut: %v", n)
	}
}

// Entries that fail to open spend the guest's file budget, so a folder full of them costs a bounded number of opens and
// makes only the guest's answer partial (r3 S3).
func TestRunLimitsFailedOpensAreBounded(t *testing.T) {
	r := newRunTree(t)
	target := filepath.Join(r.state, "elsewhere.log")
	put(t, target, "")
	if err := os.MkdirAll(r.app, 0o700); err != nil {
		t.Fatal(err)
	}
	for i := range openTries*limitScanFiles + 50 {
		if err := os.Link(target, filepath.Join(r.app, fmt.Sprintf("h%04d.log", i))); err != nil {
			t.Fatal(err)
		}
	}
	put(t, filepath.Join(r.run, "run-sh.log"), hit("live-scenes"))
	put(t, filepath.Join(r.app, "result.json"), `{"cgroup":{"files":{"memory.events":"oom_kill 1\n","memory.peak":"1","memory.max":"9"}}}`)
	res := r.read(t, nil)
	if n := names(res); n["live-scenes"] != 1 || n["unit-memory"] != 1 || res.Partial || !res.GuestPartial {
		t.Fatalf("%v %v %v", n, res.Partial, res.GuestPartial)
	}
	// the record is read before the logs spend the file budget; entries the folder says are not files cost no open
	r2 := newRunTree(t)
	if err := os.MkdirAll(r2.app, 0o700); err != nil {
		t.Fatal(err)
	}
	for i := range openTries*limitScanFiles + 50 {
		if err := syscall.Mkfifo(filepath.Join(r2.app, fmt.Sprintf("f%04d.log", i)), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	put(t, filepath.Join(r2.app, "zzz.log"), hit("scene-layers"))
	put(t, filepath.Join(r2.app, "result.json"), `{"cgroup":{"files":{"memory.events":"oom_kill 1\n","memory.peak":"1","memory.max":"9"}}}`)
	res = r2.read(t, nil)
	if n := names(res); n["scene-layers"] != 1 || n["unit-memory"] != 1 || res.GuestPartial {
		t.Fatalf("fifos: %v %v", n, res.GuestPartial)
	}
}

// One call parses at most callLines mark lines a side; the next call goes on.
func TestRunLimitsCallLines(t *testing.T) {
	r := newRunTree(t)
	looksValid := "frostline-limit-hit name=ok name=BAD_NAME a=b\n"
	put(t, filepath.Join(r.app, "stderr.log"), strings.Repeat(looksValid, 10)+hit("scene-layers"))
	c := lowered(func(b *limitBounds) { b.callLines = 6 })
	first := r.read(t, c)
	if names(first)["scene-layers"] != 0 || !first.GuestPartial {
		t.Fatalf("first: %v %v", names(first), first.GuestPartial)
	}
	if n := names(r.read(t, c)); n["scene-layers"] != 1 {
		t.Fatalf("second: %v", n)
	}
}

// A log replaced under another inode leaves no entry of the old one behind.
func TestRunLimitsForgetsAReplacedLog(t *testing.T) {
	r := newRunTree(t)
	c := NewLimitCache()
	log := filepath.Join(r.app, "stderr.log")
	put(t, log, hit("scene-layers"))
	r.read(t, c)
	put(t, log+".new", hit("unit-pids"))
	if err := os.Rename(log+".new", log); err != nil {
		t.Fatal(err)
	}
	if n := names(r.read(t, c)); n["unit-pids"] != 1 || n["scene-layers"] != 0 {
		t.Fatalf("%v", n)
	}
	if rc, ok := c.runs[r.run]; !ok || rc == nil || len(rc.files) != 1 {
		t.Fatalf("cached logs: %v", c.runs)
	}
}

// The reader under ruling 36's hostile kit: bounded time and memory, and no row from a file outside the guest folder
// (the bait beside the canary is a limit line).
func TestRunLimitsUnderTheHostileKit(t *testing.T) {
	scale := guesttest.FromEnv()
	scale.Bait = "frostline-limit-hit name=live-scenes proc=" + guesttest.Canary + "\n"
	guesttest.Check(t, scale, guesttest.Bounds{Wall: 5 * time.Second, Alloc: 48 << 20},
		func(ctx context.Context, app string) (string, error) {
			state := filepath.Dir(app)
			run := filepath.Join(state, "runs", "r1")
			if err := os.MkdirAll(run, 0o700); err != nil {
				return "", fmt.Errorf("make run: %w", err)
			}
			res, err := Host{State: state}.RunLimits(ctx, run, "", model.NewGuestPath(app), model.GuestPath{}, ownUID(), nil)
			var out strings.Builder
			for i := range res.Rows {
				out.WriteString(res.Rows[i].Name + " " + res.Rows[i].Proc + " " + res.Rows[i].File + "\n")
			}
			return out.String(), err
		})
}

// The host-record reader opens the session's own controller's unit-cgroup.json and nothing else: not a path into the run's
// subfolders, where copies of guest logs live (REVIEW-1607), not run/launch.stdout or a controller it names, not a record in
// the run folder: the device can write those.
func TestLimitRecordsReadOnlyTheirOwnNames(t *testing.T) {
	r := newRunTree(t)
	const unit = "ios-linux-app-h85-I-20261211T120000Z-0a0a0a"
	own := filepath.Join(r.state, "controller-runs", "app-h85-I-20261211T120000Z-0a0a0a")
	decoy := filepath.Join(r.state, "controller-runs", "app-h85-I-20261211T120000Z-0d0d0d")
	oom := func(n int) string { return fmt.Sprintf(`{"cgroup":{"files":{"memory.events":"oom_kill %d\n"}}}`, n) }
	put(t, filepath.Join(r.run, "frames-logs", "x.stderr"), oom(1))
	put(t, filepath.Join(r.run, "run", "launch.stdout"), `{"controller": "`+decoy+`", "unit": "ios-linux-app-h85-I-20261211T120000Z-0d0d0d"}`+"\n")
	put(t, filepath.Join(r.run, "unit-cgroup.json"), oom(2))
	put(t, filepath.Join(decoy, "unit-cgroup.json"), oom(3))
	if err := os.MkdirAll(own, 0o700); err != nil {
		t.Fatal(err)
	}
	root, err := openControlDirectory(t.Context(), model.NewHostPath(r.state))
	if err != nil {
		t.Fatal(err)
	}
	defer unix.Close(root) //nolint:errcheck // release
	l := logList{root: root, state: r.state, run: r.run, uid: ownUID()}
	rc := NewLimitCache().run(r.run)
	for _, p := range []string{filepath.Join(r.run, "frames-logs", "x.stderr"), filepath.Join(r.run, "unit-cgroup.json"), filepath.Join(decoy, "unit-cgroup.json")} {
		if rows := l.cgroupRows(t.Context(), rc, p, recordLimit); len(rows) != 0 {
			t.Fatalf("read %s: %+v", p, rows)
		}
	}
	if l.isFile(filepath.Join(r.run, "frames-logs"), "x.stderr") {
		t.Fatal("looked at a guest log copy")
	}
	if got := l.controllerCgroup(unit); got != "" {
		t.Fatalf("no stop record of its own yet, read %q", got)
	}
	put(t, filepath.Join(own, "unit-cgroup.json"), oom(4))
	got := l.controllerCgroup(unit)
	if got != filepath.Join(own, "unit-cgroup.json") || len(l.cgroupRows(t.Context(), rc, got, recordLimit)) == 0 {
		t.Fatalf("the session's own stop record: %q", got)
	}
	if res := r.read(t, nil); len(res.Rows) != 0 {
		t.Fatalf("a run with no unit named took a stop record: %+v", res.Rows)
	}
}

// A guest log replaced between being picked and being read keeps the rows read from it, under the file it now is.
func TestRunLimitsKeepRowsOfALogReplacedWhileRead(t *testing.T) {
	r := newRunTree(t)
	log := filepath.Join(r.app, "stderr.log")
	put(t, log, hit("scene-layers"))
	c := NewLimitCache()
	var oldIno, newIno uint64
	inode := func(path string) uint64 {
		var st unix.Stat_t
		if err := unix.Stat(path, &st); err != nil {
			t.Fatal(err)
		}
		return st.Ino
	}
	c.afterPick = func() {
		oldIno = inode(log)
		put(t, log+".new", hit("unit-pids"))
		newIno = inode(log + ".new")
		if err := os.Rename(log+".new", log); err != nil {
			t.Fatal(err)
		}
	}
	res := r.read(t, c)
	if n := names(res); n["unit-pids"] != 1 || res.GuestPartial {
		t.Fatalf("%v %v", n, res.GuestPartial)
	}
	// The cached rows are filed under the file now there and not under the one picked, so the next call finds them.
	held := func() []uint64 {
		var inodes []uint64
		for k := range c.runs[r.run].files {
			inodes = append(inodes, k[1])
		}
		return inodes
	}
	if got := held(); len(got) != 1 || got[0] != newIno || got[0] == oldIno {
		t.Fatalf("cached under inodes %v, want only the new %d (old %d)", got, newIno, oldIno)
	}
	c.afterPick = nil
	if n := names(r.read(t, c)); n["unit-pids"] != 1 {
		t.Fatalf("second call %v", n)
	}
	if got := held(); len(got) != 1 || got[0] != newIno {
		t.Fatalf("after the second call cached under inodes %v, want only %d", got, newIno)
	}
}

// Lines the row or try caps leave unread make the answer partial, not silently short (REVIEW-1607).
func TestRunLimitsCappedLinesArePartial(t *testing.T) {
	r := newRunTree(t)
	put(t, filepath.Join(r.app, "stderr.log"), strings.Repeat(hit("scene-layers"), 20))
	res := r.read(t, lowered(func(b *limitBounds) { b.rowsMax = 10 }))
	if names(res)["scene-layers"] != 10 || !res.GuestPartial {
		t.Fatalf("%v %v", names(res), res.GuestPartial)
	}
}

// Following a log has its own allowance: entries that fail to open spend the file budget, never the logs' (REVIEW-1607).
func TestRunLimitsFailedOpensLeaveLogsTheirAllowance(t *testing.T) {
	r := newRunTree(t)
	target := filepath.Join(r.state, "elsewhere.log")
	put(t, target, "")
	if err := os.MkdirAll(r.app, 0o700); err != nil {
		t.Fatal(err)
	}
	for i := range openTries*limitScanFiles - len(namedLogs) - 2 { // result.json and the named logs are tried first
		if err := os.Link(target, filepath.Join(r.app, fmt.Sprintf("a%04d.log", i))); err != nil {
			t.Fatal(err)
		}
	}
	put(t, filepath.Join(r.app, "z.log"), hit("scene-layers")) // the last file the budget lets it identify
	if n := names(r.read(t, nil)); n["scene-layers"] != 1 {
		t.Fatalf("%v", n)
	}
}
