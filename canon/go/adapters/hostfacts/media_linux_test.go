package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/adapters/ax"
)

// heldBook is a session store whose record a test changes while it is read.
type heldBook struct {
	book
	record  map[string]any
	changed chan struct{}
	mu      sync.Mutex
}

func (b *heldBook) put(key string, value any) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.record[key] = value
	close(b.changed)
	b.changed = make(chan struct{})
}

func (b *heldBook) SessionsChanged(string) <-chan struct{} {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.changed
}

func (b *heldBook) SessionDoc(context.Context, string) ([]byte, bool, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	data, err := json.Marshal(b.record)
	if err != nil {
		return nil, false, errBook
	}
	return data, true, nil
}

// The observer that answers lives in the app. Once the app has ended its session stays up and nobody answers: a question must not wait
// out its time then, whether the app ended before it or while it waited. An app that is only slow keeps all of that time.
func TestAQuestionToTheAppEndsWithTheApp(t *testing.T) {
	const wait = 3 * time.Second
	ended := exitedApp(t)
	exit := map[string]any{"pid": ended, "exit_status": 0, "verified": true}
	for name, tc := range map[string]struct {
		during   func(frames string, store *heldBook) // runs once the question lies in the app's folder
		app      int
		before   bool // the record has the exit already
		answered bool
		unasked  bool
	}{
		"it had ended": {app: ended, before: true, unasked: true},
		"it ends while it is asked": {app: 1 << 22, during: func(frames string, store *heldBook) {
			_ = os.WriteFile(filepath.Join(frames, "client-pid.txt"), []byte(strconv.Itoa(ended)), 0o600)
			store.put("app_exit", exit)
		}},
		"another launch takes its place": {app: os.Getpid(), during: func(_ string, store *heldBook) { store.put("supervisor_pid", 124) }},
		"the device goes down":           {app: os.Getpid(), during: func(_ string, store *heldBook) { store.put("state", "ended") }},
		"it is slow": {app: os.Getpid(), answered: true, during: func(frames string, _ *heldBook) {
			time.Sleep(500 * time.Millisecond)
			name := filepath.Join(frames, "frostline-text-result-1.json")
			_ = os.WriteFile(name+".tmp", []byte(`{"status":"ok","on":0}`), 0o600)
			_ = os.Rename(name+".tmp", name)
		}},
	} {
		t.Run(name, func(t *testing.T) {
			f := exitFixture(t, tc.app)
			frames := filepath.Join(f.state, "frames-a")
			store := &heldBook{changed: make(chan struct{}), record: map[string]any{"id": "s1", "state": "ready", "boot_id": "b", "t_up": 10.25, "supervisor_pid": 123,
				"generation": 2, "runsh_pid": os.Getpid(), "frames": frames, "run": f.run}}
			if tc.before {
				store.put("app_exit", exit)
			}
			uid := uint32(os.Getuid()) //nolint:gosec // uid
			session, err := ReadControlSession(t.Context(), f.state, uid, "", store)
			if err != nil {
				t.Fatal(err)
			}
			if tc.during != nil {
				done := make(chan struct{})
				defer func() { <-done }()
				go func() {
					defer close(done)
					for range 1000 { // 10 s bounds a hang only
						if _, missing := os.Stat(filepath.Join(frames, "frostline-text-cmd-1.txt")); missing == nil {
							tc.during(frames, store)
							return
						}
						time.Sleep(10 * time.Millisecond)
					}
				}()
			}
			open := &ObservationSession{state: f.state, uid: uid, owners: store, session: session}
			m := media{session: open, app: open.life(store)}
			began := time.Now()
			reply, err := m.Command(t.Context(), "motion", "status", wait)
			if took := time.Since(began); took > wait-time.Second {
				t.Errorf("it took %v", took)
			}
			var stall *ax.StallError
			switch {
			case tc.answered:
				if err != nil || !strings.Contains(string(reply), `"on":0`) {
					t.Fatalf("a slow app's answer: %s %v", reply, err)
				}
			case errors.As(err, &stall):
				t.Fatalf("it waited all of its time for an app that is gone: %v", err)
			case err == nil:
				t.Fatalf("an answer from nobody: %s", reply)
			}
			if _, err := os.Stat(filepath.Join(frames, "frostline-text-cmd-1.txt")); (err != nil) != tc.unasked {
				t.Fatalf("the question in the folder: %v", err)
			}
		})
	}
}
