package inputverbs

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/domain/locator"
	"frostline/domain/logs"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	domaintap "frostline/domain/tap"
	"frostline/service"
	"frostline/service/servicetest"
	tapservice "frostline/service/tap"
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
	tap("refusal/next", refusal(nextstep.Help("tap"), "tap takes %s", "X Y or REF"))
	tap("refusal/default-next", refusal(nextstep.Step{}, "swipe wants four numbers"))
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
	said, fields := logs.NoSession([]byte(`{"id":"s1","state":"ended","reason":"down","run":"r1","app":{"display":"My App"}}`), "ended", false, "d2")
	tap("no-session-ended", &TapNoSession{Device: "d2", Message: said, Fields: fields})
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
			next: nextstep.Frostline("look")}).outcome(c, start)
	})
	g.Both("back/device-failed", func(c *service.Request) service.Reply {
		c.Verb, c.RequestID = "back", "r1"
		return (&backFailure{kind: "device-failed", class: service.ClassDeviceFailed, message: "the screen could not be read: boom"}).outcome(c, start)
	})
	g.Both("tap/not-found", func(c *service.Request) service.Reply {
		// a person at a terminal reads words, as after every other command; a pipe and --json get the object
		c.Verb, c.RequestID, c.Device = "tap", "r1", "d2"
		return notTyped("not-found", service.ClassNotFound, notThere("Don't Allow", false), "no visible node labelled %s", "'Don't Allow'").outcome(c, start)
	})
	g.Both("tap/gone", func(c *service.Request) service.Reply {
		c.Verb, c.RequestID, c.Device = "tap", "r1", "d2"
		return tapGone(c, start, &tapservice.AppExit{PID: 7, Record: json.RawMessage(`{"pid":7,"exit_status":3}`)})
	})
	g.Both("type/usage", func(c *service.Request) service.Reply {
		c.Verb, c.RequestID = "type", "r1"
		return (&typeFailure{kind: "usage", class: service.ClassUsage, next: nextstep.Help("type"), message: "type takes TEXT"}).outcome(c, start)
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

func TestPixelsOfAnIPadsPictureAreDividedByItsOwnTwo(t *testing.T) {
	for _, side := range []bool{false, true} {
		screen, from, to, want := model.Geometry{Width: 820, Height: 1180}, [2]float64{1400, 2000}, [2]float64{1400, 400}, "700 1000 700 200"
		if side {
			screen.Orientation, from, to, want = model.LandscapeLeft, [2]float64{2000, 1400}, [2]float64{400, 1400}, "1000 700 200 700"
		}
		err := onScreen(screen, from, to)
		if err == nil || !strings.Contains(err.Error(), "pixels of a 2x picture; in points they are "+want) {
			t.Errorf("swipe, on its side %t: %v", side, err)
		}
		width, height := screen.Bounds(model.SpaceInterface)
		var reply tapLegacyError
		setOutsideScreenReply(&reply, &domaintap.OutsideScreen{Point: model.Point{X: from[0], Y: from[1]}, Width: int64(width), Height: int64(height)}, "d1")
		first := strings.Join(strings.Fields(want)[:2], " ")
		if reply.Next != "frostline --device d1 tap "+first || reply.Hint != "the pixels divided by 2; look gives points" {
			t.Errorf("tap, on its side %t: %+v", side, reply.Said)
		}
	}
}
