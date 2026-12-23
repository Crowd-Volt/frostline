package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io/fs"
	"log/slog"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/internal/events"
	"frostline/private"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// The property of a private device (frostline up --private) is stated over every verb a caller can name, the core's own and Python's:
// without its key no call reaches it, whoever makes the call and however it names the device. The verbs that may run on one
// without the key stand in one table here, each with its reason, and a verb that is not in it is expected to be refused: a new
// verb is refused until somebody writes its reason down.

const (
	hushed     = "hush-1"                                      // the private device
	hushedRun  = "agent-20261203T000000-000000001-" + hushed   // the run it is in
	hushedApp  = "Whisper"                                     // its app, which no call without the key hears of
	hushedID   = "com.example.whisper"                         // that app's bundle id
	hushedKey  = "k3yk3yk3yk3yk3yk3yk3yk3yk3yk3yk3y-of-hush-1" // its key
	hushedMCP  = "whsp"                                        // an agent session whose own device a-whsp is private too
	otherKey   = "0th3r0th3r0th3r0th3r0th3r0th3r-of-another"
	privateWhy = `"refused_by":"private"`
)

// withoutKey are the verbs that run on a private device without its key, and why each may.
var withoutKey = map[string]string{
	"down":         "a phone that takes the machine's memory can be ended by whoever needs it: its saved data stays, and stays private",
	"version":      "the kit's own version: no device",
	"device types": "the kit's list of types: no device",
	"device list":  "says how many private devices there are, never which",
	"app add":      "the account's app library",
	"app list":     "the account's app library",
	"app remove":   "the account's app library",
	"_blob":        "the upload store",
	"_enroll":      "the account's enrolment",
	"_session":     "the session records the runtime's own steps keep: refusing them would lose the device, and gc would take its folders for nobody's",
	"_ps":          "the process table the same steps read",
	"_admit":       "the room check of a start, which counts devices",
}

// privateBox is a gate box with the device hushed up and private, a second private device that is an agent session's own, and a
// device of nobody's in particular.
func privateBox(t *testing.T, with ...func(*service.Config)) *gateBox {
	t.Helper()
	g := newGateBox(t, with...)
	book := private.Open(g.state)
	for _, device := range []string{hushed, "a-" + hushedMCP} {
		word, err := book.Give(device, hushedKey, time.Now())
		if err != nil || word == nil {
			t.Fatalf("no word for %s: %v", device, err)
		} else if device == hushed {
			must(t, book.MarkRun(hushedRun, private.Mark{Device: hushed, ID: word.ID}))
		}
	}
	for run, says := range map[string]string{"run-own": "an app of one's own", hushedRun: hushedApp} { // the private device's is the newest run
		dir := filepath.Join(g.state, "runs", run)
		must(t, os.MkdirAll(dir, 0o700))
		must(t, os.WriteFile(filepath.Join(dir, "run-sh.log"), []byte("prefix=/x\n"+says+"\nwrapper-exit=1\n"), 0o600))
		at := time.Now()
		if run != hushedRun {
			at = at.Add(-time.Hour)
		}
		must(t, os.Chtimes(dir, at, at))
	}
	sleeper := exec.CommandContext(t.Context(), "sleep", "300") // what the record names as its supervisor: the device counts as up
	must(t, sleeper.Start())
	t.Cleanup(func() { _ = sleeper.Process.Kill(); _ = sleeper.Wait() })
	inode, _ := events.Inode(sleeper.Process.Pid)
	supervisor := fmt.Sprintf(`"supervisor_pid":%d,"supervisor_ino":%d,`, sleeper.Process.Pid, inode)
	seedSession(t, g.owners, hushed, []byte(`{`+supervisor+`"id":"`+hushedRun+`","state":"ready","device":"`+hushed+`","run":"`+g.state+`/runs/`+hushedRun+
		`","app":{"app_name":"`+hushedApp+`.app","bundle_id":"`+hushedID+`"}}`))
	return g
}

