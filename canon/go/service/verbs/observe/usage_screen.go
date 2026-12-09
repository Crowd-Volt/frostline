package observeverbs

import (
	"path/filepath"

	"frostline/api/wire"
	"frostline/schema"
	"frostline/service"
)

// The usage checks of the screen reads the core serves itself (look), which cmd/frostline-core registers: each
// refuses what its arguments alone refuse, as no device state may answer for them first (service.Native.Usage).

// LookUsage is what look refuses of its own arguments.
func LookUsage(a service.Args) *service.Failure {
	args, ok := service.TypedArguments(a).(*schema.LookArgs)
	if !ok {
		return nil
	}
	usage := func(message string) *service.Failure { return service.FailCode(wire.CodeUsage, message) }
	switch {
	case args.Compare != nil || args.Tolerance != nil || args.Threshold != nil || args.Mask != nil || args.MaskLabel != nil || args.DiffOut != nil:
		// the front compares: a core that read the screen here would exit 0, which reads as a passed compare
		return usage("look --compare runs in the frostline command on your machine, not on the box: update it and run it again")
	case args.Labels != nil && *args.Labels < 0:
		return usage("--labels takes a nonnegative count")
	case args.Zoom != nil && flag(args.Image):
		return usage("choose one of --image and --zoom")
	case args.Out != nil && (*args.Out == "" || *args.Out != "-" && !filepath.IsAbs(*args.Out)):
		return usage("look --out needs an absolute caller destination, or - for stdout")
	case args.Out != nil && (args.Zoom != nil || args.Only != nil || flag(args.Raw) || flag(args.Diff)):
		return usage("look --out saves the pixels and reads nothing else: leave out --zoom, --only, --raw and --diff")
	case deref(args.Scale) == "native" && args.Out == nil:
		return usage("--scale native renders a PNG at the app's own scale: save it with --out PATH")
	case flag(args.Raw) && (flag(args.Image) || args.Zoom != nil || args.Only != nil):
		return usage("--raw reads the accessibility tree itself: leave out --image, --zoom and --only")
	case flag(args.Diff) && (flag(args.Image) || args.Zoom != nil):
		return usage("choose one of --diff, --image and --zoom")
	}
	return nil
}

// GiveUsage sets the usage check of the screen reads among verbs .
func GiveUsage(verbs []service.Native) {
	checks := map[string]func(service.Args) *service.Failure{"look": LookUsage}
	for i := range verbs {
		if check, ok := checks[verbs[i].Name]; ok {
			verbs[i].Usage = check
		}
	}
}
