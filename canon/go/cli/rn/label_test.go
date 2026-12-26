package rn

import (
	"cmp"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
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
		still      string // the box's words for a screen that stands still
		least      time.Duration
		most       time.Duration
		moves      bool // something on the screen moves all the time
		moving     bool // a bundle is on its way
		found      bool
		limit      time.Duration // the longest that the wait may take, 0: 20 s
	}{ // a busy machine takes some seconds for what takes 300 ms here: most is far above that and far below the limit
		{name: "a screen that stands still", then: never, most: 10 * time.Second},
		{name: "it says that it loads", look: `{"ok":true,"labels":[{"label":"Loading messages"}]}`, then: later("wait-miss"), found: true, least: 900 * time.Millisecond, most: 10 * time.Second},
		{name: "it shows no word yet", look: `{"ok":true,"labels":[{"label":"10:27"}]}`, then: later("wait-miss"), found: true, least: 900 * time.Millisecond, most: 10 * time.Second},
		{name: "a bundle is on its way", moving: true, then: later("wait-miss"), found: true, least: 900 * time.Millisecond, most: 10 * time.Second},
		{name: "a spinner turns on it", still: `{"ok":true,"still":true,"changes":9,"animating":[96,96,48,48],"changing":[{"kind":"small","rect":[96,96,32,32]}]}`, then: later("wait-miss"), found: true, least: 900 * time.Millisecond, most: 10 * time.Second},
		{name: "a screen that never stands still", moves: true, then: never, limit: 1500 * time.Millisecond, least: 1500 * time.Millisecond, most: 10 * time.Second},
	} { // in an agent's shell, without a time
		t.Run(tc.name, func(t *testing.T) {
			box := newFakeBox(t, false)
			box.put(t, "wait-miss", "")
			if tc.look != "" {
				box.put(t, "look", tc.look)
			}
			if tc.moves {
				box.put(t, "moving", "")
			}
			if tc.still != "" {
				box.put(t, "still-says", tc.still)
			}
			if labelWait = 20 * time.Second; tc.limit != 0 {
				labelWait = tc.limit
			}
			tc.then(t, box)
			began := time.Now()
			seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in", moving: func() bool { return tc.moving }})
			if took := time.Since(began); seen.found != tc.found || took < tc.least || took > tc.most {
				t.Fatalf("found %v after %s: want %v, between %s and %s", seen.found, took, tc.found, tc.least, tc.most)
			}
			if !tc.found && !strings.Contains(seen.missing("Sign in"), "On the screen: Fern, Continue.") {
				t.Fatalf("missing: %q", seen.missing("Sign in"))
			}
		})
	}
}

// When the label has come, the other question to the phone ends with the wait: nothing asks behind the caller's back.
func TestAWaitThatIsOverAsksNothingMore(t *testing.T) {
	quick(t)
	box := newFakeBox(t, false)
	box.env.AgentShell = true
	box.put(t, "wait-miss", "")
	var asked, asking atomic.Bool
	seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in", moving: func() bool {
		asked.Store(true)
		asking.Store(true)
		defer asking.Store(false)
		_ = os.Remove(filepath.Join(box.dir, "wait-miss")) // the label comes while the screen is looked at
		time.Sleep(time.Second)
		return true
	}})
	if !seen.found || !asked.Load() || asking.Load() {
		t.Errorf("found %v, the screen was looked at %v and still is %v", seen.found, asked.Load(), asking.Load())
	}
}