// smallest is a verb's smallest argument document; a group of verbs (artifacts, token) has no grammar of its own.
func smallest(t *testing.T, verb string) string {
	t.Helper()
	if catalog().Parser(verb) == nil {
		return "{}"
	}
	return string(minimalArguments(t, verb))
}

func (g *gateBox) try(t *testing.T, verb string, c wire.Call) reply { //nolint:gocritic // a test helper
	t.Helper()
	if catalog().Parser(verb) == nil {
		return roundTrip(t, g.sock, c)
	}
	return g.send(t, verb, &c)
}

func privateRefused(r reply) bool { return strings.Contains(r.out+r.errText, privateWhy) }

// callable are the verbs a caller can name, sorted.
func callable(t *testing.T) []string {
	t.Helper()
	cat := catalog()
	var names []string
	for _, name := range slices.Sorted(maps.Keys(cat.Verbs)) {
		if cat.Callable(name) && !authz.InternalStep(name) {
			names = append(names, name)
		}
	}
	if len(names) < 60 {
		t.Fatalf("only %d verbs can be called: the catalog or this test changed", len(names))
	}
	return names
}

// callers are who calls: a person's shell, a page through `frostline serve`, an agent's script and an agent's MCP tool.
var callers = []struct {
	who     string
	origin  wire.Origin
	session string
	agent   bool
}{
	{who: "a shell", origin: wire.OriginCLI},
	{who: "a page", origin: wire.OriginServe},
	{who: "an agent's script", origin: wire.OriginCodeMode, agent: true, session: hushedMCP},
	{who: "an agent's tool", origin: wire.OriginMCP, agent: true, session: hushedMCP},
}

func TestAPrivateDeviceNeedsItsKeyEveryVerb(t *testing.T) {
	g := privateBox(t)
	for _, verb := range callable(t) {
		why, free := withoutKey[verb]
		if free && why == "" {
			t.Errorf("%s runs without the key and nobody says why", verb)
		}
		args := smallest(t, verb)
		for _, by := range callers {
			for name, key := range map[string]string{"no key": "", "another device's key": otherKey} {
				before := g.spy.ranCount(verb)
				c := call(verb, hushed, args, nil)
				c.Origin, c.RunOwnerOnly, c.Session, c.DeviceKey = by.origin, by.agent, by.session, key
				r := g.try(t, verb, c)
				if strings.Contains(r.out, "forward changes require a direct shell") { // refused before, on every device (forwardStepRefused)
					continue
				}
				if privateRefused(r) == free {
					t.Errorf("%s from %s with %s: refused as private = %v, want %v: %q", verb, by.who, name, privateRefused(r), !free, r.out+r.errText)
				}
				if !free && g.spy.ranCount(verb) != before {
					t.Errorf("%s from %s with %s ran its handler", verb, by.who, name)
				}
			}
		}
		c := call(verb, hushed, args, nil)
		c.DeviceKey = hushedKey
		if r := g.try(t, verb, c); privateRefused(r) != (verb == "state save") { // a snapshot is open to every call
			t.Errorf("%s with the key: refused as private = %v: %q", verb, privateRefused(r), r.out+r.errText)
		}
	}
	for verb := range withoutKey {
		if !slices.Contains(callable(t), verb) {
			t.Errorf("%s runs without the key here, and is no verb", verb)
		}
		if !service.KeyFree(verb) {
			t.Errorf("%s runs without the key here, and not in the service's table", verb)
		}
	}
}

