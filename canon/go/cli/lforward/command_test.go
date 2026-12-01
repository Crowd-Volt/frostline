package lforward

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"strings"
	"syscall"
	"testing"
	"time"
)

var errLaunch = errors.New("the test launches nothing")

func lockedState(t *testing.T, store Store, id string, pid int) {
	t.Helper()
	if err := ensurePrivateDir(store.Dir()); err != nil {
		t.Fatal(err)
	}
	path := store.StatePath("c", "d", id)
	lock, err := AcquireLock(lockPath(path))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = lock.Close() })
	if err = store.Save(path, &State{ID: id, Context: "c", Device: "d", Port: 8081, PID: pid, Address: "10.0.0.2"}); err != nil {
		t.Fatal(err)
	}
}

func sleeper(t *testing.T) *exec.Cmd {
	t.Helper()
	cmd := exec.CommandContext(t.Context(), "sleep", "60")
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	return cmd
}

// A start whose target is not on the allowlist launches nothing and says how to allow it.
func TestStartRefusesATargetThatIsNotAllowed(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	launched := false
	_, fail := Start(t.Context(), store, "c", "d", Spec{ID: "8081", Port: 8081, To: "localhost:8081"}, func(*os.File) (*Child, error) { launched = true; return nil, errLaunch }, time.Second)
	if fail == nil || fail.Kind != "not-allowed" || fail.Code != 3 || !strings.Contains(fail.Next, "forward allow localhost:8081") || launched {
		t.Fatalf("%+v launched=%v", fail, launched)
	}
}

func TestStartRefusesAPortThatIsAlreadyForwarded(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	_, _ = store.Allow("c", "localhost:8081")
	lockedState(t, store, "8081", os.Getpid())
	_, fail := Start(t.Context(), store, "c", "d", Spec{ID: "8081", Port: 8081, To: "localhost:8081"}, func(*os.File) (*Child, error) { return nil, errLaunch }, time.Second)
	if fail == nil || fail.Kind != "exists" || fail.Next != "frostline forward rm 8081" {
		t.Fatalf("%+v", fail)
	}
}

// launcher plays the detached daemon: do runs where the daemon would, and the child is gone when it returns.
func launcher(do func()) Launch {
	return func(*os.File) (*Child, error) {
		gone := make(chan struct{})
		go func() { defer close(gone); do() }()
		return &Child{Exited: gone, Stop: func() {}}, nil
	}
}

func TestStartReturnsTheStateOnceTheBoxIsListening(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	_, _ = store.Allow("c", "localhost:8081")
	spec := Spec{ID: "8081", Port: 8081, To: "localhost:8081"}
	st, fail := Start(t.Context(), store, "c", "d", spec, launcher(func() {
		_ = store.Save(store.StatePath("c", "d", "8081"), &State{ID: "8081", Address: "10.0.0.2", Reach: "10.0.0.2:8081"})
		time.Sleep(time.Second)
	}), 3*time.Second)
	if fail != nil || st.Reach != "10.0.0.2:8081" {
		t.Fatalf("%+v %+v", st, fail)
	}
}

func TestStartReportsWhatTheDaemonCouldNotDo(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	_, _ = store.Allow("c", "localhost:8081")
	spec := Spec{ID: "8081", Port: 8081, To: "localhost:8081"}
	_, fail := Start(t.Context(), store, "c", "d", spec, launcher(func() {
		_ = writePrivate(strings.TrimSuffix(store.StatePath("c", "d", "8081"), ".json")+".err",
			[]byte(`{"error":"unauthorized","message":"this token has no forward permission","next":"ask the box's admin"}`))
		time.Sleep(time.Second)
	}), 3*time.Second)
	if fail == nil || fail.Kind != "unauthorized" || fail.Next != "ask the box's admin" || fail.Code != 1 {
		t.Fatalf("%+v", fail)
	}
}

