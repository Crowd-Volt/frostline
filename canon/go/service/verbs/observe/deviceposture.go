package observeverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device posture` folds a running phone with two screens (a dual-panel device type): closed lights the outer screen, half and open the
// inner one. The app keeps running: the display host moves its scenes to the lit screen in one settings update each, as a device does,
// and half also grants the scene regions along the fold (UIView reservedRegions(kind:)). What each posture is stands in the device
// type's profile. The answer comes when the app has taken the screen and the phone's picture is that screen's.

const (
	// postureWait is how long the display host may take to answer: 8 s for the apps and 2 s for the picture (host_scene.m), and some
	// for the way.
	postureWait = 13 * time.Second
	dualPanel   = "dual-panel"
)

// posturePlan is the posture for state on a device launched with profile (nil: the profile id names none in the kit), or the refusal.
func posturePlan(profile *lifecycle.DeviceType, id, app, state string) (lifecycle.Posture, *service.Failure) {
	if state != "open" && state != "half" && state != "closed" {
		return lifecycle.Posture{}, fail("usage", "posture is open, half or closed").WithStep(postureNext)
	}
	if profile != nil && jsonWord(profile.Family) == dualPanel {
		for _, posture := range profile.Postures {
			if posture.Name == state {
				return posture, nil
			}
		}
	}
	if id == "" {
		id = "this device"
	}
	return lifecycle.Posture{}, fail("unsupported", id+" has one screen. The iPhone Duo is the phone that folds.").
		WithStep(foldsNext(app))
}

// foldsNext starts app on a phone that folds, beside the one that does not. `up` says itself how that phone's iOS is set up, when it is not.
func foldsNext(app string) nextstep.Step {
	if !nextstep.IsName(app) {
		return nextstep.Words("start the app on a phone of its own, with --device-type iphone-duo --runtime 27.2-duo")
	}
	return nextstep.Frostline("--device", "duo", "up", app, "--device-type", "iphone-duo", "--runtime", "27.2-duo").Hint("on a phone of its own beside this one")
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
	if _, refusal := posturePlan(nil, "", "", state); refusal.Class == service.ClassUsage {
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
	posture, refusal := posturePlan(profile, id, device.Session().Name, state)
	if refusal != nil {
		return r.failed(refusal), nil
	}
	// Who watches the phone sees it fold: a person's hand on a page asks for it (review/live), a recording is there to show it. Who only
	// wants the other screen gets it at once.
	posture.Motion = args.Motion != nil && *args.Motion || v.Recorded != nil && v.Recorded(model.DeviceID(c.Device))
	answer, err := device.Posture(ctx, posture, postureWait*time.Duration(device.TimeScale()))
	var read *ports.ReadError
	if errors.As(err, &read) && read.Kind == ports.ReadAppEnded {
		session := device.Session()
		return r.failed(urlAppGone(&session, nil)), nil
	}
	if err != nil {
		return r.failed(postureFailure(ctx, err)), nil
	}
	if refusal = postureShort(answer, posture); refusal != nil {
		return r.failed(refusal), nil
	}
	screen, regions := postureSeen(posture, answer.Orientation)
	return r.finish(newObject().set("ok", true).set("posture", state).set("screen", screen).set("regions", regions).
		set("scenes", answer.Applied)), nil
}

// postureSeen is the screen and the fold as the app has them, in the points `look` and `tap` use: the screen turned as the app stands on
// it, and the fold as "division:X,Y,W,H" while the phone is half open, else "".
func postureSeen(posture lifecycle.Posture, stands model.Orientation) (screen [2]int, regions string) {
	screen = posture.Points
	glass := model.Geometry{Width: int64(screen[0]), Height: int64(screen[1])}
	if stands == model.LandscapeLeft || stands == model.LandscapeRight {
		screen = [2]int{int(glass.Height), int(glass.Width)}
	}
	for region := range strings.SplitSeq(posture.Regions, ";") {
		numbers, isFold := strings.CutPrefix(region, "division:")
		numbers, name, _ := strings.Cut(numbers, ":")
		var at [4]float64
		if n, _ := fmt.Sscanf(numbers, "%g,%g,%g,%g", &at[0], &at[1], &at[2], &at[3]); !isFold || n != len(at) || strings.HasPrefix(name, "-") {
			continue
		}
		at = glass.InterfaceBox(stands, at[0], at[1], at[2], at[3])
		regions = fmt.Sprintf("division:%g,%g,%g,%g", at[0], at[1], at[2], at[3])
	}
	return screen, regions
}

// postureShort says what is missing in an answer: nil when every scene of the app took the screen and its picture is shown. With no app
// scene on the phone nothing is missing: the next app starts on the screen.
func postureShort(answer ports.PostureState, posture lifecycle.Posture) *service.Failure {
	size, _ := postureSeen(posture, answer.Orientation)
	screen := strconv.Itoa(size[0]) + " x " + strconv.Itoa(size[1])
	switch {
	case answer.Error == "malformed" || answer.Error == "regions":
		return fail("unsupported", "The device's display host does not read this posture: it is of another build of the kit.").WithStep(oldKitNext)
	case answer.Failed > 0:
		return fail("no-effect", "The phone is folded, but "+strconv.Itoa(answer.Failed)+" of the app's "+strconv.Itoa(answer.Scenes)+
			" scenes did not take the "+screen+" screen.").WithStep(nextstep.Frostline("logs", "--grep", "frostline-posture"))
	case answer.Error == "no-answer" || answer.Applied < answer.Sent:
		return fail("timeout", "The phone is folded, but the app has not taken the "+screen+" screen after "+answer.Took.Round(time.Second).String()+
			": it is busy or it hangs.").WithStep(nextstep.Frostline("look"))
	case answer.Sent > 0 && !answer.Shown:
		return fail("timeout", "The app took the "+screen+" screen, but it has drawn no picture for it yet.").WithStep(nextstep.Frostline("look"))
	}
	return nil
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

// postureFailure judges a request that got no answer, as locationFailure does: a torn-down device or a folder in the way of the
// request is a failure that names the way on. No answer is no old kit: a kit from before the fold starts no phone with two screens. The host
// answers one request after the other, each as long as the app lets it wait.
func postureFailure(ctx context.Context, err error) *service.Failure {
	if ctx.Err() != nil {
		return fail("timeout", "The request was cut off before the display host answered; the phone may already be folded.").
			WithStep(nextstep.Help("device posture").Hint("it is safe to ask again"))
	}
	var read *ports.ReadError
	if errors.As(err, &read) && read.Kind == ports.ReadTimedOut {
		return fail("timeout", "The phone did not answer in time: it is still busy with an earlier fold, or its app hangs. It may fold yet.").WithStep(nextstep.Frostline("look"))
	}
	if read != nil && read.Kind == ports.ReadFailed && read.Cause != nil {
		return fail("device-failed", "The posture could not be written in the device's frames folder: "+read.Cause.Error()+".").
			WithStep(nextstep.Frostline("status").Hint("is the device still up? If it is gone, start the app again with --device-type iphone-duo"))
	}
	return readFailure(err)
}
