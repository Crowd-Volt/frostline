//go:build linux

package run

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"

	"golang.org/x/sys/unix"

	"frostline/codemode/runjson"
	"frostline/codemode/typecheck"
)

// test_run_types.py's TypeCheckHook, against the Go broker: what the run asks the type check and what it does with the answer.

// tyObject decodes a JSON object as the broker reads replies (numbers as json.Number).
func tyObject(t *testing.T, text string) runjson.Object {
	t.Helper()
	obj, ok := runjson.DecodeObject([]byte(text))
	if !ok {
		t.Fatalf("not a JSON object: %s", text)
	}
	return obj
}

// tyAsked is a type check that keeps every request it is asked and answers one fixed text.
type tyAsked struct {
	answer   string
	err      error
	requests []*typecheck.Request
	mu       sync.Mutex
}

func (a *tyAsked) check(_ context.Context, r *typecheck.Request) ([]byte, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	copied := *r
	a.requests = append(a.requests, &copied)
	return []byte(a.answer), a.err
}

func (a *tyAsked) asked() []*typecheck.Request {
	a.mu.Lock()
	defer a.mu.Unlock()
	return slices.Clone(a.requests)
}

// tyCheck runs the broker's check of script on device mine, with listed as the caller's device list; it answers the check's
// result, the request the check was asked and the inner calls made.
func tyCheck(t *testing.T, script string, listed runjson.Object, token runjson.Object) (refused, reply map[string]any, request *typecheck.Request, calls [][]string) {
	t.Helper()
	caller := &fakeCaller{reply: func([]string) jsonValue {
		if listed == nil {
			return runjson.Object{"ok": false}
		}
		return runjson.Clone(listed)
	}}
	asked := &tyAsked{answer: `{"reply": {}}`}
	env := &Env{Checked: NewChecked(asked.check)}
	refused, reply, _ = check(context.Background(), env, newTestBroker(t, caller, token), &Request{Script: script, Device: "mine"}, "js")
	requests := asked.asked()
	if len(requests) != 1 {
		t.Fatalf("the check was asked %d times", len(requests))
	}
	return refused, reply, requests[0], caller.made()
}

func TestTypesDevicesAreListedOnlyForAScriptThatNamesOne(t *testing.T) {
	refused, reply, request, calls := tyCheck(t, `d.tap("on")`, nil, nil)
	if refused != nil || reply == nil || len(reply) != 0 || len(calls) != 0 || request.Devices != nil {
		t.Fatalf("a script naming no device: refused %v reply %v calls %q devices %v", refused, reply, calls, request.Devices)
	}
	listed := tyObject(t, `{"ok": true, "devices": [{"device": "buyer"}, {"device": "warm", "internal": true}, {"device": null}]}`)
	_, _, request, calls = tyCheck(t, `d.on ("buyer").tap("x")`, listed, nil)
	if len(calls) != 1 || !slices.Equal(calls[0], []string{"--json", "device", "list"}) {
		t.Fatalf("calls %q, want one device list", calls)
	}
	if request.Devices == nil || !slices.Equal(*request.Devices, []string{"buyer"}) || request.Device != "mine" || request.Lang != "js" {
		t.Fatalf("request %+v", request)
	}
	_, _, request, _ = tyCheck(t, `d.on("buyer").look()`, tyObject(t, `{"ok": false, "error": "scope"}`), nil)
	if request.Devices != nil { // a list that cannot be read constrains nothing
		t.Fatalf("an unreadable list held the names to %q", *request.Devices)
	}
	for _, c := range []struct {
		script string
		asked  bool
	}{
		{`d.all(["buyer"]).look()`, true},
		{`d.all({devices: ["buyer"]})`, true},
		{"d?.all ()", true},
		{"await Promise.all([1]); fl.all(d.look()); list.all()", false},
	} {
		_, _, request, calls = tyCheck(t, c.script, listed, nil)
		if (request.Devices != nil) != c.asked || (len(calls) > 0) != c.asked {
			t.Errorf("%s: devices %v calls %q, want asked %v", c.script, request.Devices, calls, c.asked)
		}
	}
}

