package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/load"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	agentsession "frostline/session"
)

// countedBoot is a launch that counts its boots and keeps the last one's launch token.
type countedBoot struct {
	*launcherStub
	launch string
	boots  int
}

func (b *countedBoot) Boot(ctx context.Context, t ports.RunAs, spec *ports.BootSpec) (ports.Launch, error) {
	b.boots++
	b.launch = spec.Launch
	return b.launcherStub.Boot(ctx, t, spec)
}

// holdingA is a device lookup where each a-ID device is its session's, session sessa's runs started started-a, and plain devices
// are no session's (session.Store.Holding's rule).
func holdingA(device, caller string) (role, ends string, mine bool) {
	owner, named := strings.CutPrefix(device, "a-")
	switch {
	case named:
		return map[bool]string{true: "session"}[owner == caller], map[bool]string{true: "session"}[owner == caller], owner == caller
	case device == "started-a":
		return map[bool]string{true: "started"}[caller == "sessa"], "session", caller == "sessa"
	default:
		return "", "", caller == ""
	}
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

// A pinned token's up --from names only a snapshot saved from its own device: another device's, one whose receipt records no
// device, and a name no snapshot has (another device's name, or its own) are refused by the core before the launch with the pin's
// words, whatever the agent mark says; an unpinned member's launches from any.
func TestAPinnedUpFromNamesOnlyItsDevicesSnapshot(t *testing.T) {
	t.Parallel()
	bundle := "com.demo.App"
	saved := &fakeSaved{snapshots: map[string][]appdata.Snapshot{"local": {
		{Name: "other", Bundle: &bundle, Device: "alice-1"}, {Name: "mine", Bundle: &bundle, Device: "alice-2"}, {Name: "old", Bundle: &bundle},
	}}}
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	launch := func(from string, pinned, mark bool) (string, bool) {
		t.Helper()
		reply := ports.Report{"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}
		boot := &countedBoot{launcherStub: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: reply}}}
		h := &Up{Runtime: boot, Saved: saved}
		args, derr := service.NativeDecoders(&cat)["up"](json.RawMessage(`{"target":"Demo","from_device":"` + from + `"}`))
		if derr != nil {
			t.Fatal(derr)
		}
		var out strings.Builder
		c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: args, Device: "alice-2"}
		c.Origin, c.Pinned, c.RunOwnerOnly = wire.OriginServe, pinned, mark
		if _, herr := h.Handle(t.Context(), c); herr != nil {
			t.Fatal(herr)
		}
		return out.String(), boot.boots > 0
	}
	for _, mark := range []bool{false, true} {
		for _, from := range []string{"other", "old", "alice-1", "alice-2"} {
			if out, booted := launch(from, true, mark); booted || !strings.Contains(out, `"refused_by":"pin"`) ||
				!strings.Contains(out, "snapshot "+from+" was not saved from device alice-2") {
				t.Errorf("a pinned up --from %s (agent mark %v): booted %v, %s", from, mark, booted, out)
			}
		}
		if out, booted := launch("mine", true, mark); !booted {
			t.Errorf("a pinned up --from its own device's snapshot (agent mark %v) was refused: %s", mark, out)
		}
	}
	for _, from := range []string{"other", "old", "mine", "alice-1"} {
		if out, booted := launch(from, false, false); !booted {
			t.Errorf("an unpinned up --from %s was refused: %s", from, out)
		}
	}
}

// An agent's device list leaves out the devices another agent session owns (REVIEW-2006 G5); a person's lists every one.
func TestAnAgentsDeviceListShowsOnlyItsSessionsDevices(t *testing.T) {
	rows := map[string]string{}
	for _, d := range []string{"a-sessa", "a-sessb", "started-a", "plain"} {
		rows[d] = `{"id":"s-` + d + `","device":"` + d + `","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300}`
	}
	type row struct {
		Ends         *string
		Device, Role string
	}
	list := func(agent bool, session string) []row {
		t.Helper()
		reads := psReads(t, rows)
		reads.BgFrozen = func() *lifecycle.BgPause { return nil }
		reads.HostCPUs = func() []int { return []int{0} }
		var buf bytes.Buffer
		c := call(&buf)
		c.Args = decoded(t, "device list", `{}`)
		c.SetCustody(holdingA, nil, nil, nil)
		c.RunOwnerOnly, c.Session = agent, session
		if out, err := (&Devices{Reads: reads}).Handle(context.Background(), c); err != nil || out.Err != nil {
			t.Fatalf("%v %v", err, out.Err)
		}
		var reply struct{ Devices []row }
		if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
			t.Fatalf("%v %s", err, buf.String())
		}
		return reply.Devices
	}
	names := func(rows []row) string {
		var out []string
		for _, r := range rows {
			ends := "-"
			if r.Ends != nil {
				ends = *r.Ends
			}
			out = append(out, r.Device+"/"+r.Role+"/"+ends)
		}
		return strings.Join(out, " ")
	}
	if got := names(list(true, "sessa")); got != "a-sessa/session/session started-a/started/session" {
		t.Errorf("an agent of sessa listed %q", got)
	}
	if got := names(list(true, "")); got != "plain//-" {
		t.Errorf("a run of no session listed %q", got)
	}
	if got := names(list(false, "sessa")); got != "a-sessa//- a-sessb//- plain//- started-a//-" {
		t.Errorf("a person listed %q", got)
	}
}

