package each

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/domain/nextstep"
)

func sample() Request {
	return Request{Devices: []string{"a", "b"}, Source: "(d, args) => args.n + 1", Args: `{"n":1}`, TimeoutS: 60, CallsEach: 10}
}

// A request is refused as a whole when its devices, callback, args, lends or timeout are not what fl.each takes; a timeout option
// only ever shortens what the parent run has left.
func TestARequestIsCheckedBeforeAnythingRuns(t *testing.T) {
	t.Parallel()
	bad := map[string]func(*Request){
		"no devices":         func(r *Request) { r.Devices = nil },
		"17 devices":         func(r *Request) { r.Devices = strings.Split(strings.Repeat("x,", 16)+"x", ",") },
		"a device twice":     func(r *Request) { r.Devices = []string{"a", "a"} },
		"a bad device name":  func(r *Request) { r.Devices = []string{"a/b"} },
		"no source":          func(r *Request) { r.Source = " " },
		"a built-in":         func(r *Request) { r.Source = "function push() { [native code] }" },
		"args not JSON":      func(r *Request) { r.Args = "{n:1}" },
		"args over 64 KiB":   func(r *Request) { r.Args = `"` + strings.Repeat("x", MaxJSON) + `"` },
		"no time left":       func(r *Request) { r.TimeoutS = 0 },
		"a lend elsewhere":   func(r *Request) { r.Lent, r.Nonce = []string{"c"}, strings.Repeat("a", 20) },
		"a lend, no nonce":   func(r *Request) { r.Lent = []string{"a"} },
		"a timeout too long": func(r *Request) { r.Timeout = json.RawMessage(`601`) },
		"a timeout too short": func(r *Request) {
			r.Timeout = json.RawMessage(`0.1`)
		},
	}
	for name, change := range bad {
		req := sample()
		change(&req)
		var usage Usage
		if err := req.Check(); !errors.As(err, &usage) {
			t.Errorf("%s: %v, want a usage refusal", name, err)
		}
	}
	req := sample()
	req.Timeout, req.Lent, req.Nonce = json.RawMessage(`20`), []string{"b"}, "0123456789abcdef0123"
	if err := req.Check(); err != nil || req.TimeoutS != 20 {
		t.Fatalf("a good request: %v, timeout %v", err, req.TimeoutS)
	}
	req.Timeout, req.TimeoutS = json.RawMessage(`300`), 30
	if err := req.Check(); err != nil || req.TimeoutS != 30 {
		t.Fatalf("a timeout past the run's own end: %v, timeout %v", err, req.TimeoutS)
	}
}

// The child's script is the callback's own source on its first line, called with that run's d and the args, and its value
// returned as one JSON line under fl.each.
func TestTheChildsScriptCallsTheCallbackWithItsDeviceAndArgs(t *testing.T) {
	t.Parallel()
	got := Script("(d, args) => {\n  return args.n;\n}", `{"n":2}`)
	want := "const __flEach = ((d, args) => {\n  return args.n;\n}\n);\nreturn JSON.stringify({\"fl.each\": (await __flEach(d, {\"n\":2})) ?? null});"
	if got != want {
		t.Fatalf("script\n%s\nwant\n%s", got, want)
	}
}

type spawned struct {
	children map[string]*Child
	answers  map[string]string
	errs     map[string]error
	mu       sync.Mutex
}

func (s *spawned) spawn(_ context.Context, child *Child) ([]byte, error) {
	device := child.Argv[1]
	s.mu.Lock()
	defer s.mu.Unlock()
	s.children[device] = child
	return []byte(s.answers[device]), s.errs[device]
}

func reply(fields map[string]any) string {
	out, _ := json.Marshal(fields)
	return "frostline: a warning on stdout first\n" + string(out) + "\n"
}