func TestTypesACheckThatCannotBeMadeNeverBlocksTheRun(t *testing.T) {
	for _, c := range []struct {
		err    error
		answer string
		reason string
	}{
		{answer: "not json", reason: "the broker could not ask: ValueError"},
		{answer: "[1]", reason: "the broker could not ask: ValueError"},
		{err: errors.New("load the catalog: broken"), reason: "the broker could not ask: load the catalog: broken"},
	} {
		asked := &tyAsked{answer: c.answer, err: c.err}
		b := newTestBroker(t, &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{} }}, nil)
		refused, reply, _ := check(context.Background(), &Env{Checked: NewChecked(asked.check)}, b, &Request{Script: "d.look()"}, "js")
		if refused != nil || reply["typecheck"] != "unavailable" || reply["typecheck_reason"] != c.reason {
			t.Errorf("%q %v: refused %v reply %v, want unavailable with %q", c.answer, c.err, refused, reply, c.reason)
		}
	}
}

// tyFront is an inner-call front that keeps every call and answers ok.
type tyFront struct {
	calls [][]string
	mu    sync.Mutex
}

func (f *tyFront) front(_ context.Context, argv, _ []string, _ []byte, stdout io.Writer) int {
	f.mu.Lock()
	f.calls = append(f.calls, slices.Clone(argv))
	f.mu.Unlock()
	_, _ = io.WriteString(stdout, `{"ok": true}`+"\n")
	return 0
}

func (f *tyFront) made() [][]string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slices.Clone(f.calls)
}

// tyRunEnv is a run's environment over a temporary state folder: one device up (a ceiling of two runs), no policy file (Code
// Mode on), no journal, and a worker that is never started (started counts the asks).
func tyRunEnv(t *testing.T, asked *tyAsked, started *int) (*Env, *tyFront) {
	t.Helper()
	state := t.TempDir()
	front := &tyFront{}
	return &Env{
		State: state, Policy: filepath.Join(state, "policy"), Exec: &Exec{Front: front.front}, Checked: NewChecked(asked.check),
		DevicesUp: func() int { return 1 },
		Take: func(context.Context, string) (*Worker, error) {
			*started++
			return nil, errors.New("no worker in this test")
		},
	}, front
}

func tyRequest() *Request {
	return &Request{Script: "d.tapp()", Lang: "js", Device: "mine", Timeout: 30, OutTokens: DefaultOutTokens}
}

// tySlotsFree says no lock of the run is still held: the device's and the account's first run slot.
func tySlotsFree(t *testing.T, state string) {
	t.Helper()
	for _, name := range []string{"run-dev-" + DeviceKey("mine") + ".lock", "run-slot-0.lock"} {
		fd := tryLock(filepath.Join(state, name))
		if fd < 0 {
			t.Fatalf("%s is still held after the run", name)
		}
		_ = unix.Close(fd)
	}
}

func TestTypesARefusedScriptRunsNothingAndGivesItsRunSlotBack(t *testing.T) {
	asked := &tyAsked{answer: `{"refused": {"error": "type", "message": "one", "next": "two", "typecheck": "refused",
		"diagnostics": [{"line": 1, "column": 3, "code": "TS2551", "message": "no tapp"}]}}`}
	started := 0
	env, front := tyRunEnv(t, asked, &started)
	result := Run(context.Background(), env, tyRequest())
	if result["ok"] != false || result["error"] != "type" || result["message"] != "one" || result["next"] != "two" {
		t.Fatalf("result %v", result)
	}
	if calls, _ := runjson.Int(result["calls"]); calls != 0 || started != 0 || len(front.made()) != 0 {
		t.Fatalf("a refused script ran: calls %v, worker asked %d times, inner calls %q", result["calls"], started, front.made())
	}
	diagnostics, _ := result["diagnostics"].([]any)
	if len(diagnostics) != 1 {
		t.Fatalf("diagnostics %v", result["diagnostics"])
	}
	if first, _ := runjson.Obj(diagnostics[0]); first["code"] != "TS2551" {
		t.Fatalf("diagnostics %v", result["diagnostics"])
	}
	tySlotsFree(t, env.State)
}

