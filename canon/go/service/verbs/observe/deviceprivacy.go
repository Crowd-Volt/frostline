package observeverbs

import (
	"context"
	"errors"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device privacy grant|revoke|reset BUNDLE SERVICE`: one privacy permission of the app that is up, as `xcrun simctl privacy` sets
// one on a simulator. The display host makes the change where the device keeps that answer: the TCC service for the TCC
// permissions (the device's tccd, or the display host's own TCC service when that one runs), the notification settings for
// notifications, locationd for the place: location is "while using the app", location-always "always". grant is allowed, revoke is
// denied, reset is not determined (the app's next request prompts again). "all" sets location, never location-always.

// privacyWait is how long the display host may take to set every service of one request ("all" is fourteen, and the first question for the place may have to start locationd).
const privacyWait = 10 * time.Second

// privacyActions are `device privacy`'s changes (verbs.json's PrivacyAction).
func privacyActions() []string { return []string{"grant", "revoke", "reset"} }

// privacyServices are the services `device privacy` sets, "all" first (verbs.json's PrivacyService).
func privacyServices() []string {
	return []string{"all", "calendar", "camera", "contacts", "location", "location-always", "media-library", "microphone", "motion",
		"notifications", "photos", "photos-add", "reminders", "siri", "speech", "tracking"}
}

// privacy sets one privacy permission of the app that is up.
func (v *Verbs) privacy(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device privacy")
	args, ok := service.TypedArguments(c.Args).(*schema.DevicePrivacyArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device privacy arguments")), nil
	}
	usage := func(message string) service.Reply {
		return r.failed(fail("usage", message).WithStep(nextstep.Help("device privacy")))
	}
	if args.Change == nil || !slices.Contains(privacyActions(), *args.Change) {
		return usage("device privacy takes grant, revoke or reset first: device privacy grant org.example.app camera"), nil
	}
	if args.Bundle == nil || !pushBundle.MatchString(*args.Bundle) {
		return usage("device privacy takes the app's bundle id (letters, digits, '.' and '-'): device privacy " + *args.Change +
			" org.example.app camera"), nil
	}
	if args.Service == nil || !slices.Contains(privacyServices(), *args.Service) {
		return usage("device privacy sets one of: " + strings.Join(privacyServices(), ", ")), nil
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device privacy")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	session := device.Session()
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, record)), nil
	}
	if session.BundleID != *args.Bundle {
		return r.failed(fail("usage", "device privacy sets a permission of the app that is up, "+strconv.Quote(session.BundleID)+
			", not "+strconv.Quote(*args.Bundle)).WithStep(forShownApp(&session, func(bundle string) nextstep.Step {
			words := []string{"device", "privacy", *args.Change, bundle, *args.Service}
			return nextstep.Frostline(words...)
		}))), nil
	}
	state, err := device.Privacy(ctx, *args.Change, *args.Bundle, *args.Service, privacyWait)
	if err != nil {
		return r.failed(privacyFailure(ctx, err)), nil
	}
	services := []string{*args.Service}
	if *args.Service == "all" {
		services = slices.DeleteFunc(privacyServices()[1:], func(name string) bool { return name == "location-always" })
	}
	others := "" // for "all", what a failure leaves: the host tries every service
	if len(services) > 1 {
		others = " The host tried each of the others too and names only the first that failed: check them before relying on them."
	}
	switch state.Outcome {
	case "done": // "all" names what it left out: the location, for an app that declares no use of it
		services = slices.DeleteFunc(services, func(name string) bool { return len(services) > 1 && name == state.Service })
	case "no-tcc":
		return r.failed(fail("unsupported", "No TCC service runs on this device, so "+privacyServiceName(state.Service)+
			" cannot be set."+others).WithStep(startAgain.Hint("a plain launch, without --variant, hosts TCC"))), nil
	case "not-running": // the display host's own check: no app of that bundle runs on the device (yet)
		return r.failed(fail("device-failed", "The display host does not run "+strconv.Quote(*args.Bundle)+" yet, so it set "+
			"nothing.").WithStep(nextstep.Frostline("look").Hint("set it again once the app is up"))), nil
	case "no-locationd":
		return r.failed(fail("unsupported", "No location service runs on this device, so "+privacyServiceName(state.Service)+
			" cannot be set. A device hosts one for an app whose Info.plist declares its use of the location "+
			"(NSLocationWhenInUseUsageDescription); iOS gives it to no other app."+others).
			WithStep(startAgain.Hint("a plain launch of an app that declares it, without --variant"))), nil
	case "no-engine":
		return r.failed(fail("unsupported", "This device's display host does not host the notification settings, so "+
			"notifications cannot be set."+others)), nil
	case "unsupported":
		return r.failed(fail("unsupported", "This device's runtime has no way to set "+privacyServiceName(state.Service)+
			"."+others)), nil
	default: // failed, malformed, or a word this core does not know
		message := "The display host did not set " + privacyServiceName(state.Service) + " (outcome " + strconv.Quote(state.Outcome) + ")."
		if state.Outcome == "failed" { // the host tried them all; a malformed or unknown answer says nothing of the others
			message += others
		}
		return r.failed(fail("device-failed", message)), nil
	}
	if err := device.Check(ctx); err != nil {
		return r.failed(readFailure(err)), nil
	}
	out := newObject().set("ok", true).set("change", *args.Change).set("bundle", *args.Bundle).set("services", services)
	if *args.Change == "revoke" {
		r.way(out, nextstep.Frostline("relaunch").Hint("the app reads it on its next check; iOS also ends the app on a revoke, Frostline "+
			"does not: relaunch for a cold start"))
	}
	return r.finish(out), nil
}

// privacyServiceName is the service a host's answer names, for a message.
func privacyServiceName(service string) string {
	if service == "" {
		return "the permission"
	}
	return strconv.Quote(service)
}

// privacyFailure judges a request that got no answer, as pushFailure does: a cut-off call may have set the permission, and a kit
// before the follower never answers.
func privacyFailure(ctx context.Context, err error) *service.Failure {
	if ctx.Err() != nil {
		return fail("timeout", "The request was cut off before the display host answered; the permission may already be set.").
			WithStep(nextstep.Help("device privacy").Hint("it is safe to set it again"))
	}
	var read *ports.ReadError
	if errors.As(err, &read) && read.Kind == ports.ReadTimedOut {
		return fail("unsupported", "The device's display host did not answer the privacy request.").WithStep(oldKitNext)
	}
	return readFailure(err)
}
