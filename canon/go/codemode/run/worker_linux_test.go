//go:build linux

package run

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// The launch keeps frostline_run.py's chain: scope limits, a hard CPU rlimit, no_new_privs and SIGKILL on the caller's death,
// an empty environment, then the verified descriptor with the worker's launch limits and its operations.
func TestArgvIsTheContainedChain(t *testing.T) {
	got := strings.Join(argv("frostline-run-r-x"), " ")
	for _, want := range []string{
		"--user --scope --quiet --collect --slice=app.slice --unit frostline-run-r-x",
		"-p MemoryMax=1073741824 -p MemorySwapMax=0 -p TasksMax=64 -p CPUQuota=100% -p OOMPolicy=kill",
		"-p KillSignal=SIGKILL -- /usr/bin/prlimit --cpu=30:30 -- /usr/bin/setpriv --no-new-privs --pdeathsig KILL -- /usr/bin/env -i GOMAXPROCS=2",
		"/proc/self/fd/3 run 1800000 30 20000 device group record tree rows artifacts search uncaught clock each",
	} {
		if !strings.Contains(got, want) {
			t.Errorf("argv lacks %q:\n%s", want, got)
		}
	}
}

func TestScopeIsChecked(t *testing.T) {
	folder := t.TempDir()
	write := func(name, value string) {
		if err := os.WriteFile(filepath.Join(folder, name), []byte(value+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write("memory.max", "1073741824")
	write("memory.swap.max", "0")
	write("pids.max", "64")
	write("cpu.max", "100000 100000")
	write("cgroup.procs", "7\n42")
	if err := checkScope(folder, 42); err != nil {
		t.Fatalf("a scope with the run limits was refused: %v", err)
	}
	if err := checkScope(folder, 43); err == nil {
		t.Fatal("a scope without the worker was taken")
	}
	write("pids.max", "max")
	if err := checkScope(folder, 42); err == nil || !strings.Contains(err.Error(), "pids.max") {
		t.Fatalf("a scope without its task limit was taken: %v", err)
	}
	if got := scopeFolder(1000, "u"); got != "/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/u.scope" {
		t.Fatal(got)
	}
}

func TestVerifiedRefusesAnotherBinary(t *testing.T) {
	dir := t.TempDir()
	goru := filepath.Join(dir, "frostline-goru")
	written := os.WriteFile(goru, []byte("worker"), 0o700) // #nosec G306 -- an executable test file
	if written != nil {
		t.Fatal(written)
	}
	if _, err := verified(goru); err == nil {
		t.Fatal("a worker with no pin was taken")
	}
	if err := os.WriteFile(goru+".sha256", []byte(strings.Repeat("0", 64)+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := verified(goru); err == nil {
		t.Fatal("a worker that differs from its pin was taken")
	}
	// the pin is the SHA-256 of the file's text, worker
	if err := os.WriteFile(goru+".sha256", []byte("87eba76e7f3164534045ba922e7770fb58bbd14ad732bbf5ba6f11cc56989e6e\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	file, err := verified(goru)
	if err != nil {
		t.Fatalf("the pinned worker was refused: %v", err)
	}
	_ = file.Close()
}

// SEC-3192 F8: the worker's file must not change while it is hashed, its status change time included (frostline_run.py
// compared st_ctime_ns too): a rewrite that puts the size and modification time back still moves the ctime.
func TestTheWorkerMustNotChangeWhileItIsHashed(t *testing.T) {
	goru := filepath.Join(t.TempDir(), "frostline-goru")
	if err := os.WriteFile(goru, []byte("worker"), 0o600); err != nil {
		t.Fatal(err)
	}
	before, err := os.Stat(goru)
	if err != nil {
		t.Fatal(err)
	}
	if changed(before, before) {
		t.Fatal("a file reads as changed against itself")
	}
	time.Sleep(20 * time.Millisecond) // past the filesystem's timestamp granularity
	if err = os.Chmod(goru, 0o400); err != nil {
		t.Fatal(err)
	}
	if err = os.Chtimes(goru, before.ModTime(), before.ModTime()); err != nil {
		t.Fatal(err)
	}
	after, err := os.Stat(goru)
	if err != nil {
		t.Fatal(err)
	}
	if after.Size() != before.Size() || !after.ModTime().Equal(before.ModTime()) {
		t.Fatalf("the stand-in rewrite moved the size or mtime: %v %v", after.Size(), after.ModTime())
	}
	if !changed(before, after) {
		t.Fatal("a file whose ctime moved reads as unchanged")
	}
}

func TestCappedKeepsTheHead(t *testing.T) {
	c := &capped{limit: 4}
	if n, _ := c.Write([]byte("abcdef")); n != 6 || string(c.bytes()) != "abcd" || !c.over {
		t.Fatalf("n %d kept %q over %v", n, c.bytes(), c.over)
	}
}

// The pool hands a warm worker to a run and starts the next; with none ready it starts one for the run.
func TestPoolTakesAndRefills(t *testing.T) {
	started := make(chan int, 8)
	n := 0
	pool := &Pool{goru: "g", least: 3, most: 12, start: func(_, prelude string) (*Worker, error) {
		n++
		started <- n
		return &Worker{started: time.Now(), exited: make(chan struct{}), unit: strconv.Itoa(n), prelude: prelude}, nil
	}}
	first, err := pool.Take(context.Background(), "p")
	if err != nil || first.unit == "" {
		t.Fatal(err)
	}
	second, err := pool.Take(context.Background(), "p") // the refill the first take started
	if err != nil || second.unit == first.unit {
		t.Fatalf("got %v %v", second, err)
	}
	var seen []int
	for len(started) > 0 {
		seen = append(seen, <-started)
	}
	if len(seen) < 2 || !slices.IsSorted(seen) {
		t.Fatalf("starts %v", seen)
	}
}

// The pool keeps minWarm workers so a run sent as the last one ended takes a worker that has booted for a run already, and it
// hands out the oldest first.
func TestPoolKeepsWarmDepthAndHandsOutTheOldest(t *testing.T) {
	n := 0
	pool := &Pool{goru: "g", least: 3, most: 12, start: func(_, prelude string) (*Worker, error) {
		n++
		return &Worker{started: time.Now(), exited: make(chan struct{}), unit: strconv.Itoa(n), prelude: prelude}, nil
	}}
	units := func() []string {
		pool.mu.Lock()
		filling := pool.filling
		pool.mu.Unlock()
		if filling != nil {
			<-filling
		}
		pool.mu.Lock()
		defer pool.mu.Unlock()
		var got []string
		for _, w := range pool.ready {
			got = append(got, w.unit)
		}
		return got
	}
	pool.Fill("p")
	if got := units(); !slices.Equal(got, []string{"1", "2", "3"}) {
		t.Fatalf("warm after a fill: %v", got)
	}
	w, err := pool.Take(context.Background(), "p")
	if err != nil || w.unit != "1" {
		t.Fatalf("took %v %v, want the oldest", w, err)
	}
	if got := units(); !slices.Equal(got, []string{"2", "3", "4"}) {
		t.Fatalf("warm after a take: %v", got)
	}
	pool.Close()
	if got := units(); got != nil || n != 4 {
		t.Fatalf("a closed pool kept %v after %d starts", got, n)
	}
}

// A warm worker evaluated the prelude it was started with: a run of another prelude (the kit changed under the session) never
// takes it. It is killed, and the run gets a worker started with its own prelude.
func TestPoolHandsOutOnlyWorkersOfTheRunsPrelude(t *testing.T) {
	var preludes []string
	pool := &Pool{goru: "g", least: 3, most: 12, start: func(_, prelude string) (*Worker, error) {
		preludes = append(preludes, prelude)
		return &Worker{started: time.Now(), exited: make(chan struct{}), unit: strconv.Itoa(len(preludes)), prelude: prelude}, nil
	}}
	pool.Fill("old")
	w, err := pool.Take(context.Background(), "new")
	if err != nil || w.Prelude() != "new" {
		t.Fatalf("took %+v %v, want a worker of the run's prelude", w, err)
	}
	pool.mu.Lock()
	filling := pool.filling
	pool.mu.Unlock()
	if filling != nil {
		<-filling
	}
	pool.mu.Lock()
	defer pool.mu.Unlock()
	for _, ready := range pool.ready {
		if ready.Prelude() != "new" {
			t.Fatalf("the pool keeps a worker of prelude %q after a run of another", ready.Prelude())
		}
	}
}

func TestEndingNamesTheCause(t *testing.T) {
	failed := Outcome{FirstFailed: map[string]any{"error": "not-found", "message": "no such label"}}
	cases := []struct {
		pumped   Pumped
		stdout   string
		kind     string
		outcome  Outcome
		status   int
		timedOut bool
	}{
		{status: 0},
		{status: 0, timedOut: true, kind: "timeout"},
		{status: 124, kind: "timeout"},
		{status: 0, outcome: Outcome{LimitHit: true}, kind: "call-limit"},
		{status: -9, kind: "cpu-limit"},
		{status: -9, outcome: failed, kind: "cpu-limit"},
		{status: 1, outcome: failed, kind: "not-found"},
		{status: 2, kind: "sandbox-unavailable"},
		{status: 0, pumped: Pumped{Protocol: true}, kind: "protocol-error"},
		{status: 0, pumped: Pumped{Bridge: errors.New("broker bridge failed: EOF")}, kind: "bridge-error"},
		{status: 3, kind: "bridge-error"},
		{status: 1, stdout: "TypeError: x is not a function\n    at f (<run>:3:5)\n", kind: "script-error"},
	}
	for _, c := range cases {
		f := &finished{status: c.status, timedOut: c.timedOut, ended: c.pumped, started: time.Now(), req: &Request{Timeout: 300}, maxCalls: MaxCalls}
		kind, message := ending(f, c.outcome, c.stdout)
		if kind != c.kind {
			t.Errorf("status %d: %q (%s), want %q", c.status, kind, message, c.kind)
		}
	}
	if got := ScriptErrorMessage("TypeError: x is not a function\n    at f (<run>:3:5)\n"); got != "TypeError: x is not a function at <run>:3:5" {
		t.Fatal(got)
	}
	f := &finished{timedOut: true, started: time.Now(), req: &Request{Timeout: 2.5}}
	if _, message := ending(f, Outcome{}, ""); !strings.HasPrefix(message, "script ran past its 2.5 s timeout (raise it") {
		t.Fatal(message)
	}
	f = &finished{status: 1, started: time.Now(), req: &Request{Timeout: 300}}
	if _, message := ending(f, failed, ""); message != "no such label" {
		t.Fatal(message)
	}
}

// SEC-3192 F8: a fill in flight when the session closes its pool lands on a closed pool: its worker is killed, not kept warm
// past the session, and no fill starts after Close.
func TestAFillThatLandsAfterCloseIsKilled(t *testing.T) {
	w, peer := socketWorker(t)
	release, starts := make(chan struct{}), 0
	pool := &Pool{goru: "g", least: 3, most: 12, start: func(_, prelude string) (*Worker, error) {
		starts++
		<-release
		return w, nil
	}}
	pool.Fill("p")
	pool.mu.Lock()
	filling := pool.filling
	pool.mu.Unlock()
	pool.Close()
	close(release)
	<-filling
	if err := peer.SetReadDeadline(time.Now().Add(5 * time.Second)); err != nil {
		t.Fatal(err)
	}
	if n, err := peer.Read(make([]byte, 1)); n != 0 || err == nil || errors.Is(err, os.ErrDeadlineExceeded) {
		t.Fatalf("the worker that landed after Close is alive: read %d, %v", n, err)
	}
	pool.Fill("p")
	pool.mu.Lock()
	ready, again := pool.ready, pool.filling
	pool.mu.Unlock()
	if ready != nil || again != nil || starts != 1 {
		t.Fatalf("a closed pool kept %v, fills %v, started %d", ready, again, starts)
	}
}

// The worker and the CLI are separate Go modules that ship apart (kit and CLI): their frame protocol constants are one value.
func TestTheCLIAndTheWorkerSpeakOneProtocol(t *testing.T) {
	source, err := os.ReadFile(filepath.Join("..", "..", "..", "stack", "tools", "goru-worker", "main.go"))
	if err != nil {
		t.Fatal(err)
	}
	match := regexp.MustCompile(`(?m)^const protocol = (\d+)$`).FindSubmatch(source)
	if len(match) < 2 || string(match[1]) != strconv.Itoa(protocol) {
		t.Fatalf("the worker's protocol %q, the CLI's %d", match, protocol)
	}
}

// A session that took more runs lately keeps more warm workers, up to its most; one whose takes are older than warmWindow keeps
// minWarm, so a sparse session starts no worker it would only kill unused when it ages out.
func TestPoolDepthFollowsTheSessionsTakes(t *testing.T) {
	n := 0
	pool := &Pool{goru: "g", least: 3, most: 12, start: func(_, prelude string) (*Worker, error) {
		n++
		return &Worker{started: time.Now(), exited: make(chan struct{}), unit: strconv.Itoa(n), prelude: prelude}, nil
	}}
	settled := func() int {
		pool.mu.Lock()
		filling := pool.filling
		pool.mu.Unlock()
		if filling != nil {
			<-filling
		}
		pool.mu.Lock()
		defer pool.mu.Unlock()
		return len(pool.ready)
	}
	for range 5 {
		if _, err := pool.Take(context.Background(), "p"); err != nil {
			t.Fatal(err)
		}
		settled()
	}
	if got := settled(); got != 5 {
		t.Fatalf("after 5 takes %d warm, want 5", got)
	}
	for range 3 * pool.most {
		if _, err := pool.Take(context.Background(), "p"); err != nil {
			t.Fatal(err)
		}
	}
	if got := settled(); got != pool.most {
		t.Fatalf("after %d takes %d warm, want pool.most %d", 3*pool.most+5, got, pool.most)
	}
	pool.mu.Lock()
	for i := range pool.takes {
		pool.takes[i] = pool.takes[i].Add(-warmWindow)
	}
	ready := len(pool.ready)
	pool.mu.Unlock()
	started := n
	if _, err := pool.Take(context.Background(), "p"); err != nil {
		t.Fatal(err)
	}
	if got := settled(); got != ready-1 || n != started {
		t.Fatalf("a take after a quiet window: %d warm and %d starts, want %d and none", got, n-started, ready-1)
	}
}

// A fill that lands after a run asked for another prelude kills its worker and keeps none of the old prelude.
func TestAFillForAnOldPreludeKillsItsWorker(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	var old *Worker
	var peer *net.UnixConn
	pool := &Pool{goru: "g", least: 3, most: 12, start: func(_, prelude string) (*Worker, error) {
		if prelude == "a" {
			close(entered)
			<-release
			return old, nil
		}
		return &Worker{started: time.Now(), exited: make(chan struct{}), prelude: prelude}, nil
	}}
	old, peer = socketWorker(t)
	old.prelude = "a"
	pool.Fill("a")
	<-entered
	pool.Fill("b") // a run asked for prelude b while the fill of a starts its worker
	close(release)
	pool.mu.Lock()
	filling := pool.filling
	pool.mu.Unlock()
	if filling != nil {
		<-filling
	}
	pool.mu.Lock()
	for _, w := range pool.ready {
		if w == old {
			pool.mu.Unlock()
			t.Fatal("the pool kept the worker of the old prelude")
		}
	}
	pool.mu.Unlock()
	if err := peer.SetReadDeadline(time.Now().Add(5 * time.Second)); err != nil {
		t.Fatal(err)
	}
	if _, err := peer.Read(make([]byte, 1)); !errors.Is(err, io.EOF) {
		t.Fatalf("the worker of the old prelude was not killed: %v", err)
	}
}

// A pool's starts hash the worker once: the same file under the same pin is vouched for, and a rewrite in place (its size and
// modification time put back) is hashed again and refused.
func TestAWorkerIsHashedOnceUntilItsFileChanges(t *testing.T) {
	vouchForTestFiles(t)
	goru := filepath.Join(t.TempDir(), "frostline-goru")
	hdWritePinned(t, goru, []byte("worker one"))
	base := hashes.Load()
	for range 3 {
		file, err := verified(goru)
		if err != nil {
			t.Fatal(err)
		}
		_ = file.Close()
	}
	if got := hashes.Load() - base; got != 1 {
		t.Fatalf("three starts hashed the worker %d times, want once", got)
	}
	before, err := os.Stat(goru)
	if err != nil {
		t.Fatal(err)
	}
	time.Sleep(20 * time.Millisecond)                     // past the filesystem's timestamp granularity
	err = os.WriteFile(goru, []byte("worker two"), 0o700) // #nosec G306 -- an executable test file
	if err != nil {
		t.Fatal(err)
	}
	if err = os.Chtimes(goru, before.ModTime(), before.ModTime()); err != nil {
		t.Fatal(err)
	}
	if file, err := verified(goru); err == nil {
		_ = file.Close()
		t.Fatal("a worker rewritten in place passed on its old hash")
	}
}

// vouchForTestFiles lets the hash cache keep a test's own files: they are settled at once and need not be root's.
func vouchForTestFiles(t *testing.T) {
	t.Helper()
	settled, sealed := settledFor, sealedWorker
	settledFor, sealedWorker = 0, func(string, os.FileInfo) bool { return true }
	t.Cleanup(func() { settledFor, sealedWorker = settled, sealed })
}

// The cache keys a vouched file by its pin too: the same file under a new pin is hashed again, and refused if it no longer
// matches.
func TestAChangedPinIsHashedAgain(t *testing.T) {
	vouchForTestFiles(t)
	goru := filepath.Join(t.TempDir(), "frostline-goru")
	hdWritePinned(t, goru, []byte("worker"))
	base := hashes.Load()
	file, err := verified(goru)
	if err != nil {
		t.Fatal(err)
	}
	_ = file.Close()
	other := sha256.Sum256([]byte("another worker"))
	if err = os.WriteFile(goru+".sha256", []byte(hex.EncodeToString(other[:])), 0o600); err != nil {
		t.Fatal(err)
	}
	if file, err := verified(goru); err == nil {
		_ = file.Close()
		t.Fatal("a worker passed under a pin it does not match")
	}
	if got := hashes.Load() - base; got != 2 {
		t.Fatalf("hashed %d times, want 2 (the new pin must be checked)", got)
	}
}

// Only a worker root alone can change is vouched for: a file the
// test user owns, settled or not, is hashed on every start, and a root-owned tool in root's folders is sealed.
func TestOnlyARootSealedWorkerIsVouchedFor(t *testing.T) {
	settled := settledFor
	settledFor = 0
	t.Cleanup(func() { settledFor = settled })
	goru := filepath.Join(t.TempDir(), "frostline-goru")
	hdWritePinned(t, goru, []byte("worker"))
	base := hashes.Load()
	for range 2 {
		file, err := verified(goru)
		if err != nil {
			t.Fatal(err)
		}
		_ = file.Close()
	}
	if got := hashes.Load() - base; got != 2 {
		t.Fatalf("a worker the user owns was hashed %d times in two starts, want 2", got)
	}
	info, err := os.Stat(goru)
	if err != nil {
		t.Fatal(err)
	}
	if os.Getuid() != 0 && sealedWorker(goru, info) {
		t.Fatal("a worker the test user owns counts as sealed")
	}
	tool, err := exec.LookPath("sh")
	if err != nil {
		t.Skip("no sh")
	}
	if info, err = os.Stat(tool); err != nil {
		t.Fatal(err)
	}
	if st, ok := info.Sys().(*syscall.Stat_t); !ok || st.Uid != 0 || st.Mode&0o022 != 0 {
		t.Skipf("%s is not root-sealed on this box", tool)
	}
	if !sealedWorker(tool, info) {
		t.Fatalf("%s, root's in root's folders, is not sealed", tool)
	}
	if sealedFolders(filepath.Dir(goru)) {
		t.Fatal("the test's own folder counts as root's alone")
	}
	if os.Getuid() == 0 { // only root can make a root-owned worker in a folder others may write
		err = os.Chmod(goru, 0o755) // #nosec G302 -- an executable test file
		if err != nil {
			t.Fatal(err)
		}
		if info, err = os.Stat(goru); err != nil || sealedWorker(goru, info) {
			t.Fatal("a root-owned worker under an open folder counts as sealed")
		}
	}
	if folder, err := os.Stat(filepath.Dir(tool)); err != nil || sealedWorker(tool, folder) {
		t.Fatal("a path whose file is not the opened one counts as sealed")
	}
	for _, st := range []syscall.Stat_t{{Uid: 1000, Mode: 0o755}, {Mode: 0o775}, {Mode: 0o757}} {
		if rootOnly(&st) {
			t.Errorf("uid %d mode %o counts as root's alone", st.Uid, st.Mode)
		}
	}
	if !rootOnly(&syscall.Stat_t{Mode: 0o755}) {
		t.Error("root's 0755 does not count as root's alone")
	}
}

// A file changed in the last second is hashed on every start: a write in the timestamp tick of a hash cannot hide.
func TestAJustWrittenWorkerIsHashedEveryTime(t *testing.T) {
	sealed := sealedWorker
	sealedWorker = func(string, os.FileInfo) bool { return true }
	t.Cleanup(func() { sealedWorker = sealed })
	goru := filepath.Join(t.TempDir(), "frostline-goru")
	hdWritePinned(t, goru, []byte("worker"))
	base := hashes.Load()
	for range 2 {
		file, err := verified(goru)
		if err != nil {
			t.Fatal(err)
		}
		_ = file.Close()
	}
	if got := hashes.Load() - base; got != 2 {
		t.Fatalf("hashed %d times, want 2", got)
	}
}

// A 4 CPU, 16 GB box keeps at most 4 warm workers for a session, about 68 MB (0.4% of its memory); a larger box keeps more, a
// smaller one fewer, never under 2 or over 12.
func TestTheBoxSizesThePool(t *testing.T) {
	const gib = 1 << 30
	for _, c := range []struct {
		cpus   int
		memory uint64
		want   int
	}{{4, 16 * gib, 4}, {2, 8 * gib, 2}, {1, 2 * gib, 2}, {8, 32 * gib, 8}, {16, 16 * gib, 4}, {64, 256 * gib, 12}} {
		if got := boxWarm(c.cpus, c.memory); got != c.want {
			t.Errorf("%d CPUs, %d GiB: %d, want %d", c.cpus, c.memory/gib, got, c.want)
		}
	}
	if memory := boxMemory(); memory < 64<<20 {
		t.Fatalf("this box's memory reads %d", memory)
	}
	if pool := NewPool("g"); pool.least < 2 || pool.least > 3 || pool.most < pool.least || pool.most > 12 {
		t.Fatalf("this box's pool keeps %d to %d", pool.least, pool.most)
	}
}
