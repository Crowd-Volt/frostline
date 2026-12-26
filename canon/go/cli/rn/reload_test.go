package rn

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// fakeKeeper is a session's control socket: reload answers 2 sent, "symbolicate" names a line of the project, and what the app asked Metro
// for is a function of what was sent and tapped so far.
type fakeKeeper struct {
	box     *fakeBox
	bundle  func(k *fakeKeeper) string // the bundle record's state now: "" for no request since the reload
	app     string                     // the session's app
	reloads int                        // reload verbs so far
}

func (k *fakeKeeper) taps() int {
	data, _ := os.ReadFile(filepath.Join(k.box.dir, "tap.log"))
	return strings.Count(string(data), "\n")
}

func (k *fakeKeeper) serve(t *testing.T) string {
	t.Helper()
	dir, err := os.MkdirTemp("", "c") // short: a unix socket path
	if err != nil {
		t.Fatal(err)
	}
	ln, err := new(net.ListenConfig).Listen(t.Context(), "unix", filepath.Join(dir, "control"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = ln.Close(); _ = os.RemoveAll(dir) })
	go func() {
		for {
			conn, aerr := ln.Accept()
			if aerr != nil {
				return
			}
			line, _ := bufio.NewReader(conn).ReadString('\n')
			_, _ = io.WriteString(conn, k.answer(line)+"\n")
			_ = conn.Close()
		}
	}()
	return dir
}

func (k *fakeKeeper) answer(line string) string {
	fields := strings.Fields(line)
	now := func() string { data, _ := json.Marshal(unixNow()); return string(data) }
	switch {
	case fields[0] == "symbolicate":
		return `{"ok":true,"stack":["src/screens/SignIn.tsx:8","App.tsx:7"],"code":"const some = new Intl.ListFormat('en')"}`
	case fields[0] == "reload":
		k.reloads++
		return `{"ok":true,"reload_sent":2}`
	case fields[0] == "bundle":
		state := k.bundle(k)
		if state == "loaded" {
			return `{"ok":true,"app":{"bundle":{"started":` + fields[1] + `,"seconds":0.1,"state":"loaded"}}}`
		}
		if state != "" && state != "loading" {
			return `{"ok":true,"app":{"bundle":{"started":` + fields[1] + `,"seconds":0.1,"state":"failed","error":"` + state + `"}}}`
		}
		time.Sleep(20 * time.Millisecond) // the bound of the wait, in a test's time
		return `{"ok":false,"error":"timeout"}`
	case k.reloads+k.taps() > 0 && k.bundle(k) == "loading":
		return `{"ok":true,"rn_app":"` + k.app + `","app":{"bundle":{"started":` + now() + `,"state":"loading"}}}`
	}
	return `{"ok":true,"rn_app":"` + k.app + `","app":{"bundle":{"started":1,"state":"loading"}}}` // a fetch from before the reload
}

func quick(t *testing.T) {
	t.Helper()
	still, quiet, calm, page := stillFor, reloadQuiet, reloadCalm, pageWait
	stillFor, reloadQuiet, reloadCalm, pageWait = 50*time.Millisecond, 100*time.Millisecond, 50*time.Millisecond, 2*time.Second
	enough, near, again, every := stillEnough, stillNear, stillAgain, askEvery
	stillEnough, stillNear, stillAgain, askEvery = 250*time.Millisecond, 50*time.Millisecond, 100*time.Millisecond, time.Millisecond
	t.Cleanup(func() { stillFor, reloadQuiet, reloadCalm, pageWait = still, quiet, calm, page })
	t.Cleanup(func() { stillEnough, stillNear, stillAgain, askEvery = enough, near, again, every })
	ended := endedEvery
	endedEvery = 100 * time.Millisecond
	t.Cleanup(func() { endedEvery = ended })
}

// endsAfter has the phone's app end, as the phone tells it (MEASURED 2026-12-25): the wait for a label goes on to its end and calls it a label
// that did not come, the status takes longer than anybody waits, and a look says that the app is gone.
func (b *fakeBox) endsAfter(t *testing.T, after time.Duration) {
	t.Helper()
	b.put(t, "wait-takes", "6s")
	b.put(t, "wait-miss", `{"ok":false,"error":"timeout"}`)
	end := func() {
		_ = os.WriteFile(filepath.Join(b.dir, "look"), []byte(`{"ok":false,"error":"gone","message":"the app exited while the session stayed up","next":"frostline autopsy"}`), 0o600)
	}
	if after == 0 {
		end()
		return
	}
	timer := time.AfterFunc(after, end)
	t.Cleanup(func() { timer.Stop() })
}

