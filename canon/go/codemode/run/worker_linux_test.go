//go:build linux

package run

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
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
	pool := &Pool{goru: "g", start: func(_, prelude string) (*Worker, error) {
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

// The pool keeps warmDepth workers so a run sent as the last one ended takes a worker that has booted for a run already, and it
// hands out the oldest first.
func TestPoolKeepsWarmDepthAndHandsOutTheOldest(t *testing.T) {
	n := 0
	pool := &Pool{goru: "g", start: func(_, prelude string) (*Worker, error) {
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
	pool := &Pool{goru: "g", start: func(_, prelude string) (*Worker, error) {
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
	pool := &Pool{goru: "g", start: func(_, prelude string) (*Worker, error) {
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
