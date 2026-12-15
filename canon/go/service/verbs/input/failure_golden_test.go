package inputverbs

import (
	"testing"
	"time"

	"frostline/domain/locator"
	"frostline/domain/model"
	domaintap "frostline/domain/tap"
	"frostline/service"
	"frostline/service/servicetest"
)

// TestEveryInputRefusalAnswersAsItAlwaysDid pins what each refusal of the input verbs prints and returns: the tap's failures, a
// refused call, a point off the screen, a call with no session and the outcomes of a type, a back and a call that changed nothing.
func TestEveryInputRefusalAnswersAsItAlwaysDid(t *testing.T) {
	t.Parallel()
	start := time.Now().Add(-time.Hour) // the tap's own ms is its wall time: only the shape is pinned (see servicetest)
	g := servicetest.NewGolden(t)
	g.WallClock = true
	tap := func(name string, err error) {
		g.Both(name, func(c *service.Request) service.Reply {
			c.Verb, c.RequestID = "tap", "r1"
			return writeTapFailure(c, start, err)
		})
	}
	tap("refusal/next", refusal("frostline tap --help", "tap takes %s", "X Y or REF"))
	tap("refusal/default-next", refusal("", "swipe wants four numbers"))
	tap("refusal/restart", restartFirst("d2"))
	tap("refusal/restart-solo", restartFirst(""))
	tap("refusal/screen", onScreen(model.Geometry{Width: 402, Height: 874}, [2]float64{900, 20}, [2]float64{10, 10}))
	tap("refusal/pixels", onScreen(model.Geometry{Width: 402, Height: 874}, [2]float64{900, 600}, [2]float64{1000, 700}))
	tap("outside", &domaintap.OutsideScreen{Point: model.Point{X: 500, Y: 20}, Width: 402, Height: 874})
	tap("outside-pixels", &domaintap.OutsideScreen{Point: model.Point{X: 900, Y: 600}, Width: 402, Height: 874})
	tap("stale-ref", &locator.StaleReference{Reason: "that ref is from an older screen"})
	tap("aim", errTapAim)
	tap("no-session", &TapNoSession{})
	tap("no-session-device", &TapNoSession{Device: "d2"})
	tap("other", errString("boom"))
	tap("usage-typed", model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "bad input"))
	tap("device-typed", model.Fail(model.CodeDeviceFailure, model.StagePlan, model.EffectUnknown, "the device failed"))
	g.Both("no-effect", func(c *service.Request) service.Reply {
		c.Verb, c.RequestID = "tap", "r1"
		return (&noEffect{reply: map[string]any{"screen_changed": false}, note: "the screen did not change"}).outcome(c, start)
	})
	g.Both("back/not-navigated", func(c *service.Request) service.Reply {
		c.Verb, c.RequestID = "back", "r1"
		return (&backFailure{kind: "not-navigated", class: service.ClassNotNavigated, message: "back did not leave this screen", sent: true, known: true,
			next: "frostline look"}).outcome(c, start)
	})
	g.Both("back/device-failed", func(c *service.Request) service.Reply {
		c.Verb, c.RequestID = "back", "r1"
		return (&backFailure{kind: "device-failed", class: service.ClassDeviceFailed, message: "the screen could not be read: boom"}).outcome(c, start)
	})
	g.Both("type/usage", func(c *service.Request) service.Reply {
		c.Verb, c.RequestID = "type", "r1"
		return (&typeFailure{kind: "usage", class: service.ClassUsage, next: "frostline type --help", message: "type takes TEXT"}).outcome(c, start)
	})
	g.Both("type/verify", func(c *service.Request) service.Reply {
		c.Verb, c.RequestID = "type", "r1"
		return (&typeFailure{kind: "verify", class: service.ClassVerify, message: "the field does not hold the text", applied: true}).outcome(c, start)
	})
	g.Both("type/verify-body", func(c *service.Request) service.Reply {
		// a check that failed after keys were sent answers with the whole reply: its message is the check (canary b29b0da07,
		// `type --via hid` printed a verify answer with no message)
		c.Verb, c.RequestID = "type", "r1"
		body := newFields()
		body.set("text", "hello")
		body.set("via", "hid")
		body.set("ok", false)
		body.set("error", "verify")
		body.set("check", "echo: field unavailable; input not replayed")
		return (&typeFailure{body: body, kind: "verify", class: service.ClassVerify, message: "echo: field unavailable; input not replayed",
			applied: true}).outcome(c, start)
	})
	g.Check("failure_golden.json")
}

type errString string

func (e errString) Error() string { return string(e) }
