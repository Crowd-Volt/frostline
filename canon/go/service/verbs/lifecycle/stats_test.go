package lifecycleverbs

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

func decoded(t *testing.T, verb, args string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	a, err := service.SchemaDecoder(&cat, verb)(json.RawMessage(args))
	if err != nil {
		t.Fatal(err)
	}
	return a
}

// stats.go renders the lines frostline_stats.render printed: testdata/stats_render_golden.json holds the Python's, for four answers.
func TestStatsLinesMatchThePythonGolden(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("testdata", "stats_render_golden.json"))
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		In    map[string]any `json:"in"`
		Lines []string       `json:"lines"`
	}
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	for i, c := range cases {
		if got := statsLines(c.In); !reflect.DeepEqual(got, c.Lines) {
			t.Errorf("case %d:\n go %q\n py %q", i, got, c.Lines)
		}
	}
}

func TestStatsRefusesAWindowOutsideItsRange(t *testing.T) {
	t.Parallel()
	for _, seconds := range []string{"0.1", "601", "-1"} {
		asked := false
		h := &Stats{Reads: Reads{State: stepReader(func(string, []string) (map[string]json.RawMessage, error) {
			asked = true
			return map[string]json.RawMessage{}, nil
		})}}
		var out, errOut statusOut
		c := &service.Request{Args: decoded(t, "frame", `{"action":"stats","seconds":`+seconds+`}`), Stdout: &out, Stderr: &errOut, Output: wire.OutputJSON}
		o, _ := h.Handle(t.Context(), c)
		var obj map[string]any
		if err := json.Unmarshal([]byte(out.String()), &obj); err != nil || o.Code != 2 || o.Err == nil || asked ||
			obj["error"] != "usage" || obj["message"] != "--seconds takes 0.2 to 600 (wall seconds)" || obj["cmd"] != "frame" {
			t.Errorf("%s: %+v %q asked %v", seconds, o, out.String(), asked)
		}
	}
}

// What the device runtime refuses (no session, a device that is not the caller's) is answered as the CLI answered it, and a
// measured window is the answer with its clock: the verb's own, from the call to the answer (the runtime's ms is replaced), and
// the app time it was under the time scale. The clock is the test's, moved by the window the runtime measures: a real one made
// the verb's ms 1.0 now and then, the runtime's own value, and read as not replaced (12-10).
func TestStatsAnswersTheRuntimesWindowAndItsRefusals(t *testing.T) {
	t.Parallel()
	var phase string
	var flags []string
	now := time.Date(2026, 12, 10, 12, 0, 0, 0, time.UTC)
	h := &Stats{Reads: Reads{Now: func() time.Time { return now }, State: stepReader(func(p string, f []string) (map[string]json.RawMessage, error) {
		phase, flags = p, f
		now = now.Add(2503400 * time.Microsecond) // the window the runtime measured, with its own work
		return map[string]json.RawMessage{"ok": json.RawMessage(`true`), "cmd": json.RawMessage(`"_runtime"`), "ms": json.RawMessage(`1`),
			"seconds": json.RawMessage(`2.5`), "time_scale": json.RawMessage(`8`), "app_fps": json.RawMessage(`{"fps":null,"why":"w","how":"h"}`),
			"display": json.RawMessage(`{}`), "processes": json.RawMessage(`[]`), "total_rss_mb": json.RawMessage(`0`), "total_cpu_pct": json.RawMessage(`0`)}, nil
	})}}
	var out statusOut
	c := &service.Request{Args: decoded(t, "frame", `{"action":"stats","seconds":2.5}`), Stdout: &out, Output: wire.OutputJSON}
	o, _ := h.Handle(t.Context(), c)
	if o.Err != nil {
		t.Fatalf("%+v", o)
	}
	var obj map[string]any
	if err := json.Unmarshal([]byte(out.String()), &obj); err != nil || obj["cmd"] != "frame" || obj["ms"] != 2503.4 || obj["time_scale"] != 8.0 || obj["app_ms"] != 312.9 {
		t.Fatalf("%v %q", err, out.String())
	}
	if phase != "stats" || !reflect.DeepEqual(flags, []string{"--seconds", "2.5"}) {
		t.Fatalf("asked %q %v", phase, flags)
	}
	refused := &Stats{Reads: Reads{State: stepReader(func(string, []string) (map[string]json.RawMessage, error) {
		return nil, &ports.StopFailure{Class: "no-session", Message: "no app is running: nothing has been started on this box",
			Fields: map[string]json.RawMessage{"why": json.RawMessage(`"never-started"`), "next": json.RawMessage(`"frostline up NAME"`)}}
	})}}
	out.Reset()
	var errOut statusOut
	c = &service.Request{Args: decoded(t, "frame", `{"action":"stats"}`), Stdout: &out, Stderr: &errOut, Output: wire.OutputJSON}
	o, _ = refused.Handle(t.Context(), c)
	if o.Code != 3 || o.Err == nil || o.Err.Code != wire.CodeNoSession || !strings.Contains(out.String(), `"why":"never-started"`) ||
		!strings.Contains(out.String(), `"error":"no-session"`) {
		t.Fatalf("%+v %q", o, out.String())
	}
}