// Each starts one child per device at once and answers one row per device in the request's order: a value where the child's run
// succeeded (its own console lines kept beside it), the child's failure where it did not (a ReferenceError says to pass values in
// args), and a row of its own for a child that gave no answer. The children's calls add up, their images carry their device, and
// only a lent device's child gets the lend nonce.
func TestEachRunsOneChildPerDeviceAndAnswersOneRowEach(t *testing.T) {
	t.Parallel()
	s := &spawned{children: map[string]*Child{}, errs: map[string]error{"gone": errors.New("signal: killed")}, answers: map[string]string{
		"a": reply(map[string]any{"ok": true, "calls": 3, "wall_ms": 812.5, "stdout": "hello from a\n{\"fl.each\": {\"n\": 2}}\n",
			"_images": []any{map[string]any{"type": "image", "data": "UE5H", "mimeType": "image/png"}}}),
		"b": reply(map[string]any{"ok": false, "calls": 1, "error": "script-error", "message": "ReferenceError: total is not defined at <run>:2",
			"stdout": "partial"}),
		"c": reply(map[string]any{"ok": false, "calls": 2, "error": "timeout", "message": "script ran past its 10 s limit",
			"next": "frostline --device c status", "hint": "or give it more time: {timeout: 60}", "or": []any{"frostline --device c look"}}),
	}}
	req := Request{Devices: []string{"a", "b", "c", "gone"}, Source: "(d) => 1", Args: "null", TimeoutS: 11, CallsEach: 7,
		Lent: []string{"b"}, Nonce: "0123456789abcdef0123"}
	got := Each(t.Context(), &req, s.spawn)
	if got.OK || !slices.Equal(got.Failed, []string{"b", "c", "gone"}) || got.Calls != 6 {
		t.Fatalf("result: ok %v failed %v calls %d", got.OK, got.Failed, got.Calls)
	}
	order := []string{}
	for _, row := range got.Devices {
		order = append(order, row.Device)
	}
	if !slices.Equal(order, req.Devices) {
		t.Fatalf("rows in order %v", order)
	}
	if a := got.Devices[0]; !a.OK || string(a.Value) != `{"n": 2}` || a.Stdout != "hello from a" || a.Calls != 3 || a.MS != 812.5 {
		t.Errorf("a's row %+v", a)
	}
	if b := got.Devices[1]; b.Error != "script-error" || !strings.Contains(b.Message, "pass outer values in args") || b.Stdout != "partial" {
		t.Errorf("b's row %+v", b)
	}
	if c := got.Devices[2]; c.Error != "timeout" ||
		!reflect.DeepEqual(c.Said, nextstep.Said{Next: "frostline --device c status", Hint: "or give it more time: {timeout: 60}", Or: []string{"frostline --device c look"}}) {
		t.Errorf("c's row %+v", c)
	}
	if gone := got.Devices[3]; gone.Error != "each-failed" || !strings.Contains(gone.Message, "killed") {
		t.Errorf("a child that gave no answer: %+v", gone)
	}
	if len(got.Images) != 1 || got.Images[0] != (Image{Device: "a", Data: "UE5H"}) {
		t.Errorf("images %v", got.Images)
	}
	for device, child := range s.children {
		want := []string{"--device", device, "run", "-", "--lang", "js", "--timeout", "10.000", "--mcp-images"}
		if !slices.Equal(child.Argv, want) || child.Timeout != 10*time.Second || string(child.Stdin) != Script("(d) => 1", "null") {
			t.Errorf("%s's child: %q %v", device, child.Argv, child.Timeout)
		}
		lent := slices.Contains(child.Env, LentEnv+"=0123456789abcdef0123")
		if lent != (device == "b") || !slices.Contains(child.Env, ChildEnv+"=1") || !slices.Contains(child.Env, CallsEnv+"=7") {
			t.Errorf("%s's child environment %q", device, child.Env)
		}
	}
}

// The children of a saved check are parts of it, and say so by its name; those of a free script name none.
func TestTheChildrenOfASavedCheckNameIt(t *testing.T) {
	t.Parallel()
	for _, check := range []string{"", "sign-in.ts"} {
		s := &spawned{children: map[string]*Child{}, answers: map[string]string{"a": reply(map[string]any{"ok": true})}}
		Each(t.Context(), &Request{Devices: []string{"a"}, Source: "d => 1", Args: "null", TimeoutS: 60, CallsEach: 1, Saved: check}, s.spawn)
		child := s.children["a"]
		if child == nil || slices.Contains(child.Argv, "--source="+check) != (check != "") {
			t.Errorf("check %q: %+v", check, child)
		}
	}
}

