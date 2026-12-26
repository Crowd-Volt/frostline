package lifecycleverbs

import (
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

// SEC-2758 O4: a script's or an agent's up replays the person's saved launch options and never replaces them.
// The core marks the launch and its settle recipe_read_only for every run-owner-only caller: a Code Mode script (its origin), an
// MCP agent or a delegated token's call (the wire's mark), each fl.each child (a run of its own, so a Code Mode caller) and a fork's
// up (lent the caller it forks for). The person's own up is not marked, so it keeps saving. Relaunch saves no launch options at all
// (launch_recipe_result is reached only from up_effects.configure_launch and finish_launch), so its spec has no such field.
func TestAScriptsUpNeverReplacesTheSavedLaunchOptions(t *testing.T) {
	t.Parallel()
	person := principal.Principal{Account: "alice", UID: 1000}
	marks := func(t *testing.T, rt *fake.Runtime) []bool {
		t.Helper()
		var out []bool
		for _, call := range rt.Calls() {
			if call.Method == "boot.launch" || call.Method == "boot.settle" {
				out = append(out, call.Boot.RecipeReadOnly)
			}
		}
		if len(out) != 2 {
			t.Fatalf("the up asked the runtime %v, want a launch and its settle", rt.Methods())
		}
		return out
	}
	for _, tc := range []struct {
		name   string
		caller service.Caller
		want   bool
	}{
		{"the person's own up", service.NewCaller(person, wire.OriginCLI, false, false, ""), false},
		{"a Code Mode script's up (an fl.each child's too)", service.NewCaller(person, wire.OriginCodeMode, false, false, "sessa"), true},
		{"an MCP agent's or a delegated token's up", service.NewCaller(person, wire.OriginMCP, true, false, "sessa"), true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			rt := &fake.Runtime{}
			h := &Up{Runtime: rt, Sessions: emptySessions{}}
			h.Judge = func() service.Judge { return service.Judge{} }
			c := &service.Request{Caller: tc.caller, Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t)}
			if _, err := h.Handle(t.Context(), c); err != nil {
				t.Fatal(err)
			}
			for i, got := range marks(t, rt) {
				if got != tc.want {
					t.Errorf("%s: request %d recipe_read_only %v, want %v", tc.name, i, got, tc.want)
				}
			}
		})
	}
	t.Run("a fork's up", func(t *testing.T) {
		t.Parallel()
		cat, err := schema.Commands()
		if err != nil {
			t.Fatal(err)
		}
		for _, agent := range []bool{false, true} {
			rt := &fake.Runtime{}
			up := &Up{Runtime: rt, Sessions: emptySessions{}}
			up.Judge = func() service.Judge { return service.Judge{} }
			f := &Fork{Up: up.Handle, DecodeUp: service.SchemaDecoder(&cat, "up")}
			c := &service.Request{Caller: service.NewCaller(person, wire.OriginCLI, agent, false, ""), Output: wire.OutputJSON,
				Stdout: &strings.Builder{}, Stderr: &strings.Builder{}}
			if out := f.launch(t.Context(), c, "Demo", "fork-1", agent, ""); !out.OK {
				t.Fatalf("the fork's up: %+v", out)
			}
			for i, got := range marks(t, rt) {
				if got != agent {
					t.Errorf("a fork for an agent %v: request %d recipe_read_only %v", agent, i, got)
				}
			}
		}
	})
}

// An up that another verb makes for a device in another's place is marked for the runtime, so its words are nobody's about the app; one that
// somebody asks for is not.
func TestAnUpSaysWhetherItStandsInForADevice(t *testing.T) {
	t.Parallel()
	for _, standsIn := range []bool{false, true} {
		rt := &fake.Runtime{}
		h := &Up{Runtime: rt, Sessions: emptySessions{}}
		h.Judge = func() service.Judge { return service.Judge{} }
		c := &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t), StandsIn: standsIn}
		if _, err := h.Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		if calls := rt.Calls(); len(calls) == 0 || calls[0].Boot == nil || calls[0].Boot.StandsIn != standsIn {
			t.Errorf("standing in %v: the runtime was asked %+v", standsIn, calls)
		}
	}
}
