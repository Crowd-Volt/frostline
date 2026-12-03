package observeverbs

import (
	"context"

	"frostline/schema"
	"frostline/service"
)

// WaitScreen is the share of `wait` that reads the screen: `wait LABEL` (until a visible node has the label, or has not) and `wait
// --still` (until the screen stops changing). The lifecycle family serves the third form, `wait --for CONDITION`, and registers
// the one verb; it hands these two forms here. The share is judged as every screen read is, by the read stage as ReadRefused (the
// device's owner only): WaitReadGated is the whole of that per-form rule, and a call that is none of the forms or several fails
// closed to it.
func (v *Verbs) WaitScreen() service.Part {
	return service.Part{Is: WaitReadGated, Handle: v.serveWait, Usage: waitUsage(v)}
}

// serveWait answers the screen forms of a wait call.
func (v *Verbs) serveWait(ctx context.Context, c *service.Request) (service.Reply, error) {
	args, ok := service.TypedArguments(c.Args).(*schema.WaitArgs)
	if !ok {
		return v.begin(c, "wait").failed(fail("usage", "invalid wait arguments")), nil
	}
	shape, f := shapeOf(args)
	if f != nil {
		return v.begin(c, "wait").failed(f), nil
	}
	switch shape {
	case waitLabel:
		return v.waitFor(ctx, c)
	case waitStill:
		return v.waitStable(ctx, c)
	case waitCondition:
	}
	// a host condition is not the screen's: the lifecycle family answers it before a call gets here
	return v.begin(c, "wait").failed(fail("device-failed", "wait --for reached the screen forms")), nil
}