// Where the check has started the app before fl.each, a child's starts are later ones: it is not told of the check. Where a child was the
// first to start it, the parent hears of it.
func TestAChildGoesOnWhereItsCheckHasBegun(t *testing.T) {
	t.Parallel()
	s := &spawned{children: map[string]*Child{}, answers: map[string]string{
		"a": reply(map[string]any{"ok": true}), "b": reply(map[string]any{"ok": false, "error": "timeout", "check_begun": true}), "c": reply(map[string]any{"ok": true}),
	}}
	got := Each(t.Context(), &Request{Devices: []string{"a", "b", "c"}, Begun: []string{"a"}, Source: "d => 1", Args: "null", TimeoutS: 60, CallsEach: 1, Saved: "sign-in.ts"}, s.spawn)
	for device, named := range map[string]bool{"a": false, "b": true, "c": true} {
		child := s.children[device]
		if child == nil || slices.Contains(child.Argv, "--source=sign-in.ts") != named {
			t.Errorf("%s: %+v", device, child)
		}
	}
	if !slices.Equal(got.Begun, []string{"b"}) {
		t.Errorf("begun %q", got.Begun)
	}
}

// A child whose run gave no value (its output was cut) or a value over 64 KiB is a failed row, not a value.
func TestAValueThatDidNotComeBackWholeIsAFailedRow(t *testing.T) {
	t.Parallel()
	big := `{"fl.each": "` + strings.Repeat("x", MaxJSON) + `"}`
	s := &spawned{children: map[string]*Child{}, answers: map[string]string{
		"a": reply(map[string]any{"ok": true, "stdout": "{\"fl.each\": tru", "truncated": true}),
		"b": reply(map[string]any{"ok": true, "stdout": big}),
	}}
	got := Each(t.Context(), &Request{Devices: []string{"a", "b"}, Source: "d => 1", Args: "null", TimeoutS: 60, CallsEach: 1}, s.spawn)
	if got.Devices[0].Error != "each-failed" || got.Devices[1].Error != "budget" {
		t.Fatalf("rows %v", got.Devices)
	}
}

// With no calls or too little time left, no child starts: each device's row says why.
func TestNothingStartsWithoutCallsOrTimeLeft(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		code      string
		timeout   float64
		callsEach int
	}{{"call-limit", 60, 0}, {"timeout", 1.2, 5}} {
		s := &spawned{children: map[string]*Child{}}
		got := Each(t.Context(), &Request{Devices: []string{"a"}, Source: "d => 1", Args: "null", TimeoutS: tc.timeout, CallsEach: tc.callsEach}, s.spawn)
		if len(s.children) != 0 || got.OK || got.Devices[0].Error != tc.code {
			t.Errorf("%s: children %v rows %v", tc.code, s.children, got.Devices)
		}
	}
}

// The CLI's `run FILE --device a --device b` runs the caller's own words on each device, each row that device's run reply.
func TestFanRunsTheCallersRunOnEachDevice(t *testing.T) {
	t.Parallel()
	s := &spawned{children: map[string]*Child{}, answers: map[string]string{
		"a": reply(map[string]any{"ok": true, "calls": 2, "stdout": "1\n", "_images": []any{}}),
		"b": reply(map[string]any{"ok": false, "calls": 1, "error": "busy", "message": "device b is busy"}),
	}}
	got := Fan(t.Context(), []string{"a", "b"}, []string{"run", "check.js", "--timeout", "30"}, s.spawn)
	if got.OK || !slices.Equal(got.Failed, []string{"b"}) || got.Calls != 3 || got.Devices[0].Stdout != "1\n" || got.Devices[1].Message != "device b is busy" {
		t.Fatalf("result %+v", got)
	}
	if b := s.children["b"]; b == nil || !slices.Equal(b.Argv, []string{"--device", "b", "run", "check.js", "--timeout", "30"}) ||
		!slices.Contains(b.Env, ChildEnv+"=1") {
		t.Errorf("b's child %+v", b)
	}
}

// Exec runs the front as a child with the caller's environment, fl.each's own names replaced by the child's, the script on stdin,
// and answers the child's reply even when the run failed and exited non-zero.
func TestExecRunsTheFrontWithTheChildsWordsAndEnvironment(t *testing.T) {
	t.Parallel()
	front := filepath.Join(t.TempDir(), "front")
	script := "#!/bin/sh\necho \"$@|$FROSTLINE_SESSION|$" + CallsEnv + "|$" + LentEnv + "\"\ncat\nexit 1\n"
	if err := os.WriteFile(front, []byte(script), 0o700); err != nil { //nolint:gosec // the fake front must be executable
		t.Fatal(err)
	}
	spawn := Exec(front, []string{"PATH=/usr/bin:/bin", "FROSTLINE_SESSION=sx1", CallsEnv + "=999", LentEnv + "=stale"}, time.Second)
	out, err := spawn(t.Context(), &Child{Argv: []string{"--device", "a", "run", "-"}, Stdin: []byte("{\"ok\":false}"),
		Env: []string{CallsEnv + "=4"}, Timeout: 5 * time.Second})
	if err != nil || string(out) != "--device a run -|sx1|4|\n{\"ok\":false}" {
		t.Fatalf("Exec = %q, %v", out, err)
	}
}

