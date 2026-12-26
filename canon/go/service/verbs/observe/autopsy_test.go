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
	"frostline/domain/model"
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

func serveAutopsy(t *testing.T, host ports.LogHost, engine *fakeAutopsy, args string, output wire.OutputMode) (map[string]json.RawMessage, string) {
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
		Caller: service.Caller{},
		Verb:   "autopsy",
		Args:   decoded,
		Stdout: &out,
		Stderr: io.Discard,
		Reply:  wire.ReplyText,
		Output: output,
		Commit: func() error { return nil },
	}
	clock := Clock{Now: func() time.Time { return time.Unix(1_700_000_000, 0) }}
	verbs := &Verbs{Logs: host, Clock: clock}
	if engine != nil {
		verbs.Autopsy = engine
	}
	return serveAutopsyCall(t, verbs, call, &out)
}

func serveAutopsyCall(t *testing.T, verbs *Verbs, call *service.Request, out *bytes.Buffer) (map[string]json.RawMessage, string) {
	t.Helper()
	_, _ = verbs.handler("autopsy")(t.Context(), call)
	var body map[string]json.RawMessage
	_ = json.Unmarshal(bytes.TrimSpace(out.Bytes()), &body)
	return body, out.String()
}

// serveAutopsyWith serves autopsy JSON as the caller the oracle's worlds own runs for.
func serveAutopsyWith(t *testing.T, verbs *Verbs, args string) map[string]json.RawMessage {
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
	call := &service.Request{Caller: service.Caller{}, Verb: "autopsy", Args: decoded, Stdout: &out, Stderr: io.Discard,
		Reply: wire.ReplyText, Output: wire.OutputJSON, Commit: func() error { return nil }}
	body, _ := serveAutopsyCall(t, verbs, call, &out)
	return body
}

func TestAutopsyAsksTheKitAboutTheRunTheCoreResolved(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult), Human: []string{"Autopsy r-live [abort / app]: it aborted"}}}
	body, _ := serveAutopsy(t, openWorld(w), engine, `{"run":"r-live"}`, wire.OutputJSON)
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
	if _, text := serveAutopsy(t, openWorld(w), engine, `{"run":"r-live"}`, wire.OutputJSON); !strings.HasPrefix(text, `{"ok":true,"cmd":"autopsy","schema_version":1,"verdict":`) {
		t.Errorf("answer %s", text)
	}
}

func TestAutopsyWithoutARunNamesTheDevicesForwardsAndPrintsTheReadableLines(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult), Human: []string{"Autopsy r-live [abort / app]: it aborted", "  next: x"}}}
	_, text := serveAutopsy(t, openWorld(w), engine, `{}`, wire.OutputHuman)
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
		body, _ := serveAutopsy(t, openWorld(w), engine, `{"run":"r-live"}`, wire.OutputJSON)
		var kind string
		_ = json.Unmarshal(body["error"], &kind)
		if string(body["ok"]) != "false" || kind != c.kind || string(body["next"]) == "" {
			t.Errorf("engine said %q: %v", c.error, body)
		}
	}
	if body, _ := serveAutopsy(t, openWorld(w), nil, `{"run":"r-live"}`, wire.OutputJSON); string(body["error"]) != `"device-failed"` {
		t.Errorf("without a tool: %v", body)
	}
}

// A path is no run: only a folder directly in the box's runs folder is read, so the tool is never pointed outside it.
func TestAutopsyReadsNoPathOutsideTheRunsFolder(t *testing.T) {
	t.Parallel()
	w := reportWorld()
	for _, arg := range []string{"/etc", "../outside", "/var/lib/frostline/runs/../x", "r-live/sub", "."} {
		engine := &fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}
		body, _ := serveAutopsy(t, openWorld(w), engine, `{"run":`+string(autopsyJSON(t, arg))+`}`, wire.OutputJSON)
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
	serveAutopsy(t, openWorld(w), engine, `{"run":"r-live"}`, wire.OutputJSON)
	got := engine.asked[0]
	if got.ForwardDir != "" {
		t.Errorf("a named run asked for forwards: %+v", got)
	}
}

// appLogEngine reads the app log it is handed while it answers, as the kit's engine does.
type appLogEngine struct {
	text string
	fakeAutopsy
}

func (e *appLogEngine) Analyze(ctx context.Context, req *ports.AutopsyRequest) (ports.AutopsyAnswer, error) {
	if req.AppLog != nil {
		buf := make([]byte, req.AppLog.Size())
		n, _ := req.AppLog.ReadAt(buf, 0)
		e.text = string(buf[:n])
	}
	return e.fakeAutopsy.Analyze(ctx, req)
}

// closingHost hands out logs that say whether they were closed.
type closingHost struct {
	*worldHost
	opened []*closedLog
}

type closedLog struct {
	ports.LogFile
	closed bool
}

func (l *closedLog) Close() error { l.closed = true; return l.LogFile.Close() }

func (h *closingHost) Open(ctx context.Context, dir model.GuestPath, name string) (ports.LogFile, error) {
	log, err := h.worldHost.Open(ctx, dir, name)
	if err != nil {
		return nil, err
	}
	l := &closedLog{LogFile: log}
	h.opened = append(h.opened, l)
	return l, nil
}

// An ended run is read with the app log of its recorded launch, pinned through the host's guest door (Open), never a path the
// engine opens; the run's own copy of a session record that names another launch is not followed, and the log is closed after.
func TestAutopsyOfAnEndedRunReadsItsRecordedLaunchsAppLog(t *testing.T) {
	t.Parallel()
	w := olderWorld()
	host := &closingHost{worldHost: &worldHost{w: w, alive: true, session: "ready"}}
	engine := &appLogEngine{fakeAutopsy: fakeAutopsy{answer: ports.AutopsyAnswer{Result: []byte(autopsyResult)}}}
	verbs := &Verbs{Logs: host, Clock: Clock{Now: func() time.Time { return time.Unix(1_700_000_000, 0) }}, Autopsy: engine}
	body := serveAutopsyWith(t, verbs, `{"run":"r-old"}`)
	if string(body["ok"]) != "true" || len(engine.asked) != 1 {
		t.Fatalf("answer %v, asked %d", body, len(engine.asked))
	}
	if engine.text != "old app stderr\n" || engine.asked[0].Device != "d1" {
		t.Errorf("read %q as device %q", engine.text, engine.asked[0].Device)
	}
	if len(host.opened) != 1 || !host.opened[0].closed {
		t.Errorf("the app log was opened %d times and left open", len(host.opened))
	}
	w.Launches = nil
	engine.text = ""
	if serveAutopsyWith(t, verbs, `{"run":"r-old"}`); engine.text != "" {
		t.Errorf("without a recorded launch it read %q", engine.text)
	}
}
