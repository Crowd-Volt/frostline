package observeverbs

import (
	"math"

	"frostline/domain/observe"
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

func waitForUsage(r *run, a *schema.WaitForArgs) *service.Failure {
	if _, f := r.duration(a.Timeout, 10, "--timeout", true, false); f != nil {
		return f
	}
	if flag(a.New) {
		if flag(a.IncludeTyped) {
			return fail("usage", "--new and --include-typed cannot be combined")
		}
		if flag(a.Gone) {
			return fail("usage", "--new checks for an appearing label; use --appear-within with --gone")
		}
	}
	if _, f := r.duration(a.StillFor, 0, "--still-for", true, false); f != nil {
		return f
	}
	if a.AppearWithin != nil {
		if !flag(a.Gone) {
			return fail("usage", "--appear-within is for a --gone wait")
		}
		_, f := r.duration(&schema.NumberOrText{Text: a.AppearWithin}, 0, "--appear-within", true, false)
		return f
	}
	return nil
}

func waitStableUsage(r *run, a *schema.WaitStableArgs) *service.Failure {
	if _, f := r.duration(a.Ms, 1000, "stable for", false, true); f != nil {
		return f
	}
	if _, f := r.duration(a.Timeout, 15, "--timeout", true, true); f != nil {
		return f
	}
	if a.OrAfter != nil {
		_, f := r.duration(a.OrAfter, 0, "--or-after", true, true)
		return f
	}
	return nil
}

func (v *Verbs) findUsage(r *run, a *schema.FindArgs) *service.Failure {
	if pages := min(max(deref64(a.Scroll), 0), observe.ScrollMaxPages); pages > 0 && v.Pages == nil && !flag(a.Unique) {
		return fail("usage", "find --scroll moves the screen, and this core has no swipe to move it with yet").With("next", encode("frostline swipe, then frostline find LABEL"))
	}
	_, f := r.duration(a.Wait, 0, "--wait", true, true)
	return f
}

func expectUsage(_ *run, a *schema.ExpectArgs) *service.Failure {
	want := &service.Conditions{Visible: a.Visible, Gone: a.Gone, Pixel: a.Pixel, Timeout: a.Timeout, Step: a.Step,
		Contains: flag(a.Contains), Change: flag(a.Change), Navigated: flag(a.Navigated)}
	if !want.Asked() {
		return fail("usage", "expect what? --visible LABEL, --gone LABEL, --pixel X,Y=RRGGBB, --change or --navigated").With("next", encode(`frostline expect --visible "Done" --timeout 20 --step save`))
	}
	return nil
}

func audioUsage(r *run, a *schema.AudioArgs) *service.Failure {
	window := 1.0
	if a.Window != nil {
		window = *a.Window
	}
	if math.IsNaN(window) || window <= 0 || window > 3600 {
		return fail("usage", "--window must be a number of seconds above 0 and at most 3600").With("next", encode("frostline audio --window 1"))
	}
	fps := int64(60)
	if a.Fps != nil {
		fps = *a.Fps
	}
	if fps < 1 || fps > 240 {
		return fail("usage", "--fps must be between 1 and 240").With("next", encode("frostline audio --mux TAKE --out FILE.mp4 --fps 60"))
	}
	return nil
}