// In an agent's shell one rule holds with a time from the caller and without: as long as stillEnough, or stillNear beside a near label, and
// the answer says that the wait ended early and names the command that waits on.
func TestOneRuleWithATimeAndWithout(t *testing.T) {
	quick(t)
	for _, given := range []time.Duration{0, 90 * time.Second} {
		for miss, want := range map[string]int{`{"ok":false,"error":"timeout"}`: 5, "": 1} {
			box := newFakeBox(t, false)
			box.put(t, "wait-miss", miss)
			seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in", given: given})
			rounds := strings.Count(readAll(filepath.Join(box.dir, "still.log")), "\n")
			answer := seen.notReady(&Options{WaitFor: "Sign in", LabelWait: given, Port: 8081})
			box.env.settle(answer, nil)
			said, on := nextIn(answer), "frostline --device d1 wait --timeout "+strconv.Itoa(wholeSeconds(cmp.Or(given, labelWait)))+" 'Sign in'"
			if rounds != want || !seen.standing || !seen.early || !strings.Contains(text(answer, "message"), " The wait ended after ") ||
				said.Next != on && !slices.Contains(said.Or, on) {
				t.Errorf("given %s: %d looks at the screen, want %d: %+v, %+v", given, rounds, want, seen, answer)
			}
		}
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
	result, code := box.run(t, "up", "MyApp", "--port", port, "--wait-for", "Welcome", "--timeout", "90")
	defer box.run(t, "down")
	or, _ := json.Marshal(result["or"])
	if took := time.Since(began); code != 1 || took > 30*time.Second ||
		!strings.Contains(text(result, "message"), `no "Welcome" on it. On the screen: Fern, Continue. The wait ended after `) ||
		!strings.Contains(text(result, "message"), `s and not after 90, as "Welcome to Expo" is nearly the label asked for.`) ||
		text(result, "next") != "frostline --device d1 wait --timeout 90 Welcome" || !strings.Contains(string(or), "--wait-for 'Welcome to Expo' --timeout 90") {
		t.Fatalf("after %s: %v (%d)", took, result, code)
	}
}

// MEASURED 2026-12-25: four of fifty agents gave a label that never came 90 or 120 s, and each of them sat that time out in front of a screen
// that stood still. The time is a limit.
func TestATimeIsALimit(t *testing.T) {
	quick(t)
	const (
		noNear  = `{"ok":false,"error":"timeout"}`
		stands  = `{"ok":true,"still":true,"changes":0}`
		spinner = `{"ok":true,"still":true,"changes":9,"animating":[96,96,48,48],"changing":[{"kind":"small","rect":[96,96,32,32]}]}`
		caret   = `{"ok":true,"still":true,"changes":9,"animating":[32,484,48,64],"changing":[{"kind":"small","rect":[48,484,16,32]}]}`
		widest  = `{"ok":true,"still":true,"changes":9,"animating":[0,453,73,71],"changing":[{"kind":"small","rect":[54,491,18,34]}]}`
		dot     = `{"ok":true,"still":true,"changes":9,"animating":[134,484,67,64],"changing":[{"kind":"small","rect":[192,500,16,16]}]}`
		dots    = `{"ok":true,"still":true,"changes":9,"animating":[67,484,268,64],"changing":[{"kind":"small","rect":[96,500,16,32]},{"kind":"small","rect":[288,500,16,32]}]}`
	)
	for _, tc := range []struct {
		name, miss, still, look string
		gone, moving, comes     bool // the phone answers no wait for a still screen, a bundle is on its way, the label comes after a second
		early                   bool
		rounds                  int // looks at the screen's stillness at the least
	}{
		{name: "nothing like it on a still screen", miss: noNear, still: stands, early: true, rounds: 5},
		{name: "a near match", still: stands, early: true, rounds: 1},
		{name: "a caret", miss: noNear, still: caret, early: true, rounds: 5},
		{name: "a caret on the widest phone", miss: noNear, still: widest, early: true, rounds: 5},
		{name: "a spinner that stands in three rows", miss: noNear, still: `{"ok":true,"still":true,"animating":[96,96,48,48],"changing":[{"kind":"small","rect":[96,96,32,48]}]}`, comes: true},
		{name: "a dot that blinks", miss: noNear, still: dot, comes: true},
		{name: "a loader of dots far apart", miss: noNear, still: dots, comes: true},
		{name: "a near match on a screen that loads", still: stands, look: `{"ok":true,"labels":[{"label":"Loading messages"}]}`, comes: true},
		{name: "a bundle on its way", miss: noNear, still: stands, moving: true, comes: true},
		{name: "a spinner", miss: noNear, still: spinner, comes: true},
		{name: "a spinner whose place is not said", miss: noNear, still: `{"ok":true,"still":true,"animating":[96,96,48,48]}`, comes: true},
		{name: "a place without its rectangle", miss: noNear, still: `{"ok":true,"still":true,"animating":[96,96,48,48],"changing":[{"kind":"small"}]}`, comes: true},
		{name: "motion that covers the screen", still: `{"ok":true,"still":false,"changes":9}`, comes: true},
		{name: "a change in every round", miss: noNear, still: `{"ok":true,"still":true,"changes":1}`, comes: true},
		{name: "it never stands still", miss: noNear, gone: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			box := newFakeBox(t, false)
			box.put(t, "wait-miss", tc.miss)
			box.put(t, "still-says", tc.still)
			if tc.look != "" {
				box.put(t, "look", tc.look)
			}
			if tc.gone {
				box.put(t, "moving", "")
			}
			if tc.comes {
				time.AfterFunc(time.Second, func() { _ = os.Remove(filepath.Join(box.dir, "wait-miss")) })
			}
			const given = 3 * time.Second
			began := time.Now()
			seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in", given: given, moving: func() bool { return tc.moving }})
			took, rounds := time.Since(began), strings.Count(readAll(filepath.Join(box.dir, "still.log")), "\n")
			said := seen.missing("Sign in") + seen.ended(given, "")
			switch {
			case seen.found != tc.comes, seen.early != tc.early, seen.standing != tc.early:
				t.Fatalf("after %s: %+v", took, seen)
			case tc.early && (took > given/2 || !strings.Contains(said, "stands still") || !strings.Contains(said, "and not after 3, as nothing on this screen moves any more")),
				tc.comes && took < 900*time.Millisecond, tc.gone && (took < given || strings.Contains(said, "The wait ended")):
				t.Fatalf("after %s: %s", took, said)
			case tc.early && !strings.HasPrefix(readAll(filepath.Join(box.dir, "still.log")), "--ms 50 "):
				t.Fatal("a round is as short as the wait beside a near match")
			case rounds < tc.rounds, tc.rounds == 1 && rounds > 2, tc.gone && rounds > 40: // a phone that answers at once is not asked in a circle
				t.Fatalf("%d looks at the screen in %s", rounds, took)
			}
		})
	}
}