// The word of a private device ends without its key only from a person's shell, and only by its own flag: a page or an agent's script
// that cleans up never ends it.
func TestOnlyAShellEndsAPrivateDeviceWithoutItsKey(t *testing.T) {
	g := privateBox(t)
	for _, by := range callers {
		for _, args := range []string{`{"all":true}`, `{"all":true,"private":false}`, `{"app":"` + hushedApp + `","private":true}`, `{"private":true}`, `{"all":true,"private":true}`} {
			c := call("state clear", hushed, args, nil)
			c.Origin, c.RunOwnerOnly, c.Session = by.origin, by.agent, by.session
			may := by.origin == wire.OriginCLI && args == `{"all":true,"private":true}`
			before := g.spy.ranCount("state clear")
			r := g.try(t, "state clear", c)
			if privateRefused(r) == may || (g.spy.ranCount("state clear") != before) != may {
				t.Errorf("%s: state clear %s: refused as private = %v: %q", by.who, args, privateRefused(r), r.out+r.errText)
			}
			if may && !strings.Contains(r.out, "busy") { // its supervisor runs
				t.Errorf("the data of a private device that runs was erased: %q", r.out)
			}
			if w, err := private.Open(g.state).Word(hushed); err != nil || w == nil {
				t.Fatalf("%s: state clear %s ended the word: %v", by.who, args, err)
			}
		}
	}
}

// Every argument that names a device, an agent session or a run is refused when it names a private one, from a call on another
// device: the arguments come from the catalog's annotations.
func TestAPrivateDeviceNeedsItsKeyByArgument(t *testing.T) {
	g := privateBox(t)
	covered := map[schema.Reach]int{}
	for _, verb := range callable(t) {
		grammar := catalog().Parser(verb)
		if grammar == nil || service.KeyFree(verb) && verb != "device claim" {
			continue
		}
		for _, a := range grammar.Arguments {
			var values []string
			switch a.Reach {
			case schema.ReachDevice:
				values = []string{hushed}
			case schema.ReachSession:
				values = []string{hushedMCP}
			case schema.ReachRun:
				values = []string{hushedRun, g.state + "/runs/" + hushedRun, g.state + "/runs/" + hushedRun + "/", "./" + hushedRun, "x/../" + hushedRun}
			case schema.ReachNone, schema.ReachSnapshot, schema.ReachEvery:
				continue
			}
			for _, value := range values {
				extra, err := json.Marshal(map[string]any{a.Name: value})
				must(t, err)
				before := g.spy.ranCount(verb)
				c := call(verb, g.own, mergeArguments(t, minimalArguments(t, verb), string(extra)), nil)
				if r := g.try(t, verb, c); !privateRefused(r) || g.spy.ranCount(verb) != before {
					t.Errorf("%s %s=%s was not refused as private: %q", verb, a.Name, value, r.out+r.errText)
				}
				covered[a.Reach]++
			}
		}
	}
	for _, reach := range []schema.Reach{schema.ReachDevice, schema.ReachSession, schema.ReachRun} {
		if covered[reach] == 0 {
			t.Errorf("no argument of reach %s was checked", reach)
		}
	}
}

// `wait --for run-done:RUN` names a run inside a longer text, which no table of arguments shows: the handler asks for the key itself.
func TestAWaitForARunOfAPrivateDeviceNeedsItsKey(t *testing.T) {
	g := privateBox(t)
	for _, run := range []string{hushedRun, g.state + "/runs/" + hushedRun, "./" + hushedRun} {
		args := `{"cond":["run-done:` + run + `"],"timeout":1}`
		c := call("wait", g.own, args, nil)
		if r := g.try(t, "wait", c); !privateRefused(r) || strings.Contains(r.out+r.errText, hushedRun) {
			t.Errorf("without the key: %q", r.out+r.errText)
		}
		c = call("wait", hushed, args, nil)
		c.DeviceKey = hushedKey
		if r := g.try(t, "wait", c); privateRefused(r) {
			t.Errorf("with the key: %q", r.out+r.errText)
		}
	}
}

