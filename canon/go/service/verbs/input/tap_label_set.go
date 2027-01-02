package inputverbs

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"frostline/domain/control"
	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/service"
)

const (
	// setRestMS is how long the finger stays where a drag ends, in app time, after its nudges (gesture.Rested): without it the wheel flies on.
	setRestMS = 130
	// setSettle is the longest wait for a control to come to rest after a touch, in app time: a wheel rolls to its row.
	setSettle = 2 * time.Second
	setPoll   = 30 * time.Millisecond
)

// setReply answers `tap LABEL --set VALUE`.
type setReply struct { //nolint:govet // wire key order
	OK      bool      `json:"ok"`
	Label   string    `json:"label"`
	Control string    `json:"control"`
	Value   []string  `json:"value"`
	Was     []string  `json:"was"`
	Frame   []float64 `json:"frame"`
	Touches int       `json:"touches"`
	footer
}

// bring touches the control that node stands for until it shows the value that the call asks for. Each touch is aimed by what the app's
// tree says after the one before it, and the value in the reply is the app's own, read after the last one. Nothing inside the app is changed.
func (r *labelRun) bring(ctx context.Context, w *labelView, node int) (Reply, error) {
	c, ok := control.Find(w.up, node)
	if !ok {
		return Reply{}, notTyped("usage", service.ClassUsage, nextstep.Frostline("look", "--only", "buttons").Hint("the controls on the screen, with their values"),
			"%s is no switch, slider, stepper or picker that shows its wheels: it takes no --set", observe.PyRepr(r.label))
	}
	out := &setReply{Label: r.label, Control: string(c.Kind), Was: c.Shown(), Frame: c.Frame[:]}
	width, height := w.screen.Geometry.Bounds(model.SpaceInterface)
	aim := control.New(r.set, float64(width), float64(height))
	var done sent
	for {
		next, now, unseen := r.controlAtRest(ctx, &c)
		if unseen != nil {
			return Reply{DeviceNS: done.deviceNS}, r.notSet(out, unseen.Error())
		}
		w, c = next, now
		out.Value, out.Frame = c.Shown(), c.Frame[:]
		touch, there, err := aim.Next(&c)
		switch {
		case errors.Is(err, control.ErrValue) && out.Touches == 0:
			return Reply{}, notTyped("usage", service.ClassUsage, nextstep.Help("tap"), "%s takes no --set %s: %s", observe.PyRepr(r.label), strings.Join(r.set, " --set "), control.Reason(err))
		case err != nil:
			return Reply{DeviceNS: done.deviceNS}, r.notSet(out, control.Reason(err))
		case there:
			out.OK = true
			out.end(r.o.footer(&done))
			return Reply{Body: out, DeviceNS: done.deviceNS, Text: "✓ " + pyJSON(r.label) + " is " + strings.Join(out.Value, ", ")}, nil
		}
		spent := done.deviceNS
		if done, err = r.touch(ctx, w, &touch, out.Touches); err != nil {
			return Reply{}, err
		}
		done.deviceNS += spent
		out.Touches++
	}
}

// touch sends one touch: the first is the call's own input, the others are journaled under ids of their own.
func (r *labelRun) touch(ctx context.Context, w *labelView, touch *control.Touch, n int) (sent, error) {
	g := w.screen.Geometry
	x0, y0 := g.DisplayPoint(w.screen.Orientation, touch.From[0], touch.From[1])
	x1, y1 := g.DisplayPoint(w.screen.Orientation, touch.To[0], touch.To[1])
	kind, steps, err := "tap", []gesture.Step(nil), error(nil)
	if touch.Drag {
		kind = "swipe"
		path := gesture.DragPath(x0, y0, x1, y1, 0, control.DragMS, setRestMS)
		steps, err = gesture.PlanDrag(path, float64(g.Width), float64(g.Height))
		steps = gesture.Rested(steps)
	} else {
		steps, err = pressSteps(w, x0, y0, defaultTapHoldMS)
	}
	if err != nil {
		return sent{}, asRefusal(err)
	}
	var done sent
	if n == 0 {
		r.o.options.immediate = true // what it changed is read from the control itself
		done, err = r.verbs.send(ctx, r.o, steps)
	} else {
		done, err = r.verbs.sendAlso(ctx, r.o, steps, "tap-label-set", n)
	}
	if err == nil {
		keepAction(ctx, &r.o.device.Call, kind, &[2]float64{x1, y1}, r.o.before)
	}
	return done, err
}

// controlAtRest is the control in a look at a screen that stands still, or as it is after setSettle on one that never does. The error is why
// there is none, in words for the answer.
func (r *labelRun) controlAtRest(ctx context.Context, c *control.Control) (*labelView, control.Control, error) {
	end := r.verbs.now().Add(setSettle * time.Duration(r.o.scale()))
	r.verbs.pause(ctx, setPoll*time.Duration(r.o.scale()))
	for ctx.Err() == nil && r.verbs.now().Before(end) {
		if age, told := r.obs.LastChangeAge(ctx); told && age.Seconds() >= labelQuiet && !r.obs.AnimationPending(ctx) {
			break
		}
		r.verbs.poll(ctx, r.obs, setPoll)
	}
	screen, err := r.obs.Read(ctx, true) // with the views that say nothing of themselves: a slider's thumb, a picker's cells
	switch {
	case err != nil && (ctx.Err() != nil || errors.Is(err, context.DeadlineExceeded)):
		return nil, *c, errors.New("the call's time was up")
	case err != nil:
		return nil, *c, fmt.Errorf("the screen could not be read: %w", err)
	}
	w := viewOf(&screen)
	next, ok := control.Again(w.up, c)
	if !ok {
		return nil, *c, errors.New("it was gone from the screen")
	}
	return w, next, nil
}

// notSet says that the control was touched and did not get there, with the value that it has now.
func (r *labelRun) notSet(out *setReply, why string) error {
	failed := notTyped("not-set", service.ClassFailed, nextstep.Frostline("look", "--only", "buttons").Hint("the controls on the screen, with their values"),
		"%s is %s after %d touches, not %s: %s", observe.PyRepr(r.label), strings.Join(out.Value, ", "), out.Touches, strings.Join(r.set, ", "), why)
	failed.extra = []member{{"control", out.Control}, {"value", out.Value}, {"was", out.Was}, {"touches", out.Touches}}
	return failed
}
