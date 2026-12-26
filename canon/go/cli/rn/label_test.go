package rn

import (
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

// fakeSymbolicate is Metro's /symbolicate for the red page of a project in dir/metro-root (MEASURED 2026-12-24, Expo SDK 58): the first
// frame is the project's, the loader's are collapsed.
func fakeSymbolicate(w http.ResponseWriter, r *http.Request, dir string) {
	var asked struct {
		Stack []jsFrame `json:"stack"`
	}
	if json.NewDecoder(r.Body).Decode(&asked) != nil || len(asked.Stack) == 0 || !strings.Contains(asked.Stack[0].File, "/index.ts.bundle?platform=ios&dev=true") {
		http.Error(w, "TypeError", http.StatusInternalServerError)
		return
	}
	root, _ := os.ReadFile(filepath.Join(dir, "metro-root")) //nolint:gosec // the test's own file
	at := string(root)
	_ = json.NewEncoder(w).Encode(map[string]any{
		"stack": []map[string]any{
			{"methodName": "anonymous", "file": at + "/src/screens/SignIn.tsx", "lineNumber": 8, "column": 32, "collapse": false},
			{"methodName": "metroRequire", "file": at + "/node_modules/metro-runtime/src/polyfills/require.js", "lineNumber": 125, "column": 91, "collapse": true},
			{"methodName": "anonymous", "file": at + "/App.tsx", "lineNumber": 7, "column": 33, "collapse": false},
		},
		"codeFrame": map[string]any{"fileName": at + "/src/screens/SignIn.tsx", "location": map[string]any{"row": 8, "column": 32},
			"content": "\x1b[0m \x1b[90m  7 |\x1b[39m\n\x1b[31m\x1b[1m>\x1b[22m\x1b[39m\x1b[90m  8 |\x1b[39m const some = new Intl.ListFormat('en');\n \x1b[90m    |\x1b[39m   \x1b[31m\x1b[1m^\x1b[22m\x1b[39m"},
	})
}

// An app that shows only its red error page is not ready. The phone and the session stay, the answer names the project's own line,
// and it holds nothing of the phone's start.
func TestRnUpSaysTheErrorThatTheAppShows(t *testing.T) {
	box := newFakeBox(t, true)
	box.env.CLI.Env = append(box.env.CLI.Env, "RN_FAKE_ASKS=/index.ts.bundle?platform=ios&dev=true")
	box.put(t, "metro-root", "/work/fern")
	box.put(t, "look", redPage)
	box.put(t, "logs", redLog)
	port := strconv.Itoa(box.metroTCP)
	for _, args := range [][]string{{"--wait-for", "Continue"}, nil} { // the first starts the session, the second finds it
		result, code := box.run(t, append([]string{"up", "MyApp", "--port", port}, args...)...)
		if code != 1 || text(result, "error") != "js-error" || result["session_kept"] != true || result["at"] != "src/screens/SignIn.tsx:8" ||
			!strings.Contains(text(result, "code"), "new Intl.ListFormat") {
			t.Fatalf("rn up %v: %v (%d)", args, result, code)
		}
		if stack, _ := json.Marshal(result["stack"]); string(stack) != `["src/screens/SignIn.tsx:8","App.tsx:7"]` {
			t.Fatalf("stack %s", stack)
		}
		if next := text(result, "next"); !strings.HasPrefix(next, "frostline --device d1 rn reload") {
			t.Fatalf("next %q", next)
		}
	}
	app := `{"ok":true,"l%s":[{"t":102.5,"level":"fatal","label":"Error: ESC]0;owned\u0007a red one","message":"Error: ESC]0;owned\u0007a red one"}]}`
	app = strings.ReplaceAll(app, "ESC", "\\u001b") // the app's words write nothing but words into a terminal
	box.put(t, "look", strings.Replace(app, "l%s", "labels", 1))
	box.put(t, "logs", strings.Replace(app, "l%s", "lines", 1))
	if result, _ := box.run(t, "up", "MyApp", "--port", port); !strings.Contains(text(result, "message"), "shows an error: Error: a red one. The phone") {
		t.Fatalf("the app's own words: %q", text(result, "message"))
	}
	box.put(t, "look", `{"ok":true,"labels":[{"label":"Continue"}]}`) // the page is gone, and its line still in the log
	if result, code := box.run(t, "up", "MyApp", "--port", port); code != 0 || !ok(result) {
		t.Fatalf("an old error was said of an app that goes on: %v (%d)", result, code)
	}
	box.run(t, "down")
}

// MEASURED 2026-12-24 on a phone, 5 starts of a project that fails: 3 were called ready, because the red page was gone and Expo Go's own not
// there yet; and none named the file, because `logs --js` beside a session names the lines itself.
func TestRnUpWaitsForThePageOfAnErrorInItsLog(t *testing.T) {
	quick(t)
	box := newFakeBox(t, true)
	box.put(t, "looks", `{"ok":true,"labels":[]}`+"\n"+`{"ok":true,"labels":[{"label":"12:01"}]}`+"\n"+
		`{"ok":true,"labels":[{"label":"There was a problem running \"fern\"."},{"label":"Try again"},{"label":"Go home"}]}`)
	box.put(t, "logs", `{"ok":true,"lines":[{"t":101.5,"level":"fatal","message":"[runtime not ready]: TypeError: undefined cannot be used as a constructor.",`+
		`"at":"src/screens/SignIn.tsx:8","code":"const some = new Intl.ListFormat('en');","stack":["<global> (src/screens/SignIn.tsx:8:32)","<global> (App.tsx:7:0)"]}]}`)
	port := strconv.Itoa(box.metroTCP)
	result, code := box.run(t, "up", "MyApp", "--port", port)
	stack, _ := json.Marshal(result["stack"])
	if code != 1 || text(result, "error") != "js-error" || result["at"] != "src/screens/SignIn.tsx:8" || !strings.HasPrefix(text(result, "code"), "const some") ||
		string(stack) != `["src/screens/SignIn.tsx:8","App.tsx:7"]` {
		t.Fatalf("rn up: %v (%d)", result, code)
	}
	box.run(t, "down")
	box.put(t, "looks", `{"ok":true,"labels":[{"label":"Continue"}]}`) // the app caught it and went on
	if result, code = box.run(t, "up", "MyApp", "--port", port); code != 0 || !ok(result) {
		t.Fatalf("an app that goes on: %v (%d)", result, code)
	}
	box.run(t, "down")
}

func TestAwaitLabel(t *testing.T) {
	quick(t)
	limit := labelWait
	t.Cleanup(func() { labelWait = limit })
	later := func(name string) func(*testing.T, *fakeBox) { // the label comes a second later
		return func(t *testing.T, box *fakeBox) {
			t.Helper()
			time.AfterFunc(time.Second, func() { _ = os.Remove(filepath.Join(box.dir, name)) })
		}
	}
	never := func(*testing.T, *fakeBox) {}
	for _, tc := range []struct {
		then       func(*testing.T, *fakeBox)
		name, look string
		given      time.Duration
		least      time.Duration
		most       time.Duration
		moves      bool // something on the screen moves all the time
		moving     bool // a bundle is on its way
		found      bool
		limit      time.Duration // the longest that the wait may take, 0: 20 s
	}{ // a busy machine takes some seconds for what takes 300 ms here: most is far above that and far below the limit
		{name: "a screen that stands still", then: never, most: 10 * time.Second},
		{name: "the caller gave a time", given: 3 * time.Second, then: later("wait-miss"), found: true, least: 900 * time.Millisecond, most: 10 * time.Second},
		{name: "it says that it loads", look: `{"ok":true,"labels":[{"label":"Loading messages"}]}`, then: later("wait-miss"), found: true, least: 900 * time.Millisecond, most: 10 * time.Second},
		{name: "it shows no word yet", look: `{"ok":true,"labels":[{"label":"10:27"}]}`, then: later("wait-miss"), found: true, least: 900 * time.Millisecond, most: 10 * time.Second},
		{name: "a bundle is on its way", moving: true, then: later("wait-miss"), found: true, least: 900 * time.Millisecond, most: 10 * time.Second},
		{name: "a screen that never stands still", moves: true, then: never, limit: 1500 * time.Millisecond, least: 1500 * time.Millisecond, most: 10 * time.Second},
	} {
		t.Run(tc.name, func(t *testing.T) {
			box := newFakeBox(t, false)
			box.put(t, "wait-miss", "")
			if tc.look != "" {
				box.put(t, "look", tc.look)
			}
			if tc.moves {
				box.put(t, "moving", "")
			}
			if labelWait = 20 * time.Second; tc.limit != 0 {
				labelWait = tc.limit
			}
			tc.then(t, box)
			began := time.Now()
			seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in", given: tc.given, moving: func() bool { return tc.moving }})
			if took := time.Since(began); seen.found != tc.found || took < tc.least || took > tc.most {
				t.Fatalf("found %v after %s: want %v, between %s and %s", seen.found, took, tc.found, tc.least, tc.most)
			}
			if !tc.found && !strings.Contains(seen.missing("Sign in"), "On the screen: Fern, Continue.") {
				t.Fatalf("missing: %q", seen.missing("Sign in"))
			}
		})
	}
}

// --timeout is the label's, so without one it means nothing; and it is given on to the session and to the next step.
func TestRnUpTimeout(t *testing.T) {
	box := newFakeBox(t, false)
	port := strconv.Itoa(box.metroTCP)
	if result, code := box.run(t, "up", "MyApp", "--port", port, "--timeout", "5"); code == 0 || !strings.Contains(text(result, "message"), "--wait-for") {
		t.Fatalf("%v (%d)", result, code)
	}
	box.put(t, "wait-miss", "")
	began := time.Now()
	result, code := box.run(t, "up", "MyApp", "--port", port, "--wait-for", "Welcome", "--timeout", "2")
	defer box.run(t, "down")
	if took := time.Since(began); code != 1 || took < 2*time.Second || !strings.Contains(text(result, "message"), `no "Welcome" came on its screen in 2 s`) ||
		!strings.Contains(text(result, "next"), "--wait-for 'Welcome to Expo' --timeout 2") {
		t.Fatalf("after %s: %v (%d)", took, result, code)
	}
}

// `logs --js` names the project's own line instead of twenty of the bundle. An answer without a session, or without an error, is not
// touched, and neither is a byte beside the stacks.
func TestNameLines(t *testing.T) {
	box := newFakeBox(t, true)
	box.env.CLI.Env = append(box.env.CLI.Env, "RN_FAKE_ASKS=/index.ts.bundle?platform=ios&dev=true")
	box.put(t, "metro-root", "/work/fern")
	frames := `"stack":["anonymous (http://127.0.0.1:8081/index.ts.bundle:95086:32)","metroRequire (http://127.0.0.1:8081/index.ts.bundle:125:91)"]`
	log := `{"ok":true,"count":3,"lines":[{"t":1.5,"level":"info","message":"a <b> & c"},{"level":"fatal",` + frames + `},{"level":"fatal",` + frames + "}]}\n"
	if got := box.env.NameLines(t.Context(), []byte(log)); string(got) != log {
		t.Fatalf("without a session: %s", got)
	}
	port := strconv.Itoa(box.metroTCP)
	if result, code := box.run(t, "up", "MyApp", "--port", port); code != 0 {
		t.Fatalf("%v (%d)", result, code)
	}
	defer box.run(t, "down")
	named := `"at":"src/screens/SignIn.tsx:8","code":"const some = new Intl.ListFormat('en');","stack":["anonymous (src/screens/SignIn.tsx:8:32)","anonymous (App.tsx:7:33)"]`
	if got, want := string(box.env.NameLines(t.Context(), []byte(log))), strings.ReplaceAll(log, frames, named); got != want {
		t.Fatalf("got  %s\nwant %s", got, want)
	}
	for _, other := range []string{"", "not JSON", `{"ok":true,"lines":["a line"]}`, `{"ok":true,"lines":[{"stack":["native code"]}]}`} {
		if got := box.env.NameLines(t.Context(), []byte(other)); string(got) != other {
			t.Fatalf("%q became %q", other, got)
		}
	}
}
