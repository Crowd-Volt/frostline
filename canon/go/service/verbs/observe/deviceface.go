package observeverbs

import (
	"context"
	"errors"
	"slices"
	"strconv"
	"time"

	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device face-id enroll|unenroll|match|no-match|status`: who stands in front of the device, as the Simulator's Features > Face ID menu says
// it. An app that asks for a face gets iOS's own sheet; match and no-match are what the sensor sees while that sheet asks, and iOS decides
// the rest. An iPad has Touch ID: the same words, with a finger. Nobody is enrolled on a new device, so iOS tells an app that no face is enrolled, until enroll.

const (
	faceWait     = 10 * time.Second // for one answer of the display host, which shows a face to a new sheet for up to 2.4 s (host_scene.m CVFaceShow)
	faceSheet    = 10 * time.Second // --wait's default: how long match and no-match wait for an app to ask
	faceSheetMax = 120.0            // seconds, --wait's most
)

// faceChanges are `device face-id`'s words (verbs.json's FaceIdAction).
func faceChanges() []string { return []string{"enroll", "unenroll", "match", "no-match", "status"} }

// faceID enrolls a face, or shows the device one.
func (v *Verbs) faceID(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device face-id")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceFaceIdArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device face-id arguments")), nil
	}
	usage := func(message string) service.Reply {
		return r.failed(fail("usage", message).WithStep(nextstep.Help("device face-id")))
	}
	if args.Change == nil || !slices.Contains(faceChanges(), *args.Change) {
		return usage("device face-id takes enroll, unenroll, match, no-match or status: device face-id match"), nil
	}
	change, shows, sheet := *args.Change, *args.Change == "match" || *args.Change == "no-match", faceSheet
	if args.Wait != nil {
		if !shows || *args.Wait < 0 || *args.Wait > faceSheetMax {
			return usage("--wait is for match and no-match: 0 to " + strconv.Itoa(faceSheetMax) + " seconds for an app to ask"), nil
		}
		sheet = time.Duration(*args.Wait * float64(time.Second))
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device face-id")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	session := device.Session()
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, record)), nil
	}
	state, err := device.Face(ctx, change, sheet, faceWait)
	if err != nil {
		return r.failed(faceFailure(ctx, err)), nil
	}
	if failure := faceOutcome(change, sheet, &state); failure != nil {
		return r.failed(failure), nil
	}
	if err := device.Check(ctx); err != nil {
		return r.failed(readFailure(err)), nil
	}
	out := newObject().set("ok", true).set("change", change).set("enrolled", state.Enrolled).set("asking", state.Asking)
	if step, ok := faceNext(change, &state); ok {
		r.way(out, step)
	}
	return r.finish(out), nil
}

// faceOutcome judges the display host's answer: nil when the device took the word.
func faceOutcome(change string, sheet time.Duration, state *ports.FaceState) *service.Failure {
	switch {
	case state.Outcome == "done":
		return nil
	case state.Outcome == "not-asked" && !state.Enrolled:
		return fail("not-found", "No app asks for Face ID, and no face is enrolled: iOS tells the app so (LAError -7) and shows no sheet.").
			WithStep(nextstep.Frostline("device", "face-id", "enroll").Hint("then let the app ask again"))
	case state.Outcome == "not-asked":
		return fail("not-found", "No app asked for Face ID within "+strconv.FormatFloat(sheet.Seconds(), 'g', -1, 64)+" s, so no face was shown.").
			WithStep(nextstep.Frostline("look").Hint("do what makes the app ask, then show the face again"))
	default: // failed, malformed, or a word this core does not know
		return fail("device-failed", "The display host did not take "+strconv.Quote(change)+" (outcome "+strconv.Quote(state.Outcome)+").")
	}
}

// faceNext is what the caller does next, when it is not plain.
func faceNext(change string, state *ports.FaceState) (nextstep.Step, bool) {
	switch {
	case change == "enroll" && !state.Asking:
		return nextstep.Frostline("device", "face-id", "match").Hint("once the app asks; no-match for the wrong face"), true
	case change == "no-match":
		return nextstep.Frostline("look").Hint("the sheet says that it did not recognize the face (on an iPad the finger): tap one of its buttons, as a person would"), true
	case state.Asking && change != "unenroll":
		return nextstep.Frostline("device", "face-id", "match").Hint("an app asks for Face ID now; no-match for the wrong face"), true
	}
	return nextstep.Step{}, false
}

// faceFailure judges a request that got no answer, as privacyFailure does.
func faceFailure(ctx context.Context, err error) *service.Failure {
	if ctx.Err() != nil {
		return fail("timeout", "The request was cut off before the display host answered; the device may already have taken it.").
			WithStep(nextstep.Frostline("device", "face-id", "status"))
	}
	var read *ports.ReadError
	if errors.As(err, &read) && read.Kind == ports.ReadTimedOut {
		return fail("unsupported", "The device's display host did not answer the Face ID request.").WithStep(oldKitNext)
	}
	return readFailure(err)
}
