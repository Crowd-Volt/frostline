package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	"frostline/service/webgl"
)

type savedWebGL struct {
	err  error
	rows map[string]bool
	runs map[string]bool // a run folder's launch: whether it has WebGL; a run not here cannot be read
	bare string          // the unit of a launch without iOS's shared cache
	deaf string          // the run folder of a launch whose launcher ignored WebGL
}

func (s *savedWebGL) LaunchUncached(unit string) bool { return s.bare != "" && unit == s.bare }

func (s *savedWebGL) LaunchIgnoredWebGL(run string) bool { return s.deaf != "" && run == s.deaf }

func (s *savedWebGL) WebGLSetting(id string) (lifecycle.WebGLSetting, bool) {
	on, found := s.rows[id]
	return lifecycle.WebGLSetting{On: on, By: lifecycle.WebGLSet}, found
}

func (s *savedWebGL) LaunchWebGL(run string) (bool, bool) {
	on, known := s.runs[run]
	return on, known
}

func (s *savedWebGL) SetWebGL(id string, on bool) error {
	if s.err == nil {
		s.rows[id] = on
	}
	return s.err
}

type appRecord struct {
	DownSessions
	doc string
}

func (r appRecord) Get(context.Context, string) ([]byte, bool, error) {
	return []byte(r.doc), r.doc != "", nil
}
func (appRecord) Changed(string) <-chan struct{} { return nil }

func (appRecord) Merge(context.Context, string, []byte, []string, map[string]json.RawMessage) (bool, error) {
	return true, nil
}

func upWithVariant(t *testing.T, variant string, origin wire.Origin, started *ports.Launch, doc string, box *savedWebGL) map[string]any {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(map[string]string{"target": "Demo", "variant": variant})
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["up"](raw)
	if err != nil {
		t.Fatal(err)
	}
	var out strings.Builder
	h := &Up{Runtime: &launcherStub{Runtime: &fake.Runtime{}, started: *started}, Sessions: appRecord{doc: doc}}
	h.WebGL = box
	c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: args}
	c.Origin = origin
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	var answer map[string]any
	if err := json.Unmarshal([]byte(out.String()), &answer); err != nil {
		t.Fatalf("%v: %q", err, out.String())
	}
	return answer
}

func TestUpSavesTheWebGLSettingItsVariantNames(t *testing.T) {
	t.Parallel()
	const record = `{"id":"s1","state":"ready","app":{"bundle_id":"com.example.a"}}`
	done := ports.Launch{Done: ports.Report{"ok": json.RawMessage(`true`), "session": json.RawMessage(`"s1"`)}}
	for _, c := range []struct {
		variant string
		on      bool
	}{{"webgl", true}, {"nowebgl", false}, {"lean+webgl", true}, {"webgl+nowebgl", false}} {
		box := &savedWebGL{rows: map[string]bool{}}
		answer := upWithVariant(t, c.variant, wire.OriginCLI, &done, record, box)
		if got, found := box.rows["com.example.a"]; !found || got != c.on {
			t.Fatalf("%s saved %v", c.variant, box.rows)
		}
		if gl, ok := answer["webgl"].(map[string]any); !ok || gl["on"] != c.on || gl["by"] != lifecycle.WebGLSet {
			t.Fatalf("%s answered %v", c.variant, answer)
		}
	}
}

func TestUpSavesNoWebGLSettingItWasNotGiven(t *testing.T) {
	t.Parallel()
	const record = `{"id":"s1","state":"ready","app":{"bundle_id":"com.example.a"}}`
	done := ports.Launch{Done: ports.Report{"ok": json.RawMessage(`true`), "session": json.RawMessage(`"s1"`)}}
	other := ports.Launch{Done: ports.Report{"ok": json.RawMessage(`true`), "session": json.RawMessage(`"s2"`)}}
	for name, c := range map[string]struct {
		variant string
		origin  wire.Origin
		started ports.Launch
	}{
		"another variant":          {"lean", wire.OriginCLI, done},
		"a step of a command":      {"nowebgl", wire.OriginGated, done},
		"another session's record": {"nowebgl", wire.OriginCLI, other},
	} {
		box := &savedWebGL{rows: map[string]bool{}}
		upWithVariant(t, c.variant, c.origin, &c.started, record, box)
		if len(box.rows) != 0 {
			t.Fatalf("%s saved %v", name, box.rows)
		}
	}
}

