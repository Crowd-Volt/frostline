package observeverbs

import (
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/service"
	"frostline/service/authz"
	"frostline/service/servicetest"
)

// stepClock is a clock that has moved 1.234 ms by the time a call ends.
func stepClock() Clock {
	t := time.Date(2026, 11, 30, 12, 0, 0, 0, time.UTC)
	reads := 0
	return Clock{Now: func() time.Time {
		reads++
		if reads == 1 {
			return t
		}
		return t.Add(1234 * time.Microsecond)
	}}
}

// TestEveryObserveRefusalAnswersAsItAlwaysDid pins what each refusal of the family prints and returns: the object, the exit, the wire
// error and the call-log row, for every error name and every kind of failed read.
func TestEveryObserveRefusalAnswersAsItAlwaysDid(t *testing.T) {
	t.Parallel()
	g := servicetest.NewGolden(t)
	run := func(name string, f func() *service.Failure) {
		g.Both(name, func(c *service.Request) service.Reply {
			c.Verb = "look"
			v := &Verbs{Clock: stepClock()}
			return v.begin(c, "look").failed(f())
		})
	}
	for _, kind := range []string{"usage", "permission", "no-session", "stale-session", "busy", "full", "timeout", "gone", "not-found", "unsupported",
		"no-first-frame", "launch-failed", "disk", "verify", "internal", "ambiguous", "audit", "expectation", "device-failed", "evidence-unavailable",
		"tool-failed", "weird"} {
		run("kind/"+kind, func() *service.Failure { return fail(kind, "That did not work.") })
	}
	run("fields", func() *service.Failure {
		return fail("not-found", "no label LOGIN").With("why", encode("x")).With("count", encode(3)).With("labels", encode([]string{"a", "b"})).With("next", encode("frostline ui-tree"))
	})
	run("after", func() *service.Failure {
		f := fail("expectation", "the screen did not show LOGIN")
		f.After = []string{"  Saw:   Home", "  Saw:   Settings"}
		return f
	})
	run("gate/denied", func() *service.Failure { return denial(&authz.Denial{Message: "that device belongs to alice"}) })
	run("gate/not-started", func() *service.Failure { return denial(&authz.Denial{Message: "no app is running", NotStarted: true}) })
	run("gate/fact", func() *service.Failure {
		return denial(&authz.Denial{Message: authz.FactErrorMessage, Next: "frostline doctor   (or ask an admin)"})
	})
	for _, read := range []struct {
		err  error
		name string
	}{
		{nil, "read/none"},
		{errString("boom"), "read/plain"},
		{&ports.ReadError{Kind: ports.ReadNoSocket}, "read/no-socket"},
		{&ports.ReadError{Kind: ports.ReadRelaunching}, "read/relaunch"},
		{&ports.ReadError{Kind: ports.ReadNoSession}, "read/no-session"},
		{&ports.ReadError{Kind: ports.ReadStale}, "read/stale"},
		{&ports.ReadError{Kind: ports.ReadTimedOut}, "read/timed-out"},
		{&ports.ReadError{Kind: ports.ReadFailed}, "read/failed"},
		{&ports.ReadError{Kind: ports.ReadStalled, State: "no-pickup", WaitedMS: 4100}, "read/no-pickup"},
		{&ports.ReadError{Kind: ports.ReadStalled, State: "blocked", WaitedMS: 4100}, "read/blocked"},
		{&ports.ReadError{Kind: ports.ReadStalled, State: "queued", WaitedMS: 4100}, "read/queued"},
		{&ports.ReadError{Kind: ports.ReadStalled, State: "walking", WaitedMS: 4100}, "read/walking"},
		{&ports.ReadError{Kind: ports.ReadStalled, State: "walking", WaitedMS: 4100, HasQueued: true, QueuedMS: 1500}, "read/walking-q"},
	} {
		run(read.name, func() *service.Failure { return readFailure(read.err) })
	}
	g.Run("typed", wire.OutputJSON, func(c *service.Request) service.Reply {
		c.Verb, c.Reply = "look", wire.ReplyTyped
		return (&Verbs{Clock: stepClock()}).begin(c, "look").failed(fail("timeout", "late"))
	})
	g.Both("opened/denied", func(c *service.Request) service.Reply {
		c.Commit = func() error { return errString("changed") }
		_, out, _ := (&Verbs{Clock: stepClock()}).opened(t.Context(), c, nil, "look")
		return out
	})
	g.Check("failure_golden.json")
}

type errString string

func (e errString) Error() string { return string(e) }
