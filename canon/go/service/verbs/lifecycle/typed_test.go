package lifecycleverbs

import (
	"context"
	"encoding/json"
	"io"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// The seconds a person reads begin when they typed the command, also when the service got it later.
func TestAStartCountsFromTheCommand(t *testing.T) {
	t.Parallel()
	started := time.Unix(1_800_000_000, 0)
	for name, c := range map[string]struct {
		age    func(pid int32) time.Duration
		origin wire.Origin
		want   time.Duration
	}{
		"the service came late":             {age: runs(8 * time.Second), origin: wire.OriginCLI, want: 5 * time.Second}, // asked 3 s after the call
		"it had the call at once":           {age: runs(3 * time.Second), origin: wire.OriginCLI},
		"a command younger than its call":   {age: runs(time.Second), origin: wire.OriginCLI},
		"nobody knows its age":              {age: func(int32) time.Duration { return 0 }, origin: wire.OriginCLI},
		"a host that does not say":          {origin: wire.OriginCLI},
		"a caller that serves others":       {age: runs(8 * time.Second), origin: wire.OriginServe},
		"a script of an agent":              {age: runs(8 * time.Second), origin: wire.OriginCodeMode},
		"a command that did something else": {age: runs(2 * time.Hour), origin: wire.OriginCLI},
	} {
		reads := Reads{ProcessAge: c.age, Now: func() time.Time { return started.Add(3 * time.Second) }}
		call := &service.Request{Caller: service.Caller{Principal: principal.Principal{PID: 42}, Origin: c.origin}}
		if got := started.Sub(reads.typed(call, started)); got != c.want {
			t.Errorf("%s: %v before the call, want %v", name, got, c.want)
		}
	}
}

// runs is a host on which process 42 has run for age, and no other process at all.
func runs(age time.Duration) func(pid int32) time.Duration {
	return func(pid int32) time.Duration {
		if pid != 42 {
			return 0
		}
		return age
	}
}

// The line that moves goes on from the wait: it is drawn before the launch has a record, 5 s after the command and none after the call.
func TestTheMovingLineGoesOnFromTheWait(t *testing.T) {
	t.Parallel()
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	seen, now := &screen{}, time.Unix(1_800_000_000, 0)
	h := &Up{Runtime: &slowBoot{seen, "Preparing the device · 5 s", launcherStub{Runtime: &fake.Runtime{}, err: stepErr("busy", "Demo is already running on this device.", nil)}},
		Reads: Reads{ProcessAge: runs(5 * time.Second), Now: func() time.Time { return now }}}
	c := &service.Request{Caller: service.Caller{Principal: principal.Principal{PID: 42}, Origin: wire.OriginCLI}, Output: wire.OutputHuman,
		TTY: wire.TTY{Stderr: true}, Stdout: io.Discard, Stderr: seen, Args: upArgs(t)}
	if r, err := h.Handle(ctx, c); err != nil || r.Code != 4 {
		t.Fatalf("reply %+v, %v, on the screen: %q", r, err, seen.String())
	}
}

// The last line of a start includes the wait. The JSON keeps the launch's own seconds.
func TestTheLastLineOfAStartIncludesTheWait(t *testing.T) {
	t.Parallel()
	done := map[string]json.RawMessage{"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`), "app": json.RawMessage(`{"display":"Probe"}`),
		"boot": json.RawMessage(`{"first_frame":48.2}`), "up_s": json.RawMessage(`49.1`)}
	now := time.Unix(1_800_000_000, 0)
	run := func(output wire.OutputMode) string {
		var out strings.Builder
		h := &Up{Runtime: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: done}},
			Reads: Reads{ProcessAge: runs(5 * time.Second), Now: func() time.Time { return now }}}
		c := &service.Request{Caller: service.Caller{Principal: principal.Principal{PID: 42}, Origin: wire.OriginCLI}, Output: output, Stdout: &out, Stderr: &strings.Builder{}, Args: upArgs(t)}
		if r, err := h.Handle(t.Context(), c); err != nil || r.Code != 0 {
			t.Fatalf("%+v %v %q", r, err, out.String())
		}
		return out.String()
	}
	if got := run(wire.OutputHuman); !strings.HasPrefix(got, "✓ Probe is on screen  (53 s)\n") {
		t.Errorf("the last line: %s", got)
	}
	if got := run(wire.OutputJSON); !strings.Contains(got, `"first_frame":48.2`) || !strings.Contains(got, `"up_s":49.1`) {
		t.Errorf("the JSON: %s", got)
	}
}
