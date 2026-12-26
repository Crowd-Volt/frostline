package lifecycleverbs

import (
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	agentsession "frostline/session"
)

// shellOfA is a call's shell: the one of the agent of session sessa, or a person's.
func shellOfA(agents bool) func() *agentsession.Record {
	return func() *agentsession.Record {
		if !agents {
			return nil
		}
		return &agentsession.Record{ID: "sessa", Anon: true}
	}
}

// An `up` that the agent's own shell typed makes the phone its session's as a script's does, and stays what a person's is where that cannot be:
// a phone of another session starts and is claimed by nobody, and the one without a name is never an agent's. A plain command that only names
// the session claims nothing.
func TestAnUpOfTheAgentsShellClaimsAndIsNeverRefusedForIt(t *testing.T) {
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		device, claims string
		script, shell  bool
		booted         bool
	}{
		{device: "b", shell: true, claims: "sessa:b ends=down", booted: true},
		{device: "b", shell: true, script: true, claims: "sessa:b ends=down", booted: true},
		{device: "b", script: true, claims: "sessa:b ends=session", booted: true},
		{device: "theirs", shell: true, claims: "sessa:theirs ends=down", booted: true}, // asked, refused, and started all the same
		{device: "theirs", shell: true, script: true, claims: "sessa:theirs ends=down"}, // a script is an agent's: refused
		{device: "", shell: true, booted: true},
		{device: "", shell: true, script: true, booted: true},
		{device: "b", booted: true},
	} {
		var claims []string
		reply := ports.Report{"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}
		boot := &countedBoot{launcherStub: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: reply}}}
		h := &Up{Runtime: boot, Sessions: runningSessions{}, Saved: &fakeSaved{stores: []appdata.Store{}}}
		args, derr := service.NativeDecoders(&cat)["up"](json.RawMessage(`{"target":"Demo"}`))
		if derr != nil {
			t.Fatal(derr)
		}
		var text strings.Builder
		c := &service.Request{Output: wire.OutputJSON, Stdout: &text, Stderr: &strings.Builder{}, Args: args, Device: wire.DeviceID(tc.device)}
		c.RunOwnerOnly, c.Session = tc.script, "sessa"
		c.SetShell(shellOfA(tc.shell))
		c.SetCustody(holdingA, func(caller string, started *agentsession.Started) error {
			claims = append(claims, fmt.Sprintf("%s:%s ends=%s", caller, started.Name, started.Ends))
			if started.Name == "theirs" {
				return agentsession.ErrOwned
			}
			return nil
		}, nil, nil)
		if _, herr := h.Handle(t.Context(), c); herr != nil {
			t.Fatal(herr)
		}
		if got := strings.Join(claims, ","); got != tc.claims || boot.boots > 0 != tc.booted {
			t.Errorf("%+v: claims %q, booted %d: %s", tc, got, boot.boots, text.String())
		}
	}
}

// A fork from the agent's shell: it stays until a down, it may copy a phone that no session owns as before the core knew the shell, and a name
// that another session took is no reason to refuse a plain command.
func TestAForkOfTheAgentsShell(t *testing.T) {
	fork := func(device string, script bool, claim func(string, *agentsession.Started) error) (answer map[string]any, log []string) {
		w := newForkWorld()
		w.records["pdev"] = w.records["a-s1"]
		var out statusOut
		c := memberCall(t, "fork", `{"wait":0}`, "", &out, wire.OutputJSON)
		c.Device, c.Session, c.RunOwnerOnly = wire.DeviceID(device), "s1", script
		c.SetShell(func() *agentsession.Record { return &agentsession.Record{ID: "s1"} })
		c = w.custody(c)
		if claim != nil {
			c.SetCustody(w.holding, claim, w.launched, nil)
		}
		if _, err := w.handler(t).Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		return jsonOut(t, &out), w.log
	}
	for _, script := range []bool{false, true} {
		got, log := fork("a-s1", script, nil)
		if got["ok"] != true || !slices.ContainsFunc(log, func(line string) bool {
			return strings.HasPrefix(line, "claim ") && strings.Contains(line, " ends "+agentsession.EndsDown+" ")
		}) {
			t.Errorf("script %v: %v %q", script, got, log)
		}
	}
	if got, _ := fork("pdev", true, nil); got["ok"] != true {
		t.Errorf("a script of the shell copied a phone of no session before, and does no more: %v", got)
	}
	if got, _ := fork("a-s1", false, func(string, *agentsession.Started) error { return agentsession.ErrOwned }); got["error"] == "permission" {
		t.Errorf("a plain command is refused for a claim: %v", got)
	}
	if got, _ := fork("a-s1", true, func(string, *agentsession.Started) error { return agentsession.ErrOwned }); got["error"] != "permission" {
		t.Errorf("a script of the shell forks to another session's name: %v", got)
	}
}