// An error that the app shows ends the wait whatever time it has, also on a screen that never stands still.
func TestAnErrorEndsAWaitWithATime(t *testing.T) {
	quick(t)
	box := newFakeBox(t, true)
	box.put(t, "wait-miss", "")
	box.put(t, "moving", "")
	box.put(t, "look", redPage)
	box.put(t, "logs", redLog)
	if seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in", given: 3 * time.Second}); seen.broken == nil || seen.waited > 2*time.Second {
		t.Fatalf("%+v", seen)
	}
}

// An app that ended while its label was waited for shows nothing any more, whatever time the wait has and in every shell. The end is said once,
// in the phone's own words.
func TestAnAppThatEndedEndsTheWait(t *testing.T) {
	quick(t)
	for _, agent := range []bool{true, false} {
		for _, given := range []time.Duration{0, 5 * time.Second} {
			box := newFakeBox(t, false)
			box.env.AgentShell = agent
			box.put(t, "moving", "")
			box.endsAfter(t, 500*time.Millisecond)
			seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in", given: given})
			answer := box.env.labelTrouble(&Options{WaitFor: "Sign in", LabelWait: given, Port: 8081}, seen)
			if !seen.gone || seen.waited < 500*time.Millisecond || seen.waited > 3*time.Second || text(answer, "error") != "gone" ||
				text(answer, "next") != "frostline autopsy" ||
				text(answer, "message") != `The app ended while "Sign in" was waited for: the app exited while the session stayed up` {
				t.Errorf("a wait of %s, agent %v: %+v, %v", given, agent, seen, answer)
			}
		}
	}
}

// The wait for a label ends with the app: its answer says why, and nobody asks a second time.
func TestAWaitThatEndedWithTheAppIsBelieved(t *testing.T) {
	quick(t)
	endedEvery = time.Hour
	for _, agent := range []bool{true, false} {
		box := newFakeBox(t, false)
		box.env.AgentShell = agent
		box.put(t, "moving", "")
		box.put(t, "wait-miss", `{"ok":false,"error":"timeout","why":"app-exited","message":"the app has ended (exit status 0); 'Sign in' cannot come any more","next":"frostline autopsy"}`)
		seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in", given: 5 * time.Second})
		answer := box.env.labelTrouble(&Options{WaitFor: "Sign in", LabelWait: 5 * time.Second, Port: 8081}, seen)
		if !seen.gone || seen.waited > 2*time.Second || text(answer, "error") != "gone" || text(answer, "next") != "frostline autopsy" ||
			!strings.HasPrefix(text(answer, "message"), `The app ended while "Sign in" was waited for: the app has ended (exit status 0)`) {
			t.Errorf("agent %v: %+v, %v", agent, seen, answer)
		}
	}
}