func (b *fakeBox) put(t *testing.T, name, content string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(b.dir, name), []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
}

const (
	expoPage = `{"ok":true,"labels":[{"label":"There was a problem running \"fern\"."},{"label":"Unhandled JS Exception: TypeError: undefined cannot be used as a constructor."},{"label":"Try again"},{"label":"Go home"}]}`
	redPage  = `{"ok":true,"labels":[{"label":"[runtime not ready]: TypeError: undefined cannot be used as a constructor."},{"label":"anonymous"}]}`
	redLog   = `{"ok":true,"lines":[{"t":100.5,"level":"info","message":"PERF"},{"t":101.5,"level":"fatal","kind":"js-error","message":"[runtime not ready]: TypeError: undefined cannot be used as a constructor.","stack":["anonymous (http://127.0.0.1:8081/index.ts.bundle:95086:32)"]}]}`
)

// SEC-3510 F1/F2: a reload that fetched nothing ends soon, whatever the phone shows, and says what that is; with the label there
// before and after it has its own error and exit 3 (the label may predate the edit). A fetch that is still running is waited for.
func TestReloadExpect(t *testing.T) {
	quick(t)
	none := func(*fakeKeeper) string { return "" }
	loaded := func(*fakeKeeper) string { return "loaded" }
	slow := 0
	for _, tc := range []struct {
		name   string
		bundle func(*fakeKeeper) string
		files  map[string]string
		error  string
		says   string
		ok     bool
		taps   int
		sent   int
		exit   int
	}{
		{name: "the label was there, no fetch", bundle: none, error: notReloaded, says: "already on screen before it", sent: 1, exit: exitNotReloaded},
		{name: "fetched", bundle: loaded, ok: true, sent: 1},
		{name: "a slow fetch in flight", bundle: func(*fakeKeeper) string {
			if slow++; slow < 40 {
				return "loading"
			}
			return "loaded"
		}, ok: true, sent: 1},
		{name: "no fetch, another page", bundle: none, files: map[string]string{"wait-miss": ""}, error: "no-bundle", says: "On the screen: Fern, Continue", sent: 1, exit: 1},
		{name: "gone after the reload, no fetch", bundle: none, files: map[string]string{"wait-miss": "", "wait-once": ""}, error: "no-bundle", says: "On the screen: Fern", sent: 1, exit: 1},
		{name: "fetched, not there", bundle: loaded, files: map[string]string{"wait-miss": ""}, error: "not-ready", says: `no "Hello from the edit" on it. On the screen: Fern, Continue.`, sent: 1, exit: 1},
		{name: "Metro refuses", bundle: func(*fakeKeeper) string { return "SyntaxError: Unexpected token (Metro answered 500)" }, error: "bundle-failed", says: "SyntaxError: Unexpected token", sent: 1, exit: 1},
		{name: "Expo Go's page is up", bundle: func(k *fakeKeeper) string {
			if k.taps() == 0 {
				return ""
			}
			return "loaded"
		}, files: map[string]string{"look": expoPage, "look-tapped": `{"ok":true,"labels":[{"label":"Continue"}]}`, "wait-miss": ""}, ok: true, says: `"Try again" was tapped`, taps: 1},
		{name: "the error is still there", bundle: loaded, files: map[string]string{"look": redPage, "logs": redLog, "wait-miss": ""}, error: "no", says: "", sent: 1, exit: 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			box := newFakeBox(t, false)
			for name, content := range tc.files {
				box.put(t, name, content)
			}
			keeper := &fakeKeeper{box: box, app: expoGoPrefix + "58", bundle: tc.bundle}
			result, err := box.env.reloadWithProof(t.Context(), keeper.serve(t), "Hello from the edit", 0, 20*time.Second)
			if err != nil {
				t.Fatal(err)
			}
			if tc.error == "no" { // the error of before the reload is old: it is no error of the new JavaScript
				if text(result, "error") == "js-error" {
					t.Fatalf("an old error was said of the new bundle: %v", result)
				}
				return
			}
			if ok(result) != tc.ok || text(result, "error") != tc.error || !strings.Contains(text(result, "message"), tc.says) {
				t.Fatalf("result %v", result)
			}
			if code := reloadExit(result); code != tc.exit || keeper.taps() != tc.taps || keeper.reloads != tc.sent {
				t.Fatalf("exit %d, %d taps, %d reloads: want %d, %d, %d", code, keeper.taps(), keeper.reloads, tc.exit, tc.taps, tc.sent)
			}
			if strings.Contains(text(result, "next"), " down") {
				t.Fatalf("next: %q", text(result, "next"))
			}
		})
	}
}

