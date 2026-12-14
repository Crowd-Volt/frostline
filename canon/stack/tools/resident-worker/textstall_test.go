package main

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

// soak 11-25: a timed-out ui-tree read was nearly always still queued on the app's main thread (median queue 3.3 s, the walk
// 0.13 s). The timeout answer now says which of three things happened, from the observer's own marks.
//
// Nothing here is decided by the host's load. The fake observer claims (and marks) whichever command the call publishes,
// and textWaitOver holds the wait past its 0.4 s until the observer has acted or given up, so each answer is about a known
// state. The observer gives up only when the call has already answered (it never published), so a held wait always has an
// observer to release it. The client's deadline and the server's idle timeout are hang guards of minutes, not seconds: a
// starved check is slow, not wrong. waited_ms is at least the 0.4 s timeout (the code waits that long) and at most the
// call's own round trip as the client measured it.
func TestATextTimeoutSaysWhereTheTimeWent(t *testing.T) {
	const guard = 2 * time.Minute
	var observed atomic.Bool // the fake observer has done what this case needs, or given up
	oldOver, oldIdle := textWaitOver, ctrlIdleTimeout
	t.Cleanup(func() { textWaitOver, ctrlIdleTimeout = oldOver, oldIdle }) // runs after the fixture's server has stopped
	textWaitOver = func(until time.Time) bool {
		if !observed.Load() {
			time.Sleep(time.Millisecond)
			return false
		}
		return oldOver(until)
	}
	ctrlIdleTimeout = guard // the connection waits between cases however long a starved client takes
	f := newFixtureWait(t, 0.4)
	f.start(t)
	c := f.dial(t)
	call(t, c, 1, "ping", map[string]any{})

	// published is the newest command file numbered above after, or 0.
	published := func(after int64) int64 {
		entries, _ := os.ReadDir(f.frames)
		newest := int64(0)
		for _, e := range entries {
			var n int64
			if _, err := fmt.Sscanf(e.Name(), "frostline-text-cmd-%d.txt", &n); err == nil && n > after && n > newest {
				newest = n
			}
		}
		return newest
	}
	// claim is the observer for one call: it claims the first command published above after and writes the marker, then
	// releases the wait. It stops when answered closes (the call ended with nothing to claim). It reports the number it
	// claimed, or 0 and why not.
	type claimed struct {
		n   int64
		err error
	}
	claim := func(after int64, marker string, answered <-chan struct{}) claimed {
		defer observed.Store(true) // never leave the wait held
		var n int64
		for n = published(after); n == 0; n = published(after) {
			select {
			case <-answered:
				return claimed{err: errors.New("the call answered before a command was published")}
			case <-time.After(2 * time.Millisecond):
			}
		}
		base := filepath.Join(f.frames, fmt.Sprintf("frostline-text-cmd-%d", n))
		if err := os.Rename(base+".txt", base+".taken"); err != nil {
			return claimed{n, err}
		}
		if marker != "" {
			if err := os.WriteFile(base+".started", []byte(marker), 0o600); err != nil {
				return claimed{n, err}
			}
		}
		return claimed{n: n}
	}
	id := 1
	last := int64(0) // the previous case's command
	for _, tc := range []struct {
		name     string
		marker   string
		claimed  bool
		state    string
		taken    bool
		started  bool
		wantText []string
		queuedMS any
	}{
		{"nobody picked the command up", "", false, "no-pickup", false, false, []string{"did not pick it up", "not running"}, nil},
		{"claimed, never started: the main thread has not started it", "", true, "queued", true, false, []string{"the app's main thread has not started the read after", "(busy or blocked)"}, nil},
		{"started after a long queue and not finished", `{"queued_ms":4800}` + "\n", true, "walking", true, true, []string{"started after 4.8 s in the main-thread queue", "has not finished walking the tree"}, 4800.0},
		{"started with a marker that says nothing usable", `{"queued_ms":"soon"}`, true, "walking", true, true, []string{"has not finished walking the tree"}, nil},
		{"claimed, never started, and the one before it started", "", true, "queued", true, false, []string{"has not started the read after"}, nil},
		{"claimed and never started twice in a row: blocked", "", true, "blocked", true, false, []string{"has not started this read or the one before it (blocked)"}, nil},
	} {
		observed.Store(!tc.claimed) // nobody to wait for: the wait ends at its timeout
		answered := make(chan struct{})
		var observer sync.WaitGroup
		var cl claimed
		if tc.claimed {
			observer.Add(1)
			go func() { defer observer.Done(); cl = claim(last, tc.marker, answered) }()
		}
		id++
		req, err := frame(map[string]any{"jsonrpc": "2.0", "id": id, "method": "tree", "params": map[string]any{"all_nodes": false, "hit": false}}, ctrlMaxRequest)
		if err != nil {
			t.Fatal(err)
		}
		sent := time.Now()
		r := rawCallWithin(t, c, req, guard)
		took := time.Since(sent)
		close(answered)
		observer.Wait() // the observer is done before anything below can end the test
		if cl.err != nil {
			t.Fatalf("%s: the observer, command %d: %v", tc.name, cl.n, cl.err)
		}
		e, ok := r["error"].(map[string]any)
		if !ok || e["code"] != "timeout" {
			t.Fatalf("%s: %v", tc.name, r)
		}
		data, _ := e["data"].(map[string]any)
		n, _ := data["text_cmd"].(float64)
		if tc.claimed && int64(n) != cl.n {
			t.Fatalf("%s: the answer is about command %v, the observer claimed %d", tc.name, data["text_cmd"], cl.n)
		}
		if int64(n) != last+1 {
			t.Errorf("%s: command %v follows command %d", tc.name, data["text_cmd"], last)
		}
		last = int64(n)
		msg, _ := e["message"].(string)
		for _, want := range tc.wantText {
			if !strings.Contains(msg, want) {
				t.Errorf("%s: message %q lacks %q", tc.name, msg, want)
			}
		}
		if data["read_state"] != tc.state || data["taken"] != tc.taken || data["started"] != tc.started {
			t.Errorf("%s: data %v", tc.name, data)
		}
		if data["queued_ms"] != tc.queuedMS {
			t.Errorf("%s: queued_ms %v, want %v", tc.name, data["queued_ms"], tc.queuedMS)
		}
		if w, _ := data["waited_ms"].(float64); w < 400 || w > float64(took.Milliseconds()) {
			t.Errorf("%s: waited_ms %v, the call took %v", tc.name, data["waited_ms"], took)
		}
		if strings.Contains(msg, "CPU") {
			t.Errorf("%s: nothing measures the host's load, but the message says so: %q", tc.name, msg)
		}
		next, _ := data["next"].(string)
		if tc.state == "blocked" && !strings.HasPrefix(next, "frostline relaunch") {
			t.Errorf("%s: a blocked app gets a relaunch first: %q", tc.name, next)
		}
		if (tc.state == "queued" || tc.state == "walking") && !strings.Contains(next, "frostline relaunch") {
			t.Errorf("%s: the next step keeps the relaunch hint: %q", tc.name, next)
		}
		if next == "" {
			t.Errorf("%s: no next step", tc.name)
		}
	}
}

