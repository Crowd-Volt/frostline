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
	case args.Labels != nil && *args.Labels < 0:
		return usage("--labels takes a nonnegative count")
	case args.Zoom != nil && flag(args.Image):
		return usage("choose one of --image and --zoom")
	case args.Out != nil && (*args.Out == "" || *args.Out != "-" && !filepath.IsAbs(*args.Out)):
		return usage("look --out needs an absolute caller destination, or - for stdout")
	case args.Out != nil && (args.Zoom != nil || args.Only != nil || flag(args.Raw) || flag(args.Diff)):
		return usage("look --out saves the pixels and reads nothing else: leave out --zoom, --only, --raw and --diff")
	case deref(args.Scale) == "native" && args.Out == nil && !flag(args.Image) && !flag(args.InlinePng):
		return usage("--scale native renders a picture at the app's own scale: ask for one with --image (image: true in execute) " +
			"or save it with --out PATH (--zoom is already native)")
	case flag(args.Raw) && (flag(args.Image) || args.Zoom != nil || args.Only != nil):
		return usage("--raw reads the accessibility tree itself: leave out --image, --zoom and --only")
	case flag(args.Diff) && (flag(args.Image) || args.Zoom != nil):
		return usage("choose one of --diff, --image and --zoom")
	}
	return nil
}

// AsksNative reports a look whose picture is the whole screen at the app's own scale.
func AsksNative(a *schema.LookArgs) bool {
	return deref(a.Scale) == "native" && (flag(a.Image) || flag(a.InlinePng))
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
