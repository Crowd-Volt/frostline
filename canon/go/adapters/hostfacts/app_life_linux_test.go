package hostfacts

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/domain/model"
	"frostline/ports"
)

// lifeOf is the life of the app pid on a device whose record can be changed.
func lifeOf(t *testing.T, pid int) (*AppLife, *heldBook) {
	t.Helper()
	f := exitFixture(t, pid)
	frames := filepath.Join(f.state, "frames-a")
	store := &heldBook{changed: make(chan struct{}), record: map[string]any{"id": "s1", "state": "ready", "boot_id": "b", "t_up": 10.25, "supervisor_pid": 123,
		"generation": 2, "runsh_pid": os.Getpid(), "frames": frames, "run": f.run}}
	uid := uint32(os.Getuid()) //nolint:gosec // uid
	session, err := ReadControlSession(t.Context(), f.state, uid, "", store)
	if err != nil {
		t.Fatal(err)
	}
	return &AppLife{Book: store, State: f.state, UID: uid, Session: session}, store
}

// The process is gone a moment before its supervisor has written how it ended. An answer waits for that account, but only for so long,
// and it never waits for an app that runs or for one that another launch has followed.
func TestHowAnAppEnded(t *testing.T) {
	const wait, late = 500 * time.Millisecond, 100 * time.Millisecond
	ended := exitedApp(t)
	account := map[string]any{"pid": ended, "exit_signal": "SIGTRAP", "verified": true}
	const nobody = 1 << 22 // over the most a process number can be
	reaped := map[string]any{"pid": nobody, "exit_status": 0, "verified": true}
	for name, tc := range map[string]struct {
		later  func(*heldBook) // happens a moment after the question
		app    int
		ended  bool
		record bool
		most   time.Duration
	}{
		"its account comes a moment later": {app: ended, ended: true, record: true, most: wait, later: func(b *heldBook) { b.put("app_exit", account) }},
		"nobody accounts for it":           {app: ended, ended: true, most: 4 * wait},
		"its process is not there, and its account comes a moment later": {app: nobody, ended: true, record: true, most: wait,
			later: func(b *heldBook) { b.put("app_exit", reaped) }},
		"its process is not there, and nobody accounts for it": {app: nobody, most: 4 * wait},
		"it runs":                          {app: os.Getpid(), most: late},
		"another launch follows it":        {app: ended, ended: true, most: 4 * wait, later: func(b *heldBook) { b.put("supervisor_pid", 124) }},
		"the account of the app before it": {app: os.Getpid(), most: late, later: func(b *heldBook) { b.put("app_exit", account) }},
		"the device is taken down":         {app: ended, most: 4 * wait, later: func(b *heldBook) { b.put("state", "stopping") }},
		"it is started again":              {app: ended, ended: true, most: 4 * wait, later: func(b *heldBook) { b.put("state", "relaunching") }},
	} {
		t.Run(name, func(t *testing.T) {
			life, store := lifeOf(t, tc.app)
			if tc.later != nil {
				timer := time.AfterFunc(late, func() { tc.later(store) })
				defer timer.Stop()
			}
			began := time.Now()
			end, ok := life.End(t.Context(), wait)
			if ok != tc.ended || (len(end.Record) != 0) != tc.record || ok && end.PID != int64(tc.app) {
				t.Errorf("end %d %s, %v", end.PID, end.Record, ok)
			}
			if took := time.Since(began); took > tc.most {
				t.Errorf("it took %v", took)
			}
		})
	}
}

// A call that took the session while the app ran learns of its end from the record as it is now: its process is gone by then, and the
// record that the call began with has no word of it.
func TestACallHearsOfAnEndDuringIt(t *testing.T) {
	const nobody = 1 << 22 // over the most a process number can be
	life, store := lifeOf(t, nobody)
	o := observer{session: &ObservationSession{session: life.Session, state: life.State, uid: life.UID}, book: store}
	if exited, _ := o.AppExited(t.Context()); exited {
		t.Error("nobody has said that it ended")
	}
	store.put("app_exit", map[string]any{"pid": nobody, "exit_status": 3, "verified": true})
	if exited, record := o.AppExited(t.Context()); !exited || !strings.Contains(string(record), `"exit_status"`) {
		t.Errorf("%v %s", exited, record)
	}
	store.put("supervisor_pid", 124)
	if exited, _ := o.AppExited(t.Context()); exited {
		t.Error("the end of one launch is told of another")
	}
}