func TestUpSaysAWebGLSettingItCouldNotSave(t *testing.T) {
	t.Parallel()
	done := ports.Launch{Done: ports.Report{"ok": json.RawMessage(`true`)}}
	for name, c := range map[string]struct {
		err error
		doc string
	}{"no app in the record": {doc: `{"id":"s1"}`}, "the row": {err: errors.New("disk full"), doc: `{"id":"s1","app":{"bundle_id":"com.example.a"}}`}} {
		answer := upWithVariant(t, "nowebgl", wire.OriginCLI, &done, c.doc, &savedWebGL{rows: map[string]bool{}, err: c.err})
		if warning, _ := answer["webgl_warning"].(string); !strings.Contains(warning, "not saved") || answer["webgl"] != nil {
			t.Fatalf("%s answered %v", name, answer)
		}
	}
}

func TestStatusAndTheAppListSayTheSavedWebGLSetting(t *testing.T) {
	t.Parallel()
	box := &savedWebGL{rows: map[string]bool{"com.example.a": false}}
	reads := Reads{WebGL: box}
	body, line := (&Status{Reads: reads}).withWebGL([]byte(`{"state":"ready"}`), []byte(`{"app":{"bundle_id":"com.example.a"}}`))
	if line == "" || !strings.Contains(string(body), `"webgl":{"next_up":false,"by":"set"}`) {
		t.Fatalf("status answered %s", body)
	}
	if got, none := (&Status{Reads: reads}).withWebGL(body[:0], []byte(`{"app":{"bundle_id":"com.example.b"}}`)); none != "" || len(got) != 0 {
		t.Fatalf("an app with none got %s", got)
	}
	a, b := "com.example.a", "com.example.b"
	apps := (&Apps{Reads: reads}).withWebGL([]lifecycle.App{
		{Name: "A", BundleID: &a, Launch: json.RawMessage(`{"recipe":{"variant":"lean+webgl","minutes":9}}`)},
		{Name: "B", BundleID: &b, Launch: json.RawMessage(`{"recipe":{"variant":"webgl"}}`)},
	})
	lines := appsLines(apps)
	if !strings.HasSuffix(lines[0], "up replays: --variant lean --minutes 9  WebGL off (set)") || !strings.HasSuffix(lines[1], "up replays: --variant webgl") {
		t.Fatalf("%q", lines)
	}
}

const learnedRecord = `{"id":"s1","state":"ready","run":"/s/runs/r1","app":{"bundle_id":"com.example.a"}}`

// A setting saved since the launch's `up` is not in the running app: status says so, and never that it is on.
func TestStatusSaysWebGLIsOnOnlyForALaunchThatHasIt(t *testing.T) {
	t.Parallel()
	for name, c := range map[string]struct {
		runs   map[string]bool
		record string
		json   string
		line   string
		saved  bool
	}{
		"learned since up": {map[string]bool{"/s/runs/r1": false}, learnedRecord,
			`"webgl":{"on":false,"next_up":true,"by":"set"}`, "off in this launch, on at next up", true},
		"in the launch": {map[string]bool{"/s/runs/r1": true}, learnedRecord,
			`"webgl":{"on":true,"by":"set"}`, "on at every up of this app", true},
		"set off since up": {map[string]bool{"/s/runs/r1": true}, learnedRecord,
			`"webgl":{"on":true,"next_up":false,"by":"set"}`, "on in this launch, off at next up", false},
		"unreadable launch": {nil, learnedRecord, `"webgl":{"next_up":true,"by":"set"}`, "on at next up", true},
		"no running launch": {map[string]bool{"/s/runs/r1": true}, strings.Replace(learnedRecord, "ready", "failed", 1),
			`"webgl":{"next_up":true,"by":"set"}`, "on at next up", true},
	} {
		reads := Reads{WebGL: &savedWebGL{rows: map[string]bool{"com.example.a": c.saved}, runs: c.runs}}
		body, line := (&Status{Reads: reads}).withWebGL([]byte(`{}`), []byte(c.record))
		if !strings.Contains(string(body), c.json) || !strings.HasPrefix(line, c.line) {
			t.Fatalf("%s: %s %q", name, body, line)
		}
	}
}