// SEC-2018 T2: the check runs under the run slot, so a burst starts no more checkers than it has runs.
func TestTypesARunTheCapRefusesStartsNoChecker(t *testing.T) {
	asked := &tyAsked{answer: `{"reply": {}}`}
	started := 0
	env, _ := tyRunEnv(t, asked, &started)
	for _, device := range []string{"x", "y"} {
		held, busy := Acquire(context.Background(), &Admission{State: env.State, Device: device, RunID: "r-" + device, DevicesUp: env.DevicesUp})
		if held == nil {
			t.Fatalf("holding %s: %+v", device, busy)
		}
		t.Cleanup(held.Release)
	}
	result := Run(context.Background(), env, tyRequest())
	if result["error"] != "busy" {
		t.Fatalf("result %v, want busy", result)
	}
	if len(asked.asked()) != 0 || started != 0 {
		t.Fatalf("a refused run asked the check %d times and the worker %d times", len(asked.asked()), started)
	}
}

func TestTypesACheckThatBreaksGivesTheRunSlotBack(t *testing.T) {
	started := 0
	env, _ := tyRunEnv(t, &tyAsked{}, &started)
	env.Checked = NewChecked(func(context.Context, *typecheck.Request) ([]byte, error) { panic("interrupted") })
	// the panic fails the run, never the process
	if result := Run(context.Background(), env, tyRequest()); result["error"] != "internal" || !strings.Contains(runjson.Text(result["message"]), "interrupted") {
		t.Fatalf("result %v", result)
	}
	tySlotsFree(t, env.State)
}

// SEC-2018 T3: the journal says why a run went unchecked, and how long the check this run made took (the reply does not).
func TestTypesTheJournalSaysWhyARunWentUnchecked(t *testing.T) {
	state := t.TempDir()
	env := &Env{State: state, Journal: true}
	b := newTestBroker(t, &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}, nil)
	typed := map[string]any{"typecheck": "unavailable", "typecheck_reason": "no Landlock"}
	result := finish(context.Background(), env, b, &finished{runID: "r-1", req: tyRequest(), typed: typed, outCap: DefaultOutTokens,
		maxCalls: MaxCalls, status: 1, stdout: []byte("Error: boom\n"), checkMS: map[string]any{"total": 52}})
	if result["typecheck"] != "unavailable" || result["typecheck_reason"] != "no Landlock" {
		t.Fatalf("result %v", result)
	}
	raw, err := os.ReadFile(JournalPath(state)) // #nosec G304 -- the test's own journal
	if err != nil {
		t.Fatal(err)
	}
	var rows []string
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		row := tyObject(t, line)
		if row["kind"] == "run" {
			rows = append(rows, runjson.Text(row["typecheck"])+"/"+runjson.Text(row["typecheck_reason"])+"/"+fmt.Sprint(row["typecheck_ms"]))
		}
	}
	if !slices.Equal(rows, []string{"unavailable/no Landlock/map[total:52]"}) || result["typecheck_ms"] != nil {
		t.Fatalf("journal run rows %q", rows)
	}
}