// A crash stops the app before its core is written, and only then is it a zombie.
func TestAnAppThatCrashesHasStopped(t *testing.T) {
	t.Parallel()
	const runs, status = "71 (Ss Ends) S 60 71 60 0 -1", "Name:\tSs Ends\nState:\tS (sleeping)\nCoreDumping:\t%d\nTHP_enabled:\t1\n"
	for _, tc := range []struct {
		stat, status string
		want         bool
	}{
		{stat: runs, status: fmt.Sprintf(status, 0)},
		{stat: runs, status: fmt.Sprintf(status, 1), want: true},
		{stat: runs}, // its status could not be read
		{stat: "71 (Ss Ends) Z 60 71 60 0 -1", want: true},
		{stat: "71 (Ss", status: fmt.Sprintf(status, 1)},
	} {
		if got := hasStopped([]byte(tc.stat), []byte(tc.status)); got != tc.want {
			t.Errorf("%q, %q: %v", tc.stat, tc.status, got)
		}
	}
}

// A watch ends when the app's process exits, before anybody has written a word of it into the record.
func TestAWatchEndsWithTheProcess(t *testing.T) {
	app := exec.CommandContext(t.Context(), "cat")
	quit, err := app.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err = app.Start(); err != nil {
		t.Skipf("cannot start a process: %v", err)
	}
	t.Cleanup(func() { _ = app.Wait() })
	life, store := lifeOf(t, app.Process.Pid)
	watched, stop := life.While(t.Context())
	defer stop()
	store.put("t_look", 1) // any change of the record is looked at, and the app runs
	select {
	case <-watched.Done():
		t.Fatal("the watch ended while the app ran")
	case <-time.After(50 * time.Millisecond):
	}
	if err = quit.Close(); err != nil {
		t.Fatal(err)
	}
	select {
	case <-watched.Done():
	case <-time.After(5 * time.Second):
		t.Fatal("the watch went on without the app")
	}
	if !ports.AppIsGone(t.Context(), watched) {
		t.Error("the end of the app was taken for the caller's")
	}
}

// Another launch in the app's place ends no watch: what still looks at the one before it hears so from the device.
func TestAWatchDoesNotEndWithARestart(t *testing.T) {
	life, store := lifeOf(t, os.Getpid())
	watched, stop := life.While(t.Context())
	defer stop()
	store.put("supervisor_pid", 124)
	select {
	case <-watched.Done():
		t.Fatal("a restart was taken for the end of the app")
	case <-time.After(100 * time.Millisecond):
	}
}

// A watch that its caller ends says nothing of the app, and leaves nobody behind.
func TestAWatchEndsWithItsCaller(t *testing.T) {
	life, _ := lifeOf(t, os.Getpid())
	ctx, cancel := context.WithCancel(t.Context())
	watched, stop := life.While(ctx)
	cancel()
	<-watched.Done()
	stop()
	if ports.AppIsGone(ctx, watched) {
		t.Error("the caller's end was taken for the app's")
	}
}

// A tap knows the way its screen is turned (tap_linux.go puts it into the session it was opened on), and the record does not say it: a
// device on its side is the same launch, and its app ends as any other.
func TestTheEndOfAnAppOnATurnedDevice(t *testing.T) {
	ended := exitedApp(t)
	life, store := lifeOf(t, ended)
	life.Session.Geometry.Orientation = model.LandscapeLeft
	store.put("app_exit", map[string]any{"pid": ended, "exit_status": 0, "verified": true})
	if end, ok := life.End(t.Context(), 500*time.Millisecond); !ok || end.PID != int64(ended) || len(end.Record) == 0 {
		t.Errorf("end %d %s, %v", end.PID, end.Record, ok)
	}
	watched, stop := life.While(t.Context())
	defer stop()
	select {
	case <-watched.Done():
	case <-time.After(2 * time.Second):
		t.Error("the watch went on without the app")
	}
}