// The page comes up over the app after the reload, when Metro has served the mended project: it is tapped away there too, once.
func TestReloadTapsExpoGosPageThatCameWithTheReload(t *testing.T) {
	quick(t)
	box := newFakeBox(t, false)
	box.put(t, "wait-miss", "")
	keeper := &fakeKeeper{box: box, app: expoGoPrefix + "58", bundle: func(k *fakeKeeper) string {
		if k.taps() == 0 { // the page comes with the reload, and the bundle under it loads
			_ = os.WriteFile(filepath.Join(box.dir, "look"), []byte(expoPage), 0o600)
			_ = os.WriteFile(filepath.Join(box.dir, "look-tapped"), []byte(`{"ok":true,"labels":[{"label":"Continue"}]}`), 0o600)
		}
		return "loaded"
	}}
	result, err := box.env.reloadWithProof(t.Context(), keeper.serve(t), "Continue", 0, 20*time.Second)
	if err != nil || !ok(result) || keeper.reloads != 1 || keeper.taps() != 1 || text(result, "tapped") != "Try again" {
		t.Fatalf("%v, %v: %d reloads, %d taps", result, err, keeper.reloads, keeper.taps())
	}
}

// A reload right after another one waits first, and its answer says that it did and why; one that did not wait says nothing of it.
func TestReloadSaysThatItWaitedForTheOneBefore(t *testing.T) {
	quick(t)
	for _, tc := range []struct {
		says   string
		before float64 // seconds since the last reload
	}{{"", 1000}, {"2 s, as another reload had just happened", 1}} {
		box := newFakeBox(t, false)
		keeper := &fakeKeeper{box: box, app: "MyApp", bundle: func(*fakeKeeper) string { return "loaded" }}
		dir := keeper.serve(t)
		if err := os.WriteFile(filepath.Join(dir, "last-reload"), []byte(fmt.Sprint(unixNow()-tc.before)), 0o600); err != nil {
			t.Fatal(err)
		}
		result, err := box.env.reloadWithProof(t.Context(), dir, "Continue", 3*time.Second, 20*time.Second)
		if err != nil || !ok(result) || !strings.HasPrefix(text(result, "waited"), tc.says) || tc.says == "" && result["waited"] != nil {
			t.Errorf("a reload %v s after another: %v, %v", tc.before, result, err)
		}
	}
}

// An app of the caller's own that shows the same words is not Expo Go: nothing in it is tapped.
func TestReloadTapsNothingInAnotherApp(t *testing.T) {
	quick(t)
	box := newFakeBox(t, false)
	box.put(t, "wait-miss", "")
	box.put(t, "look", expoPage)
	keeper := &fakeKeeper{box: box, app: "MyApp", bundle: func(*fakeKeeper) string { return "" }}
	result, err := box.env.reloadWithProof(t.Context(), keeper.serve(t), "Continue", 0, 20*time.Second)
	if err != nil || ok(result) || keeper.taps() != 0 || !strings.Contains(text(result, "message"), "Try again") {
		t.Fatalf("%v, %v: %d taps", result, err, keeper.taps())
	}
}

// A new error of the new JavaScript is said with the project's own line, and the next step is the reload that proves the mend.
func TestReloadSaysTheErrorOfTheNewJavaScript(t *testing.T) {
	quick(t)
	box := newFakeBox(t, false)
	box.put(t, "wait-miss", "")
	keeper := &fakeKeeper{box: box, app: "MyApp", bundle: func(*fakeKeeper) string {
		_ = os.WriteFile(filepath.Join(box.dir, "look"), []byte(redPage), 0o600)
		_ = os.WriteFile(filepath.Join(box.dir, "logs"), []byte(redLog), 0o600)
		return "loaded"
	}}
	result, err := box.env.reloadWithProof(t.Context(), keeper.serve(t), "Continue", 0, 20*time.Second)
	if err != nil || text(result, "error") != "js-error" || result["at"] != "src/screens/SignIn.tsx:8" ||
		text(result, "message") != "The app opened and stopped with an error: TypeError: undefined cannot be used as a constructor, src/screens/SignIn.tsx:8. The phone d1 stays up." {
		t.Fatalf("%v, %v", result, err)
	}
	if text(result, "next") != "frostline --device d1 rn reload" || !strings.Contains(text(result, "hint"), "mend src/screens/SignIn.tsx:8 first") {
		t.Fatalf("next %q, hint %q", text(result, "next"), text(result, "hint"))
	}
}