func TestVersionAnswersFromTheKitsFiles(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	if err := os.MkdirAll(filepath.Join(dir, "stack"), 0o750); err != nil {
		t.Fatal(err)
	}
	write := func(name, text string) {
		if err := os.WriteFile(filepath.Join(dir, "stack", name), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write("KIT-VERSION.json", `{"content_sha256":"`+strings.Repeat("ab", 32)+`","format":"4.12.0","release":"canon 4.38.7"}`)
	write("SOURCE-OFFER.json", `{"where":"TODO","tarball":"darling.tar","sha256":"0123456789abcdef0123","darling_base":"abcdefabcdefabcd","series":"s1"}`)
	h := &Version{Kit: dirKit(dir)}
	var out statusOut
	o, _ := h.Handle(t.Context(), &service.Request{Stdout: &out, Output: wire.OutputJSON})
	var obj map[string]any
	if err := json.Unmarshal([]byte(out.String()), &obj); err != nil || o.Err != nil || obj["cmd"] != "version" || obj["release"] != "canon 4.38.7" ||
		obj["version"] != "4.38.7" || obj["kit_content"] != strings.Repeat("ab", 6) ||
		!strings.Contains(out.String(), "see LICENSE in the kit") {
		t.Fatalf("%+v %v %q", o, err, out.String())
	}
	out.Reset()
	if o, _ := h.Handle(t.Context(), &service.Request{Stdout: &out, Output: wire.OutputHuman}); o.Err != nil ||
		out.String() != "frostline 4.38.7 (kit abababababab) · source and licences: frostline version --licence\n" {
		t.Fatalf("%+v %q", o, out.String())
	}
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	licence, err := service.NativeDecoders(&cat)["version"](json.RawMessage(`{"licence":true}`))
	if err != nil {
		t.Fatal(err)
	}
	out.Reset()
	if o, _ := h.Handle(t.Context(), &service.Request{Stdout: &out, Output: wire.OutputHuman, Args: licence}); o.Err != nil ||
		!strings.Contains(out.String(), "  darling.tar\n  sha256 0123456789abcdef0123\n  Darling abcdefabcdef + series s1\n") {
		t.Fatalf("--licence: %+v %q", o, out.String())
	}
	if _, err := (&Version{Kit: dirKit(t.TempDir())}).Handle(t.Context(), &service.Request{Stdout: &out, Output: wire.OutputJSON}); err == nil {
		t.Fatal("a kit with no version file answered")
	}
}

type dirKit string

func (d dirKit) ReadKitFile(_ context.Context, rel string) ([]byte, error) {
	return os.ReadFile(filepath.Join(string(d), rel)) //nolint:gosec // a test fixture path
}