// runningSessions answers a ready device record for every device in live.
type runningSessions struct {
	DownSessions
	live map[string]bool
}

func (l runningSessions) Get(_ context.Context, key string) ([]byte, bool, error) {
	if !l.live[key] {
		return nil, false, nil
	}
	return []byte(`{"id":"s-` + key + `","device":"` + key + `","state":"ready"}`), true, nil
}

func (runningSessions) Changed(string) <-chan struct{} { return nil }

// An agent's up of a device that is not running makes it the session's before the launch (DESIGN-multidev 4a.1): the claim comes
// first, a device another session owns is refused before any launch, a running device is not claimed, and a person's up claims
// nothing. The launch carries the claim's launch token, for its run's record (#2089), and only a claim's: no caller's word sets it.
func TestAnAgentsUpClaimsTheDeviceBeforeTheLaunch(t *testing.T) {
	t.Parallel()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	launch := func(device string, agent bool) (claims []string, booted bool, out string) {
		t.Helper()
		reply := ports.Report{"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}
		boot := &countedBoot{launcherStub: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: reply}}}
		h := &Up{Runtime: boot, Sessions: runningSessions{live: map[string]bool{"running": true}},
			Saved: &fakeSaved{stores: []appdata.Store{{Key: dataKey("persons"), Bundle: "org.example.demo", Saved: true},
				{Key: dataKey("later") + ".ios-27.2", Bundle: "org.example.demo", Saved: true}}}}
		args, derr := service.NativeDecoders(&cat)["up"](json.RawMessage(`{"target":"Demo"}`))
		if derr != nil {
			t.Fatal(derr)
		}
		var text strings.Builder
		c := &service.Request{Output: wire.OutputJSON, Stdout: &text, Stderr: &strings.Builder{}, Args: args, Device: wire.DeviceID(device)}
		c.RunOwnerOnly, c.Session = agent, "sessa"
		c.SetCustody(holdingA, func(caller string, started *agentsession.Started) error {
			name := started.Name
			if boot.boots > 0 {
				t.Errorf("the claim of %s came after the launch", name)
			}
			claims = append(claims, fmt.Sprintf("%s:%s found=%t", caller, name, started.Found))
			if name == "theirs" {
				return agentsession.ErrOwned
			}
			started.Launch = "token-" + name
			return nil
		}, nil, nil)
		if _, herr := h.Handle(t.Context(), c); herr != nil {
			t.Fatal(herr)
		}
		if want := map[bool]string{true: "token-" + device}[len(claims) > 0 && boot.boots > 0]; boot.launch != want {
			t.Errorf("up of %s (agent %v) launched with token %q, want %q", device, agent, boot.launch, want)
		}
		return claims, boot.boots > 0, text.String()
	}
	if named, derr := service.NativeDecoders(&cat)["up"](json.RawMessage(`{"target":"Demo","launch":"0123"}`)); derr == nil {
		t.Errorf("a caller's up named a launch token: %+v", named)
	}
	if claims, booted, out := launch("b", true); !booted || strings.Join(claims, ",") != "sessa:b found=false" {
		t.Errorf("an agent's up of b: claims %v, booted %v, %s", claims, booted, out)
	}
	// REVIEW-2008c N1: the claim says the device already held saved data, so the session's end leaves it
	for _, device := range []string{"persons", "later"} { // also what was saved on another iOS alone
		if claims, booted, out := launch(device, true); !booted || strings.Join(claims, ",") != "sessa:"+device+" found=true" {
			t.Errorf("an agent's up of a person's device: claims %v, booted %v, %s", claims, booted, out)
		}
	}
	if _, booted, out := launch("theirs", true); booted || !strings.Contains(out, `"refused_by":"custody"`) || !strings.Contains(out, "another agent session") {
		t.Errorf("an agent launched another session's device: booted %v, %s", booted, out)
	}
	for _, unclaimed := range []struct {
		device string
		agent  bool
	}{{"running", true}, {"auto", true}, {"b", false}} {
		if claims, booted, out := launch(unclaimed.device, unclaimed.agent); len(claims) != 0 || !booted {
			t.Errorf("up of %s (agent %v): claims %v, booted %v, %s", unclaimed.device, unclaimed.agent, claims, booted, out)
		}
	}
}