// A launch that was started with WebGL and runs without iOS's shared cache has none: status says off, why and what to do, and
// relaunch does not start the device again for it.
func TestStatusSaysWebGLIsOffInALaunchWithoutTheSharedCache(t *testing.T) {
	t.Parallel()
	record := strings.Replace(learnedRecord, `"run"`, `"unit":"u1","run"`, 1)
	for name, c := range map[string]struct {
		bare, json, line string
		note             bool
	}{
		"with the cache":    {"", `"webgl":{"on":true,"by":"set"}`, "on at every up of this app", false},
		"another launch":    {"u2", `"webgl":{"on":true,"by":"set"}`, "on at every up of this app", false},
		"without the cache": {"u1", `"webgl":{"on":false,"by":"set","refused":"no-shared-cache"}`, "off in this launch: iOS runs without its shared cache", true},
	} {
		reads := Reads{WebGL: &savedWebGL{rows: map[string]bool{"com.example.a": true}, runs: map[string]bool{"/s/runs/r1": true}, bare: c.bare}}
		body, line := (&Status{Reads: reads}).withWebGL([]byte(`{}`), []byte(record))
		if !strings.Contains(string(body), c.json) || !strings.HasPrefix(line, c.line) || strings.Contains(string(body), `"webgl_note"`) != c.note {
			t.Errorf("%s: %s %q", name, body, line)
		}
		if _, gl, _ := reads.webglOf([]byte(record)); gl.Missing() {
			t.Errorf("%s: a relaunch would start the device again", name)
		}
	}
}

// `up` says of a launch what `status` says: off and why, when the launch has no WebGL although it was asked for.
func TestUpSaysWhyWebGLIsOff(t *testing.T) {
	t.Parallel()
	record := strings.Replace(learnedRecord, `"run"`, `"unit":"u1","run"`, 1)
	for name, c := range map[string]struct {
		gl            savedWebGL
		refused, line string
	}{
		"with WebGL":        {savedWebGL{runs: map[string]bool{"/s/runs/r1": true}}, "", "on, saved"},
		"without the cache": {savedWebGL{runs: map[string]bool{"/s/runs/r1": true}, bare: "u1"}, "no-shared-cache", "off in this launch: iOS runs without"},
		"without WebKit":    {savedWebGL{runs: map[string]bool{"/s/runs/r1": false}, deaf: "/s/runs/r1"}, "no-webkit", "off in this launch: this app does not link WebKit"},
		"not readable":      {savedWebGL{}, "", "on, saved"},
	} {
		c.gl.rows = map[string]bool{"com.example.a": true}
		reads := Reads{WebGL: &c.gl}
		answer := reads.sayRefusedWebGL(t.Context(), appRecord{doc: record}, "", map[string]any{"ok": true, "webgl": map[string]any{"on": true, "by": "set"}})
		if line := webglLine(answer); !strings.Contains(line, c.line) {
			t.Errorf("%s: up says %q", name, line)
		}
		body, said := (&Status{Reads: reads}).withWebGL([]byte(`{}`), []byte(record))
		if c.refused != "" && (!strings.Contains(string(body), `"refused":"`+c.refused+`"`) || strings.Contains(string(body), "next_up") || !strings.HasPrefix(said, c.line)) {
			t.Errorf("%s: status says %s %q", name, body, said)
		}
		if _, gl, _ := reads.webglOf([]byte(record)); gl.Missing() {
			t.Errorf("%s: a relaunch would start the device again", name)
		}
	}
	reads := Reads{WebGL: &savedWebGL{runs: map[string]bool{"/s/runs/r1": false}, deaf: "/s/runs/r1"}}
	if answer := reads.sayRefusedWebGL(t.Context(), appRecord{doc: record}, "", map[string]any{"ok": true}); answer["webgl"] != nil {
		t.Errorf("an app without WebGL: %v", answer)
	}
}

// relaunched runs one `relaunch` of a device whose record is learnedRecord and answers with its reply.
func relaunched(t *testing.T, h *Relaunch) (string, map[string]any) {
	t.Helper()
	return relaunchedOn(t, h, "")
}

func relaunchedOn(t *testing.T, h *Relaunch, device string) (string, map[string]any) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["relaunch"]([]byte(`{}`))
	if err != nil {
		t.Fatal(err)
	}
	var out strings.Builder
	c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: args, Device: wire.DeviceID(device)}
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	var answer map[string]any
	if err := json.Unmarshal([]byte(out.String()), &answer); err != nil {
		t.Fatalf("%v: %q", err, out.String())
	}
	return out.String(), answer
}

