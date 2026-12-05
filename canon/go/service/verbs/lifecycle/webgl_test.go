package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

type savedWebGL struct {
	err  error
	rows map[string]bool
}

func (s *savedWebGL) WebGLSetting(id string) (lifecycle.WebGLSetting, bool) {
	on, found := s.rows[id]
	return lifecycle.WebGLSetting{On: on, By: lifecycle.WebGLSet}, found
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
	body, setting := (&Status{Reads: reads}).withWebGL([]byte(`{"state":"ready"}`), []byte(`{"app":{"bundle_id":"com.example.a"}}`))
	if setting == nil || !strings.Contains(string(body), `"webgl":{"by":"set","on":false}`) {
		t.Fatalf("status answered %s", body)
	}
	if got, none := (&Status{Reads: reads}).withWebGL(body[:0], []byte(`{"app":{"bundle_id":"com.example.b"}}`)); none != nil || len(got) != 0 {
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