// bootedSessions answers a device's record only once a launch has booted it: the record the launch makes.
type bootedSessions struct {
	DownSessions
	boot *countedBoot
	run  string // the run the device's record names ("" for agent-1-DEVICE)
}

func (b bootedSessions) Get(_ context.Context, key string) ([]byte, bool, error) {
	if b.boot.boots <= 0 {
		return nil, false, nil
	}
	run := b.run
	if run == "" {
		run = "agent-1-" + key
	}
	return []byte(`{"id":"` + run + `","device":"` + key + `","state":"ready"}`), true, nil
}

func (bootedSessions) Changed(string) <-chan struct{} { return nil }

// REVIEW-2017 K1, K2: once the launch has answered, the claim records the run the launch made (the run the keeper downs, and
// nothing else), and a launch that failed drops its claim so the name is not held.
func TestAnAgentsUpSettlesItsClaimWithTheRunItMade(t *testing.T) {
	t.Parallel()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	reply := ports.Report{"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}
	launch := func(started ports.Launch, bootErr error, recordRun string) []string {
		t.Helper()
		boot := &countedBoot{launcherStub: &launcherStub{Runtime: &fake.Runtime{}, started: started, finish: reply, err: bootErr}}
		if bootErr != nil {
			boot.boots = -1 << 30 // a failed boot made no record
		}
		h := &Up{Runtime: boot, Sessions: bootedSessions{boot: boot, run: recordRun}}
		args, derr := service.NativeDecoders(&cat)["up"](json.RawMessage(`{"target":"Demo"}`))
		if derr != nil {
			t.Fatal(derr)
		}
		c := &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: args, Device: "b"}
		c.RunOwnerOnly, c.Session = true, "sessa"
		var settled []string
		c.SetCustody(holdingA, func(string, *agentsession.Started) error { return nil }, func(device, caller, run string) error {
			settled = append(settled, caller+":"+device+"="+run)
			return nil
		}, nil)
		if _, herr := h.Handle(t.Context(), c); herr != nil {
			t.Fatal(herr)
		}
		return settled
	}
	made := ports.Launch{Session: "agent-1-b", Device: "b", Token: json.RawMessage(`{}`)}
	if got := strings.Join(launch(made, nil, ""), ","); got != "sessa:b=agent-1-b" {
		t.Errorf("a launch that ran settled %q", got)
	}
	if got := strings.Join(launch(ports.Launch{}, errors.New("boot failed"), ""), ","); got != "sessa:b=" {
		t.Errorf("a launch that failed settled %q, want its claim dropped", got)
	}
	if got := strings.Join(launch(ports.Launch{Done: reply}, nil, ""), ","); got != "sessa:b=" {
		t.Errorf("a launch that ended at its boot (it made no run) settled %q, want its claim dropped", got)
	}
	// REVIEW-2008b L7: a person's up won the name between the claim and the launch; the device's record names the person's run
	if got := strings.Join(launch(made, nil, "person-9-b"), ","); got != "sessa:b=" {
		t.Errorf("the claim adopted a run this call did not make: %q", got)
	}
}

