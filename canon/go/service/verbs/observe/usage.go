package observeverbs

import (
	"strconv"

	"frostline/schema"
	"frostline/service"
)

// The usage checks of the verbs the pipeline's read stage may refuse (service.Native.Usage): what each refuses of its own arguments
// without reading the device. The pipeline asks them before the read stage, so a wrong call is a usage error on a device nobody has
// started too. Each is the leading part of its verb's own checks, in the same order; the handler still makes them (a call that
// reaches it by hand, a test), and anything that needs the session (the time scale, the screen) stays there.

// usageOf makes a verb's Native.Usage from its argument check.
func usageOf[A any](v *Verbs, verb string, check func(*run, *A) *service.Failure) func(service.Args) *service.Failure {
	return func(a service.Args) *service.Failure {
		args, ok := any(service.TypedArguments(a)).(*A)
		if !ok {
			return nil // the handler words it
		}
		// the time scale is the session's, which a check made before the device does not have: a duration's validity does not depend on it
		return check(&run{clock: v.Clock, verb: verb, scale: 1, echo: newObject()}, args)
	}
}

// waitShape is which of wait's three forms a call is: a label on the screen, a still screen, or a host condition.
type waitShape uint8

const (
	waitLabel waitShape = iota + 1
	waitStill
	waitCondition
)

func (s waitShape) String() string {
	switch s {
	case waitLabel:
		return "label"
	case waitStill:
		return "still"
	case waitCondition:
		return "condition"
	}
	return "none"
}

// shapeOf is the form of a wait call, or a usage failure for a call that is none or several. The forms never mix: a label, --still
// and --for each name what to wait for, and each form's own options belong to it alone.
func shapeOf(a *schema.WaitArgs) (waitShape, *service.Failure) {
	label, still, cond := a.Label != nil, flag(a.Still), len(a.Cond) != 0
	forms := 0
	for _, named := range []bool{label, still, cond} {
		if named {
			forms++
		}
	}
	switch {
	case forms == 0 && a.Ms != nil:
		// `wait --ms N` alone names nothing to wait for: a script that hides this answer takes its next shot at once (the RN corpus
		// photographed Skia's SDF scene 0 s after the tap this way and filed it as a blank render, 12-07)
		ms := msWords(a.Ms)
		return 0, fail("usage", "wait --ms "+ms+" alone waits for nothing and returns at once: --ms is how long the screen must hold still. "+
			"For a fixed pause, run `sleep` in your shell; to wait until the screen holds still, add --still").
			With("next", encode("frostline wait --still --ms "+ms+"   (until the screen holds still for "+ms+" ms), or: sleep N   (a fixed pause)"))
	case forms == 0:
		return 0, fail("usage", "wait what? a LABEL, --still, or --for CONDITION").With("next", encode(`frostline wait "Done" --timeout 10   (or: wait --still, wait --for ready)`))
	case forms > 1:
		return 0, fail("usage", "wait takes one of a LABEL, --still and --for CONDITION, not several").With("next", encode("frostline wait --help"))
	case label:
		return waitLabel, nil
	case still:
		return waitStill, nil
	}
	return waitCondition, nil
}

// msWords is --ms as the caller wrote it, for a message.
func msWords(v *schema.NumberOrText) string {
	switch {
	case v.Number != nil:
		return strconv.FormatFloat(*v.Number, 'f', -1, 64)
	case v.Text != nil:
		return *v.Text
	}
	return "N"
}

// WaitReadGated reports whether a wait call reads the screen (a label or --still) and so needs the device's owner: only --for, a host
// condition that names no device's screen, does not. A call that is none of the forms is a usage failure the handler words, so it
// reads nothing and is left to the host condition's own gate. It is the whole of wait's per-shape owner rule: service.Native.ReadFor
// asks it, and every shape the rule does not list fails closed to the screen read.
func WaitReadGated(a service.Args) bool {
	args, ok := service.TypedArguments(a).(*schema.WaitArgs)
	if !ok {
		return true
	}
	shape, f := shapeOf(args)
	return f != nil || shape != waitCondition
}

// waitLabelUsage is what a label wait refuses of its own arguments.
func waitLabelUsage(r *run, a *schema.WaitArgs) *service.Failure {
	if _, f := r.duration(a.Timeout, 10, "--timeout", true, false); f != nil {
		return f
	}
	if flag(a.New) && flag(a.Gone) {
		return fail("usage", "--new checks for an appearing label, so it cannot be combined with --gone")
	}
	return stillOnly(a, "a LABEL wait")
}

// stillOnly refuses the --still options on a wait that is not one.
func stillOnly(a *schema.WaitArgs, form string) *service.Failure {
	for flagName, given := range map[string]bool{"--ms": a.Ms != nil && !isDefault(a.Ms, 1000), "--whole": flag(a.Whole), "--or-after": a.OrAfter != nil,
		"--region": len(a.Region) != 0, "--ignore": len(a.Ignore) != 0} {
		if given {
			return fail("usage", flagName+" belongs to wait --still, not "+form).With("next", encode("frostline wait --still "+flagName+" ..."))
		}
	}
	return nil
}

func isDefault(v *schema.NumberOrText, def float64) bool {
	return v != nil && v.Number != nil && *v.Number == def
}

func waitStillUsage(r *run, a *schema.WaitArgs) *service.Failure {
	if _, f := r.duration(a.Ms, 1000, "stable for", false, true); f != nil {
		return f
	}
	if _, f := r.duration(a.Timeout, 15, "--timeout", true, true); f != nil {
		return f
	}
	if a.OrAfter != nil {
		if _, f := r.duration(a.OrAfter, 0, "--or-after", true, true); f != nil {
			return f
		}
	}
	for flagName, given := range map[string]bool{"--gone": flag(a.Gone), "--contains": flag(a.Contains), "--new": flag(a.New)} {
		if given {
			return fail("usage", flagName+" belongs to wait LABEL, not wait --still").With("next", encode("frostline wait LABEL "+flagName))
		}
	}
	return nil
}

// waitUsage is wait's check of its own arguments before the device: the form, and what the form refuses of its options. The
// --for form's own checks (the condition, the timeout) are the lifecycle handler's.
func waitUsage(v *Verbs) func(service.Args) *service.Failure {
	return func(a service.Args) *service.Failure {
		args, ok := service.TypedArguments(a).(*schema.WaitArgs)
		if !ok {
			return nil // the handler words it
		}
		shape, f := shapeOf(args)
		if f != nil {
			return f
		}
		r := &run{clock: v.Clock, verb: "wait", scale: 1, echo: newObject()}
		switch shape {
		case waitLabel:
			return waitLabelUsage(r, args)
		case waitStill:
			return waitStillUsage(r, args)
		case waitCondition:
		}
		return nil
	}
}

func expectUsage(_ *run, a *schema.ExpectArgs) *service.Failure {
	want := &service.Conditions{Visible: a.Visible, Gone: a.Gone, Pixel: a.Pixel, Timeout: a.Timeout, Step: a.Step,
		Contains: flag(a.Contains), Change: flag(a.Change), Navigated: flag(a.Navigated), AllowUnread: flag(a.AllowUnread)}
	if !want.Asked() {
		return fail("usage", "expect what? --visible LABEL, --gone LABEL, --pixel X,Y=RRGGBB, --change or --navigated").With("next", encode(`frostline expect --visible "Done" --timeout 20 --step save`))
	}
	return nil
}