// No answer to a call without the key says which device is private, what it runs or which run it is in: not a list, not a check of the
// machine, not another device's refusal.
func TestNoAnswerNamesAPrivateDevice(t *testing.T) {
	g := privateBox(t)
	more := map[string][]string{ // the forms of a verb that read more than its smallest call
		"device list": {`{"all":true}`}, "autopsy": {`{"run":"last"}`}, "logs": {`{"run":"last"}`}, "report": {`{"run":"last"}`},
		"down": {`{"all":true}`},
	}
	own := map[string]bool{"_session": true, "_ps": true, "_admit": true} // the runtime's own steps, not an answer to a person or a page
	for _, verb := range callable(t) {
		if own[verb] {
			continue
		}
		for _, args := range append([]string{smallest(t, verb)}, more[verb]...) {
			if _, err := schema.DecodeArgs(verb, json.RawMessage(args)); err != nil {
				continue // the verb has no such form
			}
			for _, device := range []string{"", g.own} {
				c := call(verb, device, args, nil)
				r := g.try(t, verb, c)
				for _, secret := range []string{hushed, hushedApp, hushedID, "a-" + hushedMCP} {
					if strings.Contains(r.out+r.errText, secret) {
						t.Errorf("%s %s on %q says %q: %.400q", verb, args, device, secret, r.out+r.errText)
					}
				}
			}
		}
	}
}

// The key and its sum are in no answer, no line of the core's log and no file the core writes, whatever the verb and whether the key
// opens the device or not; the one place that holds the sum is the device's word.
func TestTheKeyOfAPrivateDeviceIsWrittenNowhere(t *testing.T) {
	var log lockedBuffer
	g := privateBox(t, func(cfg *service.Config) {
		cfg.Log = slog.New(slog.NewTextHandler(&log, &slog.HandlerOptions{Level: slog.LevelDebug}))
	})
	word, err := private.Open(g.state).Word(hushed)
	if err != nil || word == nil {
		t.Fatalf("the word of %s: %v", hushed, err)
		return
	}
	otherSum := sha256.Sum256([]byte(otherKey))
	secrets := map[string]string{"the key": hushedKey, "its sum": word.Sum, "a wrong key": otherKey, "a wrong key's sum": hex.EncodeToString(otherSum[:])}
	holds := func(where, text string) {
		t.Helper()
		for name, secret := range secrets {
			if strings.Contains(text, secret) {
				t.Errorf("%s holds %s", where, name)
			}
		}
	}
	for _, verb := range callable(t) {
		for _, key := range []string{hushedKey, otherKey} {
			c := call(verb, hushed, smallest(t, verb), nil)
			c.DeviceKey = key
			r := g.try(t, verb, c)
			holds("the answer of "+verb, r.out+r.errText)
		}
	}
	bad := call("look", hushed, `{}`, nil) // what the wire refuses
	bad.DeviceKey = hushedKey + "\n"
	if raw, err := wire.Encode(bad); err == nil {
		t.Errorf("a key of two lines was encoded: %d bytes", len(raw))
	} else {
		holds("the wire's refusal", err.Error())
	}
	logged := strings.Join(log.lines(), "\n")
	holds("the core's log", logged)
	if logged == "" {
		t.Error("the core logged nothing: this test read the wrong log")
	}
	files := 0
	must(t, filepath.WalkDir(filepath.Dir(g.state), func(path string, d fs.DirEntry, err error) error {
		if err != nil || !d.Type().IsRegular() || path == filepath.Join(g.state, "private", "devices", hushed+".json") ||
			path == filepath.Join(g.state, "private", "devices", "a-"+hushedMCP+".json") {
			return nil //nolint:nilerr // a file another call took away
		}
		raw, err := os.ReadFile(path) //nolint:gosec // the test's own folder
		if err == nil {
			files++
			holds(path, string(raw))
		}
		return nil
	}))
	if files == 0 {
		t.Error("no file was read")
	}
}

// A step of the core that calls the front again (a flow's Home button) is a call of the same caller, so it carries the name of the
// key's file; the call record and the arguments never hold more than that name.
func TestAStepsOwnCallsFindTheKey(t *testing.T) {
	if keep := catalog().EnvKeep; !slices.Contains(keep, private.KeyEnv) {
		t.Fatalf("%s does not reach the core's steps: %v", private.KeyEnv, keep)
	}
}
