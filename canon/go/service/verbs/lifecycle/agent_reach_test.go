package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

// countedBoot is a launch that counts its boots.
type countedBoot struct {
	*launcherStub
	boots int
}

func (b *countedBoot) Boot(ctx context.Context, t ports.RunAs, spec *ports.BootSpec) (ports.Launch, error) {
	b.boots++
	return b.launcherStub.Boot(ctx, t, spec)
}

// foreignA is a custody lookup where each a-ID device is its session's (session.NamedOwner's rule).
func foreignA(device, caller string) bool {
	owner, named := strings.CutPrefix(device, "a-")
	return named && owner != caller
}

// An agent's up --from names no snapshot another agent session saved (REVIEW-2006 G4): it is refused before the launch, with the
// custody words; its own session's, one no session saved, and a person's shell launch from any.
func TestAnAgentsUpFromNamesNoOtherSessionsSnapshot(t *testing.T) {
	t.Parallel()
	bundle := "com.demo.App"
	saved := &fakeSaved{snapshots: map[string][]appdata.Snapshot{"local": {
		{Name: "theirs", Bundle: &bundle, Session: "sessb"}, {Name: "mine", Bundle: &bundle, Session: "sessa"}, {Name: "shell", Bundle: &bundle},
	}}}
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	launch := func(from string, agent bool) (string, bool) {
		t.Helper()
		reply := ports.Report{"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}
		boot := &countedBoot{launcherStub: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: reply}}}
		h := &Up{Runtime: boot, Saved: saved}
		args, derr := service.NativeDecoders(&cat)["up"](json.RawMessage(`{"target":"Demo","from_device":"` + from + `"}`))
		if derr != nil {
			t.Fatal(derr)
		}
		var out strings.Builder
		c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: args}
		c.RunOwnerOnly, c.Session = agent, "sessa"
		if _, herr := h.Handle(t.Context(), c); herr != nil {
			t.Fatal(herr)
		}
		return out.String(), boot.boots > 0
	}
	if out, booted := launch("theirs", true); booted || !strings.Contains(out, `"refused_by":"custody"`) || !strings.Contains(out, "snapshot theirs belongs to another agent session") {
		t.Fatalf("an agent launched from another session's snapshot: booted %v, %s", booted, out)
	}
	for _, from := range []string{"mine", "shell", "a-device"} {
		if out, booted := launch(from, true); !booted {
			t.Errorf("an agent's up --from %s was refused: %s", from, out)
		}
	}
	if out, booted := launch("theirs", false); !booted {
		t.Errorf("a person's up --from another session's snapshot was refused: %s", out)
	}
}

// An agent's device list leaves out the devices another agent session owns (REVIEW-2006 G5); a person's lists every one.
func TestAnAgentsDeviceListLeavesOutOtherSessionsDevices(t *testing.T) {
	rows := map[string]string{}
	for _, d := range []string{"a-sessa", "a-sessb", "mine-too"} {
		rows[d] = `{"id":"s-` + d + `","device":"` + d + `","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300}`
	}
	list := func(agent bool) []string {
		t.Helper()
		reads := psReads(t, rows)
		reads.BgFrozen = func() *lifecycle.BgPause { return nil }
		reads.HostCPUs = func() []int { return []int{0} }
		var buf bytes.Buffer
		c := call(&buf)
		c.Args = decoded(t, "device list", `{}`)
		c.SetCustody(foreignA)
		c.RunOwnerOnly, c.Session = agent, "sessa"
		if out, err := (&Devices{Reads: reads}).Handle(context.Background(), c); err != nil || out.Err != nil {
			t.Fatalf("%v %v", err, out.Err)
		}
		var reply struct{ Devices []struct{ Device string } }
		if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
			t.Fatalf("%v %s", err, buf.String())
		}
		var names []string
		for _, r := range reply.Devices {
			names = append(names, r.Device)
		}
		return names
	}
	if got := strings.Join(list(true), " "); got != "a-sessa mine-too" {
		t.Errorf("an agent of sessa listed %q", got)
	}
	if got := strings.Join(list(false), " "); got != "a-sessa a-sessb mine-too" {
		t.Errorf("a person listed %q", got)
	}
}