// SEC-2018 T1: d.device.list() shows a pinned token its own devices, and so does the check; no list is asked for.
func TestTypesAPinnedTokenIsCheckedAgainstItsPinAlone(t *testing.T) {
	listed := tyObject(t, `{"ok": true, "devices": [{"device": "buyer"}, {"device": "pdev"}]}`)
	id := `"name": "x", "hash": "` + strings.Repeat("0", 64) + `"`
	for _, c := range []struct {
		token string
		names []string
		lists int
	}{
		{`{"scopes": ["drive"], "devices": ["pdev"], ` + id + `}`, []string{"pdev"}, 0},
		{`{"scopes": ["drive"], "devices": [], ` + id + `}`, nil, 0},
		{`{"scopes": ["admin"], "devices": [], ` + id + `}`, []string{"buyer", "pdev"}, 1},
		{"", []string{"buyer", "pdev"}, 1},
	} {
		var token runjson.Object
		if c.token != "" {
			token = tyObject(t, c.token)
		}
		_, _, request, calls := tyCheck(t, `d.on("buyer").look()`, listed, token)
		var names []string
		if request.Devices != nil {
			names = *request.Devices
		}
		if !slices.Equal(names, c.names) || (request.Devices == nil) != (c.names == nil) || len(calls) != c.lists {
			t.Errorf("%s: devices %v (%q), %d lists; want %q, %d", c.token, request.Devices, names, len(calls), c.names, c.lists)
		}
	}
}

// SEC-2018 T1: search() declares DeviceName from the same names; a token pinned to nothing holds them to nothing and lists none
// (the pinned and the caller's cases are TestDeviceNamesPinnedTokenListsOnlyItsPin and TestDeviceNamesCallerListsLiveDevices).
func TestTypesATokenPinnedToNothingSearchesWithoutNames(t *testing.T) {
	caller := deviceListCaller()
	token := runjson.Object{"name": "x", "hash": strings.Repeat("0", 64), "scopes": []any{"drive"}, "devices": []any{}}
	reply := handled(t, newTestBroker(t, caller, token), `{"op": "search", "args": "on"}`)
	if reply["ok"] != true {
		t.Fatalf("search refused: %v", reply)
	}
	if types := onTypes(t, reply); strings.Contains(types, `"`) {
		t.Fatalf("a token pinned to nothing declared device names: %q", types)
	}
	if made := caller.made(); len(made) != 0 {
		t.Fatalf("a token pinned to nothing listed the caller's devices: %q", made)
	}
}

func TestTypesManyFindingsGiveWayToTheBudget(t *testing.T) {
	finding := map[string]any{"line": 1, "column": 1, "code": "TS2339", "message": strings.Repeat("x", 400)}
	repeat := func(n int) []any {
		out := make([]any, n)
		for i := range out {
			out[i] = finding
		}
		return out
	}
	capped := CapResult(runjson.Object{"ok": false, "diagnostics": repeat(20), "warnings": repeat(10), "stdout": "kept"}, 700)
	diagnostics, _ := capped["diagnostics"].([]any)
	warnings, _ := capped["warnings"].([]any)
	if len(diagnostics) != 1 || warnings == nil || len(warnings) != 0 {
		t.Fatalf("diagnostics %d warnings %v", len(diagnostics), capped["warnings"])
	}
	if size := runjson.Size(capped); size > 700 {
		t.Fatalf("capped result is %d bytes", size)
	}
}

// The journal gets a check's stages only from the run that made the check: a cached answer's stages are another run's.
func TestTypesStagesComeOnlyFromAFreshCheck(t *testing.T) {
	asked := &tyAsked{answer: `{"reply": {}, "stages_ms": {"compiler": 41.5, "total": 52}}`}
	env := &Env{Checked: NewChecked(asked.check)}
	b := newTestBroker(t, &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{} }}, nil)
	_, reply, stages := check(context.Background(), env, b, &Request{Script: "d.look()"}, "js")
	if fmt.Sprintf("%v %v", stages["compiler"], stages["total"]) != "41.5 52" || reply == nil || reply["stages_ms"] != nil {
		t.Fatalf("a fresh check: stages %v reply %v", stages, reply)
	}
	if _, _, stages = check(context.Background(), env, b, &Request{Script: "d.look()"}, "js"); stages != nil {
		t.Errorf("a cached answer gave stages %v", stages)
	}
}
