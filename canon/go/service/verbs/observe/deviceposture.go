package observeverbs

import (
	"context"
	"encoding/json"
	"errors"
	"strconv"
	"strings"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device posture` (ios27-duo D1) folds a running dual-panel device: half grants the app's scenes one division region along the
// fold, open removes it. It is back (root ruling on DESIGN-ios27-duo.md section 0, 2026-12-13): SURFACE-V2 had removed the bare
// `posture` verb as a launch-only setting, and the founder wants foldable postures on Linux as a headline. The display host
// sends the regions as a scene-settings update and the app reads them with UIView reservedRegions(kind:): MEASURED on iOS 27.2,
// lab 3 v190 (division 0 -> 1 -> 0 live, 2 of 2).

const (
	// regionsWait is how long the display host may take to answer a scene-region request.
	regionsWait = 3 * time.Second
	dualPanel   = "dual-panel"
)

// postureSpec is the scene-region spec state grants on a screen of points: half is one division region on the vertical centre
// line (a book fold; INFERRED placement, Apple's simulator refuses iPhone Duo on 27.2), open and closed none. run.py
// scene_regions_entry uses the same rule at launch.
func postureSpec(state string, points []int) string {
	if state != "half" {
		return ""
	}
	width := strconv.FormatFloat(float64(points[0])/2, 'g', -1, 64)
	return "division:" + width + ",0,0," + strconv.Itoa(points[1])
}

// posturePlan is the spec for state on a device launched with profile (nil: the profile id names none in the kit), or the
// refusal. The panel is fixed at launch until the live panel switch lands: the inner panel (a profile with posture open) takes
// open and half, the outer (posture closed) only closed.
func posturePlan(profile *lifecycle.DeviceType, id, state string) (string, *service.Failure) {
	if state != "open" && state != "half" && state != "closed" {
		return "", fail("usage", "posture is open, half or closed").WithStep(postureNext)
	}
	if profile == nil || jsonWord(profile.Family) != dualPanel || len(profile.Points) != 2 {
		if id == "" {
			id = "this device"
		}
		return "", fail("unsupported", id+" does not fold, and no device type that folds starts yet: there is no posture to set").
			WithStep(nextstep.Words("leave the posture out: every device has one screen"))
	}
	switch launched := jsonWord(profile.Posture); {
	case launched == "open" && state != "closed":
		return postureSpec(state, profile.Points), nil
	case launched == "closed" && state == "closed":
		return "", nil
	case launched == "open":
		return "", fail("unsupported", "closing moves the app to the outer panel, which takes a new launch until the live panel "+
			"switch lands").WithStep(nextstep.Words("start the app with --device-type iphone-duo-closed"))
	default:
		return "", fail("unsupported", state+" uses the inner panel; this device was launched closed, on the outer panel").
			WithStep(nextstep.StartAgain("with --device-type iphone-duo --posture " + state))
	}
}

// jsonWord is a profile field's string value, "" when it is not one.
func jsonWord(raw json.RawMessage) string {
	var word string
	if json.Unmarshal(raw, &word) != nil {
		return ""
	}
	return word
}

// posture folds the selected device. The profile is the launch's own, named by the host's session record, never by the run's
// files, which the device can rewrite.
func (v *Verbs) posture(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device posture")
	args, ok := service.TypedArguments(c.Args).(*schema.DevicePostureArgs)
	if !ok || args.State == nil {
		return r.failed(fail("usage", "invalid device posture arguments").WithStep(postureNext)), nil
	}
	state := strings.ToLower(*args.State)
	if _, refusal := posturePlan(nil, "", state); refusal.Class == service.ClassUsage {
		return r.failed(refusal), nil // a usage error needs no device
	}
	device, refused, ok := v.sceneDevice(ctx, c, r, "device posture")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	id := device.Session().DeviceType
	profile, _, err := v.profile(id) // nil when the kit has no profile of id
	if err != nil {
		return r.failed(fail("device-failed", "the kit's device profiles could not be read: "+err.Error())), nil
	}
	spec, refusal := posturePlan(profile, id, state)
	if refusal != nil {
		return r.failed(refusal), nil
	}
	answer, err := device.SceneRegions(ctx, spec, regionsWait*time.Duration(device.TimeScale()))
	if err != nil {
		return r.failed(regionsFailure(ctx, err)), nil
	}
	if answer.Sent == 0 {
		return r.failed(fail("no-effect", "the device's display host sent the posture to none of its "+strconv.Itoa(answer.Scenes)+
			" app scenes").WithStep(nextstep.Frostline("logs", "--grep", "scene-regions"))), nil
	}
	return r.finish(newObject().set("ok", true).set("posture", state).set("regions", spec).set("scenes", answer.Sent)), nil
}

// profile is the kit's profile of id; found is false when the kit has none of that id.
func (v *Verbs) profile(id string) (profile *lifecycle.DeviceType, found bool, err error) {
	if v.Report == nil || id == "" {
		return nil, false, nil
	}
	types, err := v.Report.DeviceTypes()
	if err != nil {
		return nil, false, err
	}
	for i := range types {
		if types[i].ID == id {
			return &types[i], true, nil
		}
	}
	return nil, false, nil
}

// regionsFailure judges a request that got no answer, as locationFailure does: a torn-down device or a folder in the way of the
// request is a failure that names the way on, and a kit before the follower never answers.
func regionsFailure(ctx context.Context, err error) *service.Failure {
	if ctx.Err() != nil {
		return fail("timeout", "The request was cut off before the display host answered; the posture may already be set.").
			WithStep(nextstep.Help("device posture").Hint("it is safe to set it again"))
	}
	var read *ports.ReadError
	if errors.As(err, &read) && read.Kind == ports.ReadTimedOut {
		return fail("unsupported", "The device's display host did not answer the posture request.").WithStep(oldKitNext)
	}
	if read != nil && read.Kind == ports.ReadFailed && read.Cause != nil {
		return fail("device-failed", "The posture could not be written in the device's frames folder: "+read.Cause.Error()+".").
			WithStep(nextstep.Frostline("status").Hint("is the device still up? If it is gone, start the app again with --device-type iphone-duo"))
	}
	return readFailure(err)
}