func TestStartReportsADaemonThatExitedAndOneThatNeverAnswered(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	_, _ = store.Allow("c", "localhost:8081")
	spec := Spec{ID: "8081", Port: 8081, To: "localhost:8081"}
	_, fail := Start(t.Context(), store, "c", "d", spec, launcher(func() {}), 3*time.Second)
	if fail == nil || fail.Kind != "forward" || !strings.Contains(fail.Message, "did not start") {
		t.Fatalf("exited: %+v", fail)
	}
	stopped := make(chan struct{})
	never := make(chan struct{})
	_, fail = Start(t.Context(), store, "c", "d", spec, func(*os.File) (*Child, error) {
		return &Child{Exited: never, Stop: func() { close(stopped) }}, nil
	}, 100*time.Millisecond)
	if fail == nil || !strings.Contains(fail.Message, "no answer from the box") {
		t.Fatalf("silent: %+v", fail)
	}
	select {
	case <-stopped:
	default:
		t.Fatal("the daemon that never answered was left running")
	}
}

// Ctrl-C while a start waits stops the daemon it launched.
func TestStartInterruptedStopsTheDaemon(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	_, _ = store.Allow("c", "localhost:8081")
	ctx, cancel := context.WithCancel(t.Context())
	stopped := make(chan struct{})
	never := make(chan struct{})
	go func() { time.Sleep(50 * time.Millisecond); cancel() }()
	_, fail := Start(ctx, store, "c", "d", Spec{ID: "8081", Port: 8081, To: "localhost:8081"}, func(*os.File) (*Child, error) {
		return &Child{Exited: never, Stop: func() { close(stopped) }}, nil
	}, 10*time.Second)
	if fail == nil || fail.Code != 130 {
		t.Fatalf("%+v", fail)
	}
	<-stopped
}

// Remove signals a daemon only while it holds its lock; a state file whose lock is free names a dead forward, and its pid (which
// may be someone else's process now) is never touched.
func TestRemoveNeverSignalsAPidWhoseLockIsFree(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	bystander := sleeper(t)
	if err := ensurePrivateDir(store.Dir()); err != nil {
		t.Fatal(err)
	}
	_ = store.Save(store.StatePath("c", "d", "8081"), &State{ID: "8081", Context: "c", Device: "d", PID: bystander.Process.Pid})
	_, _, fail := Remove(t.Context(), store, "c", "d", "8081", false, 50*time.Millisecond)
	if fail == nil || fail.Kind != "not-found" {
		t.Fatalf("%+v", fail)
	}
	if err := bystander.Process.Signal(syscall.Signal(0)); err != nil {
		t.Fatalf("the bystander process was signalled: %v", err)
	}
}

func TestRemoveStopsTheDaemonThatHoldsTheLock(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	daemon := sleeper(t)
	lockedState(t, store, "8081", daemon.Process.Pid)
	removed, running, fail := Remove(t.Context(), store, "c", "d", "8081", false, 200*time.Millisecond)
	if fail != nil || len(removed) != 1 || removed[0] != "8081" {
		t.Fatalf("%v %v %+v", removed, running, fail)
	}
	if err := daemon.Wait(); err == nil || !strings.Contains(err.Error(), "terminated") {
		t.Fatalf("the daemon was not sent SIGTERM: %v", err)
	}
	if len(running) != 1 { // this test still holds the lock, so it reports the forward as not yet gone
		t.Fatalf("running %v", running)
	}
}

func TestRemoveAllWithNothingIsQuiet(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	if removed, running, fail := Remove(t.Context(), store, "c", "d", "", true, 10*time.Millisecond); fail != nil || len(removed)+len(running) != 0 {
		t.Fatalf("%v %v %+v", removed, running, fail)
	}
}

func TestRowsListLiveThenRecentlyEnded(t *testing.T) {
	store := Store{Root: privateRoot(t)}
	lockedState(t, store, "8081", os.Getpid())
	_ = store.Save(store.StatePath("c", "d", "9090")+".ended", &State{ID: "9090", Context: "c", Device: "d", Health: "ended", EndedAt: Now()})
	_ = store.Save(store.StatePath("c", "d", "7070")+".ended", &State{ID: "7070", Context: "c", Device: "d", Health: "ended", EndedAt: Now() - 7200})
	rows := store.Rows("c", "d")
	if len(rows) != 2 || rows[0].ID != "8081" || rows[0].Health != "listening" || rows[1].ID != "9090" || rows[1].Health != "ended" {
		t.Fatalf("%+v", rows)
	}
	if other := store.Rows("other", "d"); len(other) != 0 {
		t.Fatalf("another context's rows: %+v", other)
	}
}