// The .started marker is written by the guest: a link, an oversize file, text that is not JSON and numbers out of range
// are never trusted, and never turn the answer into an error.
func TestAStartedMarkerFromTheGuestIsReadWithCare(t *testing.T) {
	dir := t.TempDir()
	write := func(name, body string) string {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	if _, queued, ok := startedMarker(write("good", `{"queued_ms":1234.4}`)); !ok || queued != 1234 {
		t.Errorf("a good marker: %v %v", queued, ok)
	}
	for name, body := range map[string]string{
		"not json": "queued", "negative": `{"queued_ms":-1}`, "huge": `{"queued_ms":1e300}`, "past a day": `{"queued_ms":86400001}`,
		"a string": `{"queued_ms":"4"}`, "null": `{"queued_ms":null}`, "oversize": `{"queued_ms":1,"pad":"` + strings.Repeat("x", 400) + `"}`,
		"duplicate key": `{"queued_ms":1,"queued_ms":2}`, "invalid UTF-8": "{\"queued_ms\":1,\"x\":\"\xff\"}",
	} {
		_, queued, ok := startedMarker(write(strings.ReplaceAll(name, " ", "-"), body))
		if !ok || queued != -1 {
			t.Errorf("%s: queued %d ok %v: a marker that says nothing usable still means the read started", name, queued, ok)
		}
	}
	target := write("target", `{"queued_ms":5}`)
	link := filepath.Join(dir, "link")
	if err := os.Symlink(target, link); err != nil {
		t.Fatal(err)
	}
	pipe := filepath.Join(dir, "pipe")
	if err := syscall.Mkfifo(pipe, 0o600); err != nil {
		t.Fatal(err)
	}
	folder := filepath.Join(dir, "folder")
	if err := os.Mkdir(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	for name, path := range map[string]string{"a link": link, "a named pipe": pipe, "a folder": folder, "a dangling link": filepath.Join(dir, "dangling")} {
		if name == "a dangling link" {
			if err := os.Symlink(filepath.Join(dir, "nowhere"), path); err != nil {
				t.Fatal(err)
			}
		}
		if _, _, ok := startedMarker(path); ok {
			t.Errorf("%s is not the observer's mark and does not say the read started", name)
		}
	}
	if _, _, ok := startedMarker(filepath.Join(dir, "absent")); ok {
		t.Error("no marker, not started")
	}
}

// A marker left from an earlier command is never mistaken for a new one: the command number skips every number with a
// leftover file, .started included.
func TestALeftoverStartedMarkerMovesTheCommandNumber(t *testing.T) {
	f := newFixtureWait(t, 0.3)
	f.start(t)
	c := f.dial(t)
	call(t, c, 1, "ping", map[string]any{})
	if err := os.WriteFile(filepath.Join(f.frames, "frostline-text-cmd-1.started"), []byte(`{"queued_ms":1}`), 0o600); err != nil {
		t.Fatal(err)
	}
	r := call(t, c, 2, "tree", map[string]any{"all_nodes": false, "hit": false})
	if e, _ := r["error"].(map[string]any); e == nil || e["code"] != "timeout" {
		t.Fatalf("%v", r)
	}
	if data, _ := r["error"].(map[string]any)["data"].(map[string]any); data["text_cmd"] != 2.0 || data["read_state"] != "no-pickup" {
		t.Errorf("the leftover marker must not make command 1 look started: %v", data)
	}
	if _, err := os.Stat(filepath.Join(f.frames, "frostline-text-cmd-1.txt")); err == nil {
		t.Error("command 1 was published over a leftover marker")
	}
}

// A walk time is never longer than the wait, whatever the mark's time says (a 1970 mtime used to give a huge number), and
// the mark's time is the opened file's.
func TestAMarksOldTimeCannotMakeTheWalkLongerThanTheWait(t *testing.T) {
	dir := t.TempDir()
	base := filepath.Join(dir, "frostline-text-cmd-3")
	if err := os.WriteFile(base+".taken", nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(base+".started", []byte(`{"queued_ms":10}`), 0o600); err != nil {
		t.Fatal(err)
	}
	for name, when := range map[string]time.Time{"1970": time.Unix(0, 0), "a year ago": time.Now().AddDate(-1, 0, 0), "the future": time.Now().Add(time.Hour)} {
		if err := os.Chtimes(base+".started", when, when); err != nil {
			t.Fatal(err)
		}
		info := textStall(dir, 3, 5*time.Second, 5*time.Second)
		var walked float64
		if _, err := fmt.Sscanf(info.why[strings.Index(info.why, "tree after ")+len("tree after "):], "%f s", &walked); err != nil {
			t.Fatalf("%s: %q: %v", name, info.why, err)
		}
		if walked < 0 || walked > 5 {
			t.Errorf("%s: walked %.1f s inside a 5 s wait: %q", name, walked, info.why)
		}
	}
}

// .taken is judged without following a final link, as the Python reader does (os.path.lexists): a name that exists is a claim, even
// a dangling link.
func TestTakenIsJudgedLikePythonsLexists(t *testing.T) {
	dir := t.TempDir()
	target := filepath.Join(dir, "target")
	if err := os.WriteFile(target, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, filepath.Join(dir, "frostline-text-cmd-2.taken")); err != nil {
		t.Fatal(err)
	}
	if info := textStall(dir, 2, time.Second, time.Second); !info.taken || info.state != "queued" {
		t.Errorf("a link at .taken exists as far as lstat goes: %+v", info)
	}
	if err := os.Symlink(filepath.Join(dir, "nowhere"), filepath.Join(dir, "frostline-text-cmd-3.taken")); err != nil {
		t.Fatal(err)
	}
	if info := textStall(dir, 3, time.Second, time.Second); !info.taken {
		t.Errorf("a dangling link at .taken is still a name that exists: %+v", info)
	}
}

// Blocked needs the command before it to be claimed, never started and never answered: an answer, a start, or no claim at all
// leaves the read merely not started.
func TestBlockedNeedsTheCommandBeforeItToBeStuck(t *testing.T) {
	dir := t.TempDir()
	touch := func(name string) {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(`{"queued_ms":1}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	state := func(n int64) string { return textStall(dir, n, time.Second, time.Second).state }
	touch("frostline-text-cmd-3.taken")
	if got := state(3); got != "queued" {
		t.Errorf("no command before it: %s", got)
	}
	touch("frostline-text-cmd-2.taken")
	if got := state(3); got != "blocked" {
		t.Errorf("the one before it claimed and not started: %s", got)
	}
	touch("frostline-text-result-2.json")
	if got := state(3); got != "queued" {
		t.Errorf("the one before it was answered: %s", got)
	}
	if err := os.Remove(filepath.Join(dir, "frostline-text-result-2.json")); err != nil {
		t.Fatal(err)
	}
	touch("frostline-text-cmd-2.started")
	if got := state(3); got != "queued" {
		t.Errorf("the one before it started: %s", got)
	}
	touch("frostline-text-cmd-1.taken")
	if got := state(1); got != "queued" {
		t.Errorf("command 1 has no command before it: %s", got)
	}
}
