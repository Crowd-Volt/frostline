package lifecycleverbs

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// The first thing a person reads: what is on screen, after how many seconds of their own, and what to type next. The launch's timings and its cache are for
// --json, and the line for agents is one that works where the person is: through a context (the serve origin) `mcp install`,
// on the box the command that prints it.
func TestUpTellsAPersonWhatToTypeWhereTheyAre(t *testing.T) {
	t.Parallel()
	done := ports.Report{
		"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`), "app": json.RawMessage(`{"display":"Probe"}`),
		"up_s": json.RawMessage(`9.5`), "boot": json.RawMessage(`{"first_frame":8.1}`), // both count from later than the call
		"phases": json.RawMessage(`{"prepare_s":0.42,"device_boot_s":3.1,"cache_admitted":true}`),
		"mcp":    json.RawMessage(`"claude mcp add frostline -- ssh you@box frostline mcp"`),
	}
	run := func(origin wire.Origin, output wire.OutputMode) string {
		var out strings.Builder
		h := &Up{Runtime: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: done}}}
		called, asked := time.Now(), 0
		h.Now = func() time.Time { // the call, then 12.3 s later everything after it
			if asked++; asked == 1 {
				return called
			}
			return called.Add(12300 * time.Millisecond)
		}
		c := &service.Request{Caller: service.Caller{Origin: origin}, Output: output, Stdout: &out, Stderr: &strings.Builder{}, Args: upArgs(t)}
		if r, err := h.Handle(t.Context(), c); err != nil || r.Code != 0 {
			t.Fatalf("%+v %v %q", r, err, out.String())
		}
		return out.String()
	}
	for _, tc := range []struct {
		origin wire.Origin
		see    string
		agents string
	}{
		{wire.OriginServe, "frostline look --out phone.png", "frostline mcp install"},
		{
			wire.OriginCLI, "frostline view  (live, in your browser) · frostline look --out phone.png",
			"frostline mcp install  (agents on this box; another machine: frostline mcp --connect)",
		},
	} {
		origin, agents := tc.origin, tc.agents
		want := "✓ Probe is on screen  (12 s)\n" +
			"  See it      " + tc.see + "\n" +
			"  Drive it    frostline look · frostline tap \"A LABEL\" · frostline tap 200 400\n" +
			"  Agents      " + agents + "\n" +
			"  Stop        frostline down\n"
		if got := run(origin, wire.OutputHuman); got != want {
			t.Errorf("%s:\n%s\nwant:\n%s", origin, got, want)
		}
		var obj map[string]any
		got := run(origin, wire.OutputJSON)
		if err := json.Unmarshal([]byte(got), &obj); err != nil {
			t.Fatalf("%s: %v in %q", origin, err, got)
		}
		phases, _ := obj["phases"].(map[string]any)
		// through a context the reply's own line must be the one for the person's machine, not ssh into the box
		hint := "claude mcp add frostline -- ssh you@box frostline mcp"
		if origin == wire.OriginServe {
			hint = "frostline mcp install"
		}
		if phases["prepare_s"] != 0.42 || phases["cache_admitted"] != true || obj["mcp"] != hint {
			t.Errorf("%s: --json lost a field: %s", origin, got)
		}
	}
}