// The front's words: `frostline run ... --device a --device b` names its devices anywhere before `--`, in either spelling, and the
// rest are each device's run; one device, or another verb, is not this package's.
func TestTheFrontFansOutOnlyARunOnSeveralDevices(t *testing.T) {
	t.Parallel()
	rest, devices := takeDevices([]string{"--device", "a", "run", "check.js", "--device=b", "--json", "--", "--device", "c"})
	if !slices.Equal(devices, []string{"a", "b"}) || !slices.Equal(rest, []string{"run", "check.js", "--json", "--", "--device", "c"}) {
		t.Fatalf("takeDevices = %q, %q", rest, devices)
	}
	none := func(string) string { return "" }
	for _, argv := range [][]string{{"--device", "a", "run", "x.js"}, {"--device", "a", "--device", "b", "look"}, {"run", "x.js", "--device"}} {
		if _, handled := Front(t.Context(), argv, strings.NewReader(""), &strings.Builder{}, false, none); handled {
			t.Errorf("%q was taken as a fan-out", argv)
		}
	}
	var out strings.Builder
	code, handled := Front(t.Context(), []string{"--device", "a", "--device", "a", "run", "x.js", "--json"}, strings.NewReader(""), &out, false, none)
	if !handled || code != 2 || !strings.Contains(out.String(), `"error":"usage"`) {
		t.Fatalf("a device named twice: %d %v %s", code, handled, out.String())
	}
}

// A key that is not exactly one of the request's names is refused, also one encoding/json would fold onto a field (`timeout_ſ`
// sets TimeoutS, `CALLS_EACH` sets CallsEach): a script never sets its children's budgets (REVIEW-2110 F1).
func TestARequestKeyMustBeExactlyAFieldName(t *testing.T) {
	t.Parallel()
	base := `{"devices":["a","b"],"source":"d => 1","args":"null","timeout":null,"lent":[],"nonce":"","timeout_s":30,"calls_each":3`
	if req, err := decode([]byte(base + `}`)); err != nil || req.TimeoutS != 30 || req.CallsEach != 3 {
		t.Fatalf("exact keys: %+v %v", req, err)
	}
	for _, extra := range []string{`"timeout_ſ":5000`, `"callſ_each":99999`, `"deviceſ":["c"]`, `"TIMEOUT_S":5000`, `"Calls_Each":9`, `"bogus":1`} {
		if req, err := decode([]byte(base + "," + extra + `}`)); err == nil {
			t.Errorf("%s: decoded %+v", extra, req)
		}
	}
	tags := []string{}
	for i := range reflect.TypeFor[Request]().NumField() {
		tags = append(tags, strings.Split(reflect.TypeFor[Request]().Field(i).Tag.Get("json"), ",")[0])
	}
	slices.Sort(tags)
	if keys := slices.Sorted(slices.Values(requestKeys)); !slices.Equal(keys, tags) {
		t.Errorf("requestKeys %v, Request's names %v", keys, tags)
	}
}

// The broker's request is read whole and checked before any child starts: anything else is a usage refusal, exit 2.
func TestTheBrokersRequestIsCheckedFirst(t *testing.T) {
	t.Parallel()
	for _, body := range []string{"not json", "[]", "null", `{"devices":["a"],"source":"d => 1","args":"null","timeout_s":10,"calls_each":5,"timeout_ſ":500}`, `{"devices":[],"source":"d => 1","args":"null","timeout_s":10,"calls_each":5}`,
		`{"devices":["a"]` + strings.Repeat(" ", requestMax) + `}`} {
		var out strings.Builder
		code, handled := Front(t.Context(), []string{Command}, strings.NewReader(body), &out, false, func(string) string { return "" })
		var refused refusal
		if !handled || code != 2 || json.Unmarshal([]byte(out.String()), &refused) != nil || refused.Error != "usage" {
			t.Errorf("request %.40q: %d %v %s", body, code, handled, out.String())
		}
	}
}
