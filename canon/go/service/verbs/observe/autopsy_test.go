package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// fakeAutopsy is the kit's analysis: it records what it was asked and answers a fixed object.
type fakeAutopsy struct {
	asked  []ports.AutopsyRequest
	answer ports.AutopsyAnswer
}

func (f *fakeAutopsy) Analyze(_ context.Context, req *ports.AutopsyRequest) (ports.AutopsyAnswer, error) {
	f.asked = append(f.asked, *req)
	return f.answer, nil
}

const autopsyResult = `{"ok":true,"cmd":"autopsy","schema_version":1,"run":{"name":"r-live"},"verdict":{"kind":"abort","summary":"it aborted"}}`

func serveAutopsy(t *testing.T, host ports.LogHost, w *oracleWorld, engine *fakeAutopsy, args string, principal principal.Principal, team bool, output wire.OutputMode) (map[string]json.RawMessage, string) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, "autopsy")([]byte(args))
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	call := &service.Request{
		Caller: service.Caller{Principal: principal, Team: team},
		Verb:   "autopsy",
		Args:   decoded,
		Stdout: &out,
		Stderr: io.Discard,
		Reply:  wire.ReplyText,
		Output: output,
		Commit: func() error { return nil },
	}
	clock := Clock{Now: func() time.Time { return time.Unix(1_700_000_000, 0) }}
	verbs := &Verbs{Logs: host, Facts: worldFacts{owners: w.Owners}, Clock: clock}
	if engine != nil {
		verbs.Autopsy = engine
	}
	_, _ = verbs.handler("autopsy")(t.Context(), call)
	var body map[string]json.RawMessage
	_ = json.Unmarshal(bytes.TrimSpace(out.Bytes()), &body)
	return body, out.String()
}

func TestAutopsyAsksTheKitAboutTheRunTheCoreResolved(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult), Human: []string{"Autopsy r-live [abort / app]: it aborted"}}}
	body, _ := serveAutopsy(t, openWorld(w), w, engine, `{"run":"r-live"}`, principal.Principal{Role: principal.RoleService}, false, wire.OutputJSON)
	if string(body["ok"]) != "true" || string(body["cmd"]) != `"autopsy"` || len(engine.asked) != 1 {
		t.Fatalf("answer %v, asked %d", body, len(engine.asked))
	}
	got := engine.asked[0]
	if !strings.HasSuffix(got.RunDir, "/runs/r-live") || got.Runs != got.State+"/runs" || got.Device != "solo" || got.Human {
		t.Errorf("asked %+v", got)
	}
	if got.ForwardDir != "" {
		t.Errorf("a named run asked for the forwards: %q", got.ForwardDir)
	}
	// the answer keeps the engine's key order
	if _, text := serveAutopsy(t, openWorld(w), w, engine, `{"run":"r-live"}`, principal.Principal{Role: principal.RoleService}, false, wire.OutputJSON); !strings.HasPrefix(text, `{"ok":true,"cmd":"autopsy","schema_version":1,"run":`) {
		t.Errorf("answer %s", text)
	}
}

func TestAutopsyWithoutARunNamesTheDevicesForwardsAndPrintsTheReadableLines(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult), Human: []string{"Autopsy r-live [abort / app]: it aborted", "  next: x"}}}
	_, text := serveAutopsy(t, openWorld(w), w, engine, `{}`, principal.Principal{Role: principal.RoleService}, false, wire.OutputHuman)
	got := engine.asked[0]
	if !strings.HasSuffix(got.ForwardDir, "/frostline-agent/forward") || !got.Human {
		t.Errorf("asked %+v", got)
	}
	if text != "Autopsy r-live [abort / app]: it aborted\n  next: x\n" {
		t.Errorf("human text %q", text)
	}
}

func TestAutopsyRefusesWhatTheEngineRefusesAndNeverTrustsAMissingTool(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	for _, c := range []struct{ error, kind string }{{"permission", "permission"}, {"not-found", "not-found"}, {"what", "device-failed"}} {
		engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Error: c.error, Message: "no"}}
		body, _ := serveAutopsy(t, openWorld(w), w, engine, `{"run":"r-live"}`, principal.Principal{Role: principal.RoleService}, false, wire.OutputJSON)
		var kind string
		_ = json.Unmarshal(body["error"], &kind)
		if string(body["ok"]) != "false" || kind != c.kind || string(body["next"]) == "" {
			t.Errorf("engine said %q: %v", c.error, body)
		}
	}
	if body, _ := serveAutopsy(t, openWorld(w), w, nil, `{"run":"r-live"}`, principal.Principal{Role: principal.RoleService}, false, wire.OutputJSON); string(body["error"]) != `"device-failed"` {
		t.Errorf("without a tool: %v", body)
	}
}

// A member of a team box reads only runs they own: another member's run answers as one that is not there, and the tool is never
// asked about it.
func TestAutopsyKeepsToTheCallersOwnRuns(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	w.Owners["r-live"] = "alice"
	bob := principal.Principal{Role: principal.RoleMember, Account: "bob"}
	for _, args := range []string{`{"run":"r-live"}`, `{}`, `{"run":"last"}`} {
		engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}
		body, _ := serveAutopsy(t, openWorld(w), w, engine, args, bob, true, wire.OutputJSON)
		var kind string
		_ = json.Unmarshal(body["error"], &kind)
		if len(engine.asked) != 0 || kind != "not-found" {
			t.Errorf("bob asked %s: the tool was asked %d times, answer %v", args, len(engine.asked), body)
		}
	}
	engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}
	alice := principal.Principal{Role: principal.RoleMember, Account: "alice"}
	if body, _ := serveAutopsy(t, openWorld(w), w, engine, `{"run":"r-live"}`, alice, true, wire.OutputJSON); string(body["ok"]) != "true" || len(engine.asked) != 1 {
		t.Errorf("the owner is refused: %v", body)
	}
}

// A path is no run: only a folder directly in the box's runs folder is read, so the tool is never pointed outside it.
func TestAutopsyReadsNoPathOutsideTheRunsFolder(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	for _, arg := range []string{"/etc", "../outside", "/var/lib/frostline/runs/../x", "r-live/sub", "."} {
		engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}
		body, _ := serveAutopsy(t, openWorld(w), w, engine, `{"run":`+string(autopsyJSON(t, arg))+`}`, principal.Principal{Role: principal.RoleService}, false, wire.OutputJSON)
		var kind string
		_ = json.Unmarshal(body["error"], &kind)
		if len(engine.asked) != 0 || kind != "not-found" {
			t.Errorf("--run %q reached the tool (%d asks): %v", arg, len(engine.asked), body)
		}
	}
}

func autopsyJSON(t *testing.T, v any) []byte {
	t.Helper()
	raw, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

// Under "last", a device whose own run is another member's gives the caller their newest run: that run is read with neither the
// other session's evidence nor its forwards.
func TestAutopsyOfAnotherRunCarriesNoSessionOrForwards(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}
	serveAutopsy(t, openWorld(w), w, engine, `{"run":"r-live"}`, principal.Principal{Role: principal.RoleService}, false, wire.OutputJSON)
	got := engine.asked[0]
	if got.ForwardDir != "" {
		t.Errorf("a named run asked for forwards: %+v", got)
	}
}