func TestRelaunchSaysTheLaunchLacksTheWebGLTheNextUpTakes(t *testing.T) {
	t.Parallel()
	for name, c := range map[string]struct {
		runs  map[string]bool
		saved map[string]bool
		told  bool
	}{
		"learned since up":  {map[string]bool{"/s/runs/r1": false}, map[string]bool{"com.example.a": true}, true},
		"in the launch":     {map[string]bool{"/s/runs/r1": true}, map[string]bool{"com.example.a": true}, false},
		"set off":           {map[string]bool{"/s/runs/r1": false}, map[string]bool{"com.example.a": false}, false},
		"no setting":        {map[string]bool{"/s/runs/r1": false}, map[string]bool{}, false},
		"unreadable launch": {nil, map[string]bool{"com.example.a": true}, false},
	} {
		down := &Down{Sessions: appRecord{doc: learnedRecord}}
		h := &Relaunch{Runtime: &fake.Runtime{}, Down: down, Reads: Reads{WebGL: &savedWebGL{rows: c.saved, runs: c.runs}}}
		out, answer := relaunched(t, h)
		gl, _ := answer["webgl"].(map[string]any)
		note, _ := answer["webgl_note"].(string)
		if c.told != strings.HasPrefix(note, lifecycle.WebGLNotInLaunch) || c.told != (gl != nil && gl["on"] == false && gl["next_up"] == true) {
			t.Fatalf("%s answered %s", name, out)
		}
		if line := webglLine(answer); c.told != strings.Contains(line, "Run `frostline down`") {
			t.Fatalf("%s printed %q", name, line)
		}
	}
}

// The log that holds the request ends with the generation: `relaunch` reads it first, so a session with no `look` still
// files the app, and its answer says the launch lacks it.
func TestRelaunchFilesARequestNoLookRead(t *testing.T) {
	t.Parallel()
	box := &savedWebGL{rows: map[string]bool{}, runs: map[string]bool{"/s/runs/r1": false}}
	logs := &webglLog{doc: `{"id":"s1","app_run":"/s/launch/r/1","app":{"bundle_id":"com.example.a"}}`}
	down := &Down{Sessions: appRecord{doc: learnedRecord}, WebGL: &webgl.Watch{Logs: logs, Apps: filing{box}}}
	runtime := &fake.Runtime{RelaunchFn: func(ports.RunAs, *ports.RelaunchSpec) (ports.Report, error) {
		logs.gone = true
		return fake.ReportOf(`{"ok":true,"relaunch_s":1}`), nil
	}}
	out, answer := relaunched(t, &Relaunch{Runtime: runtime, Down: down, Reads: Reads{WebGL: box}})
	if !box.rows["com.example.a"] || !strings.HasPrefix(fmt.Sprint(answer["webgl_note"]), lifecycle.WebGLNotInLaunch) {
		t.Fatalf("filed %v, answered %s", box.rows, out)
	}
}

// `up` of a device that is already up starts nothing, so it says the same.
func TestUpOfARunningDeviceSaysTheLaunchLacksWebGL(t *testing.T) {
	t.Parallel()
	box := &savedWebGL{rows: map[string]bool{"com.example.a": true}, runs: map[string]bool{"/s/runs/r1": false}}
	done := ports.Launch{Done: ports.Report{"ok": json.RawMessage(`true`), "already": json.RawMessage(`true`)}}
	if answer := upWithVariant(t, "", wire.OriginCLI, &done, learnedRecord, box); answer["webgl_note"] != lifecycle.WebGLNotInLaunch {
		t.Fatalf("answered %v", answer)
	}
}

type webglLog struct {
	doc  string
	gone bool
}

func (l *webglLog) Session(context.Context, string) ([]byte, error) { return []byte(l.doc), nil }

func (l *webglLog) Open(context.Context, model.GuestPath, string) (ports.LogFile, error) {
	if l.gone {
		return nil, os.ErrNotExist
	}
	return markedLog{bytes.NewReader([]byte(webgl.Mark + "\n"))}, nil
}

type markedLog struct{ *bytes.Reader }

func (markedLog) Close() error               { return nil }
func (markedLog) Identity() (uint64, uint64) { return 1, 1 }

type filing struct{ box *savedWebGL }

func (f filing) AskedForWebGL(_ context.Context, id string) (bool, error) {
	f.box.rows[id] = true
	return true, nil
}
