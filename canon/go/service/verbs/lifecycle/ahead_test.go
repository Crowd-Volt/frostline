package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// aheadStub is a runtime that says which steps were asked to stand ready, and when its launch was asked for.
type aheadStub struct {
	*launcherStub
	calls []string
	mu    sync.Mutex
}

func (a *aheadStub) say(what string, as ports.RunAs) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.calls = append(a.calls, strings.TrimSpace(what+" "+as.Device+" "+as.Env["FROSTLINE_X"]))
}

func (a *aheadStub) told() string {
	a.mu.Lock()
	defer a.mu.Unlock()
	got := strings.Join(a.calls, ", ")
	a.calls = nil
	return got
}

func (a *aheadStub) Prepare(as ports.RunAs, n int) { a.say(fmt.Sprintf("ready %d", n), as) }
func (a *aheadStub) Dismiss(as ports.RunAs)        { a.say("end", as) }

func (a *aheadStub) Boot(ctx context.Context, as ports.RunAs, spec *ports.BootSpec) (ports.Launch, error) {
	a.say("boot", as)
	return a.launcherStub.Boot(ctx, as, spec)
}

func (a *aheadStub) Settle(ctx context.Context, as ports.RunAs, spec *ports.BootSpec, l *ports.Launch, seen ports.Observed) (ports.Report, error) {
	a.say("settle", as)
	return a.launcherStub.Settle(ctx, as, spec, l, seen)
}

func TestALaunchFindsItsStepReadyAndLeavesNone(t *testing.T) {
	t.Parallel()
	done := ports.Report{"ok": json.RawMessage(`true`)}
	for name, tc := range map[string]struct {
		err     error
		want    string
		started ports.Launch
	}{
		"a warm phone":   {nil, "ready 1 d1 v, boot d1 v, end d1 v", ports.Launch{Done: done}},
		"a cold phone":   {nil, "ready 1 d1 v, boot d1 v, ready 1 d1 v, settle d1 v, end d1 v", ports.Launch{Session: "s1", Device: "d1", Token: json.RawMessage(`{}`)}},
		"a refused call": {stepErr("busy", "Demo is already running on this device.", nil), "ready 1 d1 v, boot d1 v, end d1 v", ports.Launch{}},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			rt := &aheadStub{launcherStub: &launcherStub{Runtime: &fake.Runtime{}, started: tc.started, err: tc.err, finish: done}}
			h := &Up{Runtime: rt, Sessions: storeKeyedSessions{live: false}, ahead: newAhead(rt)}
			var out strings.Builder
			c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &out, Device: "d1", Env: map[string]string{"FROSTLINE_X": "v"}, Args: upArgs(t)}
			if _, err := h.Handle(t.Context(), c); err != nil {
				t.Fatal(err)
			}
			if got := rt.told(); got != tc.want {
				t.Errorf("told %q, want %q", got, tc.want)
			}
		})
	}
}

// While a warm phone waits, the step of its next `up` stands ready, as the last one was asked for. It ends with the phone.
func TestTheNextStepStandsReadyWhileAWarmPhoneWaits(t *testing.T) {
	t.Parallel()
	const booting = `{"id":"s1","state":"launching","unit":"` + freezeUnit + `","standby":{"idle_s":1800}}`
	const ready = `{"id":"s1","state":"standby","standby":{"idle_s":1800,"ready_at":1700000000.1}}`
	for name, tc := range map[string]struct {
		end     string // the write after the phone is ready
		want    string
		fields  []string
		unknown bool // no launch of the device since the core started
		freezer bool
	}{
		"claimed":          {`{"id":"s1","state":"launching","standby":{"idle_s":1800,"ready_at":1700000000.1,"claimed_at":1700000001.5}}`, "ready 1 d1 v, end d1 v", []string{"state", "standby"}, false, true},
		"its time is over": {`{"id":"s1","standby":{"idle_s":1800,"ready_at":1700000000.1,"expired_at":1700000001.5}}`, "ready 1 d1 v, end d1 v", []string{"standby"}, false, true},
		"stopped":          {`{"id":"s1","stop_by":{"verb":"down"}}`, "ready 1 d1 v, end d1 v", []string{"stop_by"}, false, false},
		"another write":    {`{"id":"s1","reason":"x"}`, "ready 1 d1 v", []string{"reason"}, false, true},
		"no launch known":  {`{"id":"s1","stop_by":{"verb":"down"}}`, "", []string{"stop_by"}, true, true},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			rt := &aheadStub{}
			h := &Session{Store: &mergeStore{docs: map[string][]byte{"d1": []byte(booting)}}, State: t.TempDir(), ahead: newAhead(ahead1{rt})}
			if tc.freezer {
				h.Freezer = &freezerStub{}
			}
			if !tc.unknown {
				h.ahead.launch(ports.RunAs{Device: "d1", Env: map[string]string{"FROSTLINE_X": "v"}}, 1)()
				rt.told()
			}
			merge := freezeMerge(t, h)
			merge(`{"id":"s1","state":"launching"}`, "state")
			merge(ready, "state", "standby")
			merge(tc.end, tc.fields...)
			if got := rt.told(); got != tc.want {
				t.Errorf("told %q, want %q", got, tc.want)
			}
		})
	}
}

// ahead1 is an aheadStub without a launcher.
type ahead1 struct{ *aheadStub }

func TestARuntimeWithoutReadyStepsLaunchesAsBefore(t *testing.T) {
	t.Parallel()
	a := newAhead(&fake.Runtime{})
	if a != nil {
		t.Fatal("the fake runtime has none")
	}
	a.launch(ports.RunAs{Device: "d1"}, 1)()
	a.next(ports.RunAs{Device: "d1"})
	a.standby("d1", false, true)
}
