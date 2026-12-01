package observeverbs

import (
	"path/filepath"

	"frostline/api/wire"
	"frostline/schema"
	"frostline/service"
)

// The usage checks of the screen reads the core serves itself (look, screenshot, ui-tree), which cmd/frostline-core registers: each
// refuses what its arguments alone refuse, as the read gate must not answer for them first (service.Native.Usage).

// LookUsage is what look refuses of its own arguments.
func LookUsage(a service.Args) *service.Failure {
	args, ok := service.TypedArguments(a).(*schema.LookArgs)
	switch {
	case !ok:
		return nil
	case args.Labels != nil && *args.Labels < 0:
		return service.FailCode(wire.CodeUsage, "--labels takes a nonnegative count")
	case args.Zoom != nil && flag(args.Image):
		return service.FailCode(wire.CodeUsage, "choose one of --image and --zoom")
	}
	return nil
}

// ScreenshotUsage is what screenshot refuses of its own arguments.
func ScreenshotUsage(a service.Args) *service.Failure {
	args, ok := service.TypedArguments(a).(*schema.ScreenshotArgs)
	switch {
	case !ok:
		return nil
	case args.Path != nil && *args.Path != "" && *args.Path != "-" && !filepath.IsAbs(*args.Path):
		return service.FailCode(wire.CodeUsage, "screenshot needs an absolute caller destination")
	case args.Scale != nil && (*args.Scale < 1 || *args.Scale > 3):
		return service.FailCode(wire.CodeUsage, "screenshot scale must be 1, 2 or 3")
	}
	return nil
}

// GiveUsage sets the usage check of the screen reads among verbs (ui-tree has nothing to refuse before the device).
func GiveUsage(verbs []service.Native) {
	checks := map[string]func(service.Args) *service.Failure{"look": LookUsage, "screenshot": ScreenshotUsage, "ui-tree": service.NoUsage}
	for i := range verbs {
		if check, ok := checks[verbs[i].Name]; ok {
			verbs[i].Usage = check
		}
	}
}