// A look that does not answer, or answers with another error, ends no wait: the app may be busy.
func TestALookWithoutAnAnswerEndsNoWait(t *testing.T) {
	quick(t)
	for _, look := range []string{`{"ok":false,"error":"timeout"}`, `no answer`} {
		box := plainShell(t)
		box.put(t, "wait-takes", "1s")
		box.put(t, "look", look)
		if seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in"}); !seen.found || seen.gone {
			t.Errorf("%s: %+v", look, seen)
		}
	}
}

// An alert over the app answers each look at once: the box is not asked in a circle until the screen has stood still.
func TestAnAnswerAtOnceIsNotAskedForInACircle(t *testing.T) {
	quick(t)
	stillEnough = time.Hour
	box := newFakeBox(t, false)
	box.put(t, "wait-miss", `{"ok":false,"error":"expectation","stopped_early":true}`)
	seen := box.env.awaitLabel(t.Context(), &labelAsk{label: "Sign in", given: 2 * time.Second})
	if asked := strings.Count(readAll(filepath.Join(box.dir, "wait.log")), "\n"); asked < 3 || asked > 25 || seen.waited < 2*time.Second {
		t.Errorf("asked %d times in %s", asked, seen.waited)
	}
}

// The screen has to be the same all the time: one whose words change between two looks begins anew.
func TestOtherWordsBeginTheStillTimeAnew(t *testing.T) {
	quick(t)
	box := newFakeBox(t, false)
	box.put(t, "wait-miss", `{"ok":false,"error":"timeout"}`)
	var looks []string
	for _, word := range strings.Fields("one two three four five six seven eight nine ten") {
		looks = append(looks, `{"ok":true,"labels":[{"label":"`+word+`"}]}`)
	}
	box.put(t, "looks", strings.Join(looks, "\n"))
	if !box.env.nothingComes(t.Context(), &labelAsk{label: "Sign in", given: time.Minute}) {
		t.Fatal("not over")
	}
	if rounds := strings.Count(readAll(filepath.Join(box.dir, "still.log")), "\n"); rounds < len(looks)+4 {
		t.Fatalf("over after %d looks: ten screens, and five looks at the last", rounds)
	}
}

// A label that begins with a hyphen is no option of the command that waits on, and without a time from the caller nothing is said of one.
func TestTheCommandThatWaitsOn(t *testing.T) {
	missed := &labelAnswer{early: true, standing: true, waited: 12 * time.Second, box: map[string]any{}}
	for label, want := range map[string]string{"Sign in": "frostline wait --timeout 120 'Sign in'", "-1 item": "frostline wait --timeout 120 -- '-1 item'"} {
		answer := missed.notReady(&Options{WaitFor: label, LabelWait: 2 * time.Minute, Port: 8081})
		(&Env{}).settle(answer, nil)
		if text(answer, "next") != want || !strings.HasSuffix(text(answer, "message"), " The wait ended after 12 s and not after 120, as nothing on this screen moves any more.") {
			t.Errorf("%q: %v", label, answer)
		}
	}
	answer := (&labelAnswer{waited: time.Minute, box: map[string]any{}}).notReady(&Options{WaitFor: "Sign in", Port: 8081})
	(&Env{}).settle(answer, nil)
	if answer["next"] != nil || answer["or"] != nil || strings.Contains(text(answer, "message"), "The wait ended") ||
		!strings.Contains(text(answer, "message"), "came on its screen in 60 s") || !strings.Contains(text(answer, "hint"), "frostline wait LABEL --timeout SECONDS") {
		t.Errorf("a wait that went to its end, without a time: %v", answer)
	}
	if said := (&labelAnswer{early: true}).ended(time.Minute, ""); said != "" { // the caller ended it
		t.Errorf("of a screen that did not stand still: %q", said)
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
