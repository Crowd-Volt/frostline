package lifecycleverbs

import (
	"encoding/json"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
	"frostline/service/servicetest"
)

// TestEveryLifecycleRefusalAnswersAsItAlwaysDid pins what each refusal of the family prints and returns, whichever way the
// family builds it: a launch step's, down's, an app's, status's denial, a take's, a test run's, and the typed errors a read returns.
func TestEveryLifecycleRefusalAnswersAsItAlwaysDid(t *testing.T) {
	t.Parallel()
	fixed := time.Date(2026, 11, 30, 12, 0, 0, 0, time.UTC)
	reads := Reads{Now: func() time.Time { return fixed.Add(1234 * time.Microsecond) }}
	g := servicetest.NewGolden(t)
	classes := []string{"usage", "permission", "no-session", "session", "busy", "full", "timeout", "gone", "not-found", "launch-failed", "disk",
		"verify", "unsupported", "no-first-frame", "still", "stage", "device-failed", "tool-failed", "internal", "cleanup-failed", "ownership", "weird"}
	for _, class := range classes {
		g.Both("launch/"+class, func(c *service.Request) service.Reply {
			return reads.refuseLaunch(c, "up", fixed, cliFail(class, "That did not work.", nil))
		})
		g.Both("down/"+class, func(c *service.Request) service.Reply {
			return (&Down{Reads: reads}).refuse(c, fixed, cliFail(class, "That did not work.", nil))
		})
	}
	g.Both("launch/fields", func(c *service.Request) service.Reply {
		return reads.refuseLaunch(c, "relaunch", fixed, cliFail("busy", "Demo is already running on device a1.", map[string]any{
			"why": "One app runs per device at a time.", "next_options": []string{"frostline down", "frostline --device d2 up Demo"},
			"log": "/var/lib/frostline/runs/r1/launch.log", "next": "frostline down", "device": "a1"}))
	})
	g.Both("down/fields", func(c *service.Request) service.Reply {
		return (&Down{Reads: reads}).refuse(c, fixed, cliFail("busy", "Still stopping.", map[string]any{"why": "x", "log": "/l", "next": "frostline ps", "teardown": "partial"}))
	})
	g.Both("down/no-session", func(c *service.Request) service.Reply { return (&Down{Reads: reads}).refuse(c, fixed, noSession()) })
	g.Both("down/all-failure", func(c *service.Request) service.Reply {
		out := map[string]any{"ok": false, "devices": []string{"a1"}}
		return (&Down{Reads: reads}).refuse(c, fixed, allFailure(out, []map[string]any{{"device": "a1"}}, []map[string]any{{"pid": float64(7)}}, nil, 3))
	})
	g.Both("test/failed", func(c *service.Request) service.Reply {
		reply, err := (&Test{Reads: reads}).failed(c, fixed, map[string]any{"ok": false, "error": "test-failed", "message": "3 tests failed", "evidence": "/tmp/ev"})
		if err != nil {
			t.Fatal(err)
		}
		return reply
	})
	g.Both("test/stage", func(c *service.Request) service.Reply {
		reply, err := (&Test{Reads: reads}).refuse(c, fixed, stageRefusal("the bundle is not a test bundle"))
		if err != nil {
			t.Fatal(err)
		}
		return reply
	})
	for _, class := range []string{"usage", "permission", "stage", "busy", "not-found", "weird"} {
		g.Both("app/"+class, func(c *service.Request) service.Reply {
			reply, err := reads.refuseApp(c, "remove", fixed, &ports.AppError{Class: class, What: "no such app", Next: "frostline apps", Why: "why"}, map[string]any{"names": []string{"A"}})
			if err != nil {
				t.Fatal(err)
			}
			return reply
		})
	}
	for _, denial := range []*authz.Denial{
		{Message: "that device belongs to alice", Next: "frostline devices"},
		{Message: "no app is running", NotStarted: true},
		{Message: authz.FactErrorMessage, Next: "frostline doctor   (or ask an admin)"},
	} {
		g.Both("status-denied/"+denial.Message, func(c *service.Request) service.Reply {
			return (&Status{Reads: reads}).denied(c, denial, 1.2)
		})
	}
	g.Both("status-failure/usage", func(c *service.Request) service.Reply {
		return statusFailure(wire.CodeUsage, "status takes no arguments in the native route")
	})
	g.Both("record/no-take", func(c *service.Request) service.Reply {
		out := "/tmp/take"
		r := &recordCall{Record: &Record{Reads: reads}, c: c, args: &schema.RecordArgs{Out: &out}, started: fixed}
		return r.refuseNoTake()
	})
	g.Both("record/custody", func(c *service.Request) service.Reply {
		out := "/tmp/take"
		r := &recordCall{Record: &Record{Reads: reads}, c: c, args: &schema.RecordArgs{Out: &out}, started: fixed, echo: echoSet{}}
		return r.custodyFailure(ErrTakeSpace)
	})
	g.Both("failure/typed", func(c *service.Request) service.Reply {
		return failure(wire.CodeEvidenceUnavailable, "the up result exceeds the typed reply limit").Outcome()
	})
	g.Both("session/refusal-usage", func(c *service.Request) service.Reply { return refusal(wire.CodeUsage, errSessionUsage) })
	g.Both("session/refusal-denied", func(c *service.Request) service.Reply { return refusal(wire.CodeDenied, errSessionCaller) })
	g.Both("session/refusal-device", func(c *service.Request) service.Reply { return refusal(wire.CodeDeviceFailure, errSessionUsage) })
	g.Both("session/transition", func(c *service.Request) service.Reply {
		return transitionRefusal(&lifecycle.TransitionError{From: "ended", To: "up"})
	})
	g.Check("failure_golden.json")
}

// stepErr is a refusal as the device runtime's step answers it (the port's own error, which a verb turns into its failure).
func stepErr(class, message string, fields map[string]any) *ports.StopFailure {
	raw := make(map[string]json.RawMessage, len(fields))
	for k, v := range fields {
		raw[k] = mustRaw(v)
	}
	return &ports.StopFailure{Class: class, Message: message, Fields: raw}
}