// An agent's device list carries usage for its own session's devices only: another session's rows are dropped before their
// usage is read, so a pinned or session-scoped caller never sees another device's cpu or memory (DESIGN-limits-usage section 4).
func TestAnAgentsDeviceListUsageIsItsOwn(t *testing.T) {
	rows := map[string]string{}
	for _, d := range []string{"a-sessa", "a-sessb", "plain"} {
		rows[d] = `{"id":"s-` + d + `","device":"` + d + `","run":"/r/` + d + `","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300}`
	}
	var asked []string
	reads := psReads(t, rows)
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.HostCPUs = func() []int { return []int{0} }
	reads.Usage = func(of lifecycle.UsageOf, _ time.Time) *lifecycle.DeviceUsage {
		asked = append(asked, of.Run)
		cpu := 1.5
		return &lifecycle.DeviceUsage{CPUS: &cpu, Source: "live"}
	}
	var buf bytes.Buffer
	c := call(&buf)
	c.Args = decoded(t, "device list", `{}`)
	c.SetCustody(holdingA, nil, nil, nil)
	c.SetShare(func() service.Limit { return service.Limit{Name: "calls", Scope: "account", Value: 12, Used: 3} })
	c.RunOwnerOnly, c.Session, c.Principal.UID = true, "sessa", 1000
	if out, err := (&Devices{Reads: reads}).Handle(context.Background(), c); err != nil || out.Err != nil {
		t.Fatalf("%v %v", err, out.Err)
	}
	var reply struct {
		Devices []struct {
			Usage  map[string]any
			Device string
		}
		Limits []service.Limit
	}
	if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
		t.Fatalf("%v %s", err, buf.String())
	}
	if len(reply.Devices) != 1 || reply.Devices[0].Device != "a-sessa" || reply.Devices[0].Usage["cpu_s"] != 1.5 {
		t.Fatalf("rows = %+v", reply.Devices)
	}
	if strings.Join(asked, " ") != "/r/a-sessa" {
		t.Fatalf("usage was read for %v", asked)
	}
	if len(reply.Limits) != 1 || reply.Limits[0] != (service.Limit{Name: "calls", Scope: "account", Value: 12, Used: 3}) {
		t.Fatalf("limits = %+v", reply.Limits) // the account's call share, as the server holds calls to it
	}
}

// `device list` takes no place of the account's calls, so none may be open while it runs: `used` is said then too, as a number.
func TestDeviceListSaysThatNoCallIsOpen(t *testing.T) {
	var buf bytes.Buffer
	c := call(&buf)
	c.Args = decoded(t, "device list", `{}`)
	c.SetShare(func() service.Limit { return service.Limit{Name: "calls", Scope: "account", Value: 8} })
	c.Principal.UID = 1000
	reads := psReads(t, nil)
	reads.BgFrozen, reads.HostCPUs = func() *lifecycle.BgPause { return nil }, func() []int { return []int{0} }
	if out, err := (&Devices{Reads: reads}).Handle(context.Background(), c); err != nil || out.Err != nil {
		t.Fatalf("%v %v", err, out.Err)
	}
	if want := `"limits":[{"name":"calls","scope":"account","value":8,"used":0}]`; !strings.Contains(buf.String(), want) {
		t.Fatalf("no %s in %s", want, buf.String())
	}
}

// The count of devices stands beside the calls, with whether the administrator opened it, for `frostline limits`.
func TestDeviceListNamesTheCountOfDevices(t *testing.T) {
	var buf bytes.Buffer
	c := call(&buf)
	c.Args = decoded(t, "device list", `{}`)
	c.SetShare(func() service.Limit { return service.Limit{Name: "calls", Scope: "account", Value: 8} })
	c.Principal.UID = 1000
	reads := psReads(t, nil)
	reads.BgFrozen, reads.HostCPUs = func() *lifecycle.BgPause { return nil }, func() []int { return []int{0} }
	reads.Most = func() load.Most { return load.Most{N: 47, Ignored: "why"} }
	if out, err := (&Devices{Reads: reads}).Handle(context.Background(), c); err != nil || out.Err != nil {
		t.Fatalf("%v %v", err, out.Err)
	}
	if want := `{"opened":false,"ignored":"why","name":"devices","scope":"account","value":47,"used":0}]`; !strings.Contains(buf.String(), want) {
		t.Fatalf("no %s in %s", want, buf.String())
	}
}

