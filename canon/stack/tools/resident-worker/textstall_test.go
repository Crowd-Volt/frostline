package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

// soak 11-25: a timed-out ui-tree read was nearly always still queued on the app's main thread (median queue 3.3 s, the walk
// 0.13 s). The timeout answer now says which of three things happened, from the observer's own marks.
func TestATextTimeoutSaysWhereTheTimeWent(t *testing.T) {
	f := newFixtureWait(t, 0.4)
	f.start(t)
	c := f.dial(t)
	call(t, c, 1, "ping", map[string]any{})

	claim := func(n string, marker string) {
		end := time.Now().Add(5 * time.Second)
		for time.Now().Before(end) {
			if _, err := os.Stat(filepath.Join(f.frames, "frostline-text-cmd-"+n+".txt")); err == nil {
				break
			}
			time.Sleep(2 * time.Millisecond)
		}
		if err := os.Rename(filepath.Join(f.frames, "frostline-text-cmd-"+n+".txt"), filepath.Join(f.frames, "frostline-text-cmd-"+n+".taken")); err != nil {
			t.Errorf("claim %s: %v", n, err)
			return
		}
		if marker != "" {
			if err := os.WriteFile(filepath.Join(f.frames, "frostline-text-cmd-"+n+".started"), []byte(marker), 0o600); err != nil {
				t.Errorf("mark %s: %v", n, err)
			}
		}
	}
	id := 1
	for _, tc := range []struct {
		name     string
		n        string
		marker   string
		claimed  bool
		state    string
		taken    bool
		started  bool
		wantText []string
		queuedMS any
	}{
		{"nobody picked the command up", "1", "", false, "no-pickup", false, false, []string{"did not pick it up", "not running"}, nil},
		{"claimed, never started: the main thread has not started it", "2", "", true, "queued", true, false, []string{"the app's main thread has not started the read after", "(busy or blocked)"}, nil},
		{"started after a long queue and not finished", "3", `{"queued_ms":4800}` + "\n", true, "walking", true, true, []string{"started after 4.8 s in the main-thread queue", "has not finished walking the tree"}, 4800.0},
		{"started with a marker that says nothing usable", "4", `{"queued_ms":"soon"}`, true, "walking", true, true, []string{"has not finished walking the tree"}, nil},
		{"claimed, never started, and the one before it started", "5", "", true, "queued", true, false, []string{"has not started the read after"}, nil},
		{"claimed and never started twice in a row: blocked", "6", "", true, "blocked", true, false, []string{"has not started this read or the one before it (blocked)"}, nil},
	} {
		if tc.claimed {
			go claim(tc.n, tc.marker)
		}
		id++
		r := call(t, c, id, "tree", map[string]any{"all_nodes": false, "hit": false})
		e, ok := r["error"].(map[string]any)
		if !ok || e["code"] != "timeout" {
			t.Fatalf("%s: %v", tc.name, r)
		}
		msg, _ := e["message"].(string)
		for _, want := range tc.wantText {
			if !strings.Contains(msg, want) {
				t.Errorf("%s: message %q lacks %q", tc.name, msg, want)
			}
		}
		data, _ := e["data"].(map[string]any)
		if data["read_state"] != tc.state || data["taken"] != tc.taken || data["started"] != tc.started {
			t.Errorf("%s: data %v", tc.name, data)
		}
		if data["queued_ms"] != tc.queuedMS {
			t.Errorf("%s: queued_ms %v, want %v", tc.name, data["queued_ms"], tc.queuedMS)
		}
		if w, _ := data["waited_ms"].(float64); w < 300 || w > 3000 {
			t.Errorf("%s: waited_ms %v", tc.name, data["waited_ms"])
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
