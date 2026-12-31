//go:build linux

package run

import (
	"context"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

type opened struct {
	device, folder string
	words          []string
}

func projectBroker(t *testing.T, token, answer runjson.Object) (*Broker, *fakeCaller, *[]opened) {
	t.Helper()
	calls := &[]opened{}
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true, "cmd": "device list", "devices": []any{}} }}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-project", Device: "mine", Token: token,
		Project: func(_ context.Context, device, folder string, words, _ []string) runjson.Object {
			*calls = append(*calls, opened{device, folder, words})
			return answer
		}})
	if err != nil {
		t.Fatal(err)
	}
	return b, caller, calls
}

// d.up({project: DIR}) opens the project on the script's phone and answers what a script needs of it.
func TestAScriptOpensAProject(t *testing.T) {
	b, caller, calls := projectBroker(t, nil, runjson.Object{"ok": true, "device": "mine", "state": "ready", "metro_url": "http://10.0.2.2:8081", "keeper_pid": 7, "forwards": []any{}})
	got := handled(t, b, `{"op": "device", "args": {"path": "up", "options": {"project": "film/postcards", "port": 8090, "minutes": 5}}}`)
	if !runjson.Truthy(got["ok"]) || got["device"] != "mine" || got["metro_url"] != "http://10.0.2.2:8081" || got["keeper_pid"] != nil {
		t.Errorf("reply %s", runjson.Encode(got))
	}
	if len(*calls) != 1 || (*calls)[0].device != "mine" || (*calls)[0].folder != "film/postcards" || !slices.Equal((*calls)[0].words, []string{"--port", "8090", "--minutes", "5"}) {
		t.Errorf("opened %+v", *calls)
	}
	if len(caller.calls) != 0 {
		t.Errorf("inner calls %v", caller.calls)
	}
	if last := b.trace[len(b.trace)-1]; last["verb"] != "up" || last["target"] != "postcards" || last["ok"] != true {
		t.Errorf("trace %v", last)
	}
}

// Why a project did not open is said in the command's own words.
func TestAProjectThatDoesNotOpenSaysWhy(t *testing.T) {
	b, _, _ := projectBroker(t, nil, runjson.Object{"ok": false, "error": "unsupported", "message": "its Metro does not run", "next": "frostline rn up", "hint": "in a shell in the project"})
	got := handled(t, b, `{"op": "device", "args": {"path": "up", "options": {"project": "."}}}`)
	if got["error"] != "unsupported" || got["message"] != "its Metro does not run" || got["next"] != "frostline rn up" || got["hint"] != "in a shell in the project" {
		t.Errorf("reply %s", runjson.Encode(got))
	}
}

// A project that is not open at the end of the run's time does not hold the run.
func TestTheRunsEndEndsAProject(t *testing.T) {
	b, _, _ := projectBroker(t, nil, nil)
	b.opts.Deadline = time.Now().Add(300 * time.Millisecond)
	b.opts.Project = func(ctx context.Context, _, _ string, _, _ []string) runjson.Object {
		select {
		case <-ctx.Done():
		case <-time.After(20 * time.Second):
			t.Error("nobody ended it")
		}
		return runjson.Object{"ok": true}
	}
	if got := handled(t, b, `{"op": "device", "args": {"path": "up", "options": {"project": "."}}}`); got["error"] != "timeout" {
		t.Errorf("reply %s", runjson.Encode(got))
	}
}

// A delegated run, and one whose caller gave no way, open none; words that a project does not take, or that look like an option, reach nobody.
func TestWhoAndWhatOpensNoProject(t *testing.T) {
	scoped := runjson.Object{"scopes": []any{"drive"}, "devices": []any{"mine"}, "name": "ci", "hash": strings.Repeat("5", 64)}
	for name, c := range map[string]struct {
		token   runjson.Object
		options string
		kind    string
		none    bool
	}{
		"a token":             {token: scoped, options: `{"project": "."}`, kind: "permission"},
		"a caller without":    {none: true, options: `{"project": "."}`, kind: "permission"},
		"a launch option":     {options: `{"project": ".", "from": "x"}`, kind: "usage"},
		"an option for a app": {options: `{"project": ".", "app": "--attach"}`, kind: "usage"},
	} {
		b, caller, calls := projectBroker(t, c.token, runjson.Object{"ok": true})
		if c.none {
			b.opts.Project = nil
		}
		got := handled(t, b, `{"op": "device", "args": {"path": "up", "options": `+c.options+`}}`)
		if got["error"] != c.kind || len(*calls) != 0 || len(caller.calls) != 0 {
			t.Errorf("%s: %s, opened %v, calls %v", name, runjson.Encode(got), *calls, caller.calls)
		}
	}
}