// Eight agents with one device each: an agent's list shows its own row and says how many devices the account has up, as a number
// only (what the account's run limit is set by, coderun.DevicesUp). Ended, orphaned and background devices do not count, and a
// person's list, which has every row, does not carry the number.
func TestAnAgentsDeviceListCountsTheAccountsDevicesUp(t *testing.T) {
	rows := map[string]string{
		"gone":   `{"id":"s-gone","device":"gone","state":"ended"}`,
		"lost":   `{"id":"s-lost","device":"lost","state":"ready","prefix":"/s/dn-aaaaaa/p","supervisor_pid":99,"supervisor_t":1}`,
		bgDevice: `{"id":"s-bg","device":"` + bgDevice + `","state":"ready","prefix":"/s/dn-aaaaaa/p","supervisor_pid":4242,"supervisor_t":1099.5}`,
	}
	for k := range 8 {
		d := fmt.Sprintf("a-sess%d", k)
		rows[d] = `{"id":"s-` + d + `","device":"` + d + `","state":"ready","prefix":"/s/dn-aaaaaa/p","supervisor_pid":4242,"supervisor_t":1099.5}`
	}
	list := func(agent bool) map[string]any {
		reads := psReads(t, rows)
		reads.BgFrozen = func() *lifecycle.BgPause { return nil }
		reads.HostCPUs = func() []int { return []int{0} }
		var buf bytes.Buffer
		c := call(&buf)
		c.Args = decoded(t, "device list", `{}`)
		c.SetCustody(holdingA, nil, nil, nil)
		c.RunOwnerOnly = agent
		if agent {
			c.Session = "sess3"
		}
		if out, err := (&Devices{Reads: reads}).Handle(context.Background(), c); err != nil || out.Err != nil {
			t.Fatalf("%v %v", err, out.Err)
		}
		var reply map[string]any
		if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
			t.Fatalf("%v %s", err, buf.String())
		}
		return reply
	}
	mine := list(true)
	if listed, _ := mine["devices"].([]any); len(listed) != 1 || mine["live"] != 1.0 || mine["account_live"] != 8.0 {
		t.Fatalf("the agent's list: %d rows, live %v, account_live %v; want 1, 1, 8", len(listed), mine["live"], mine["account_live"])
	}
	if person := list(false); person["live"] != 8.0 || person["account_live"] != nil {
		t.Fatalf("a person's list: live %v, account_live %v; want 8 and none", person["live"], person["account_live"])
	}
}

// Every launch marks used the sessions it starts something of, before the launch and whoever calls: a person's up of an a-ID
// too, which an agent session that ran no tool would otherwise end without a teardown (session.Store.MarkUsed). An agent's
// launch whose session cannot be marked does not launch; a person's goes on.
func TestEveryUpMarksItsSessionsUsedBeforeTheLaunch(t *testing.T) {
	t.Parallel()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	launch := func(device string, agent bool, mark error) (marks []string, booted bool) {
		t.Helper()
		reply := ports.Report{"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}
		boot := &countedBoot{launcherStub: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: reply}}}
		h := &Up{Runtime: boot, Sessions: runningSessions{}, Saved: &fakeSaved{}}
		args, derr := service.NativeDecoders(&cat)["up"](json.RawMessage(`{"target":"Demo"}`))
		if derr != nil {
			t.Fatal(derr)
		}
		c := &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: args, Device: wire.DeviceID(device)}
		if agent {
			c.RunOwnerOnly, c.Session = true, "sessa"
		}
		c.SetCustody(holdingA, func(string, *agentsession.Started) error { return nil }, nil, nil)
		c.SetUse(func(device, caller string) error {
			if boot.boots > 0 {
				t.Errorf("the mark of %s came after the launch", device)
			}
			marks = append(marks, caller+":"+device)
			return mark
		})
		if _, herr := h.Handle(t.Context(), c); herr != nil {
			t.Fatal(herr)
		}
		return marks, boot.boots > 0
	}
	readOnly := errors.New("read-only")
	if marks, booted := launch("a-idle1", false, nil); !booted || len(marks) == 0 || marks[0] != ":a-idle1" {
		t.Errorf("a person's up of a-idle1: marks %v, booted %v", marks, booted)
	}
	if marks, booted := launch("b", true, nil); !booted || len(marks) == 0 || marks[0] != "sessa:b" {
		t.Errorf("an agent's up of b: marks %v, booted %v", marks, booted)
	}
	if _, booted := launch("b", true, readOnly); booted {
		t.Error("an agent's up launched although its session could not be marked used")
	}
	if _, booted := launch("a-idle1", false, readOnly); !booted {
		t.Error("a person's up was refused for a session record it could not write")
	}
	// a person's up of a-ID whose session ended (it left unused a moment before) would start a device nothing stops
	if _, booted := launch("a-idle1", false, fmt.Errorf("%w: a-idle1", agentsession.ErrSessionEnded)); booted {
		t.Error("a person's up of an ended session's a-idle1 launched")
	}
}
