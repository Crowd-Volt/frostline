package lifecycleverbs

import (
	"cmp"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"sync"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/schema"
	"frostline/service"
)

// runtimeChoice is `up --runtime R` before anything starts (DESIGN-ios27-runtime §2 R1c). It resolves R, a version, build,
// descriptor key or setup key, to one of the kit's runtimes and puts its setup key in a.Runtime, which the launch turns into the
// variant token runtime.<setup key>. The kit's default runtime leaves a.Runtime nil, so that launch is the one with no --runtime.
// It refuses, with what to run next: a runtime the kit lacks; a partial runtime, which the kit holds as data only; an opt-in
// runtime this box has not derived for this kit; a device type whose iOS floor is above the runtime; one that folds, and --posture, on
// every runtime (foldRefusal). No other runtime stands in for the one named. A runtime. token in --variant is refused: --runtime is the one
// way to choose. nil: launch.
func (r *Reads) runtimeChoice(a *schema.UpArgs) *service.Failure {
	for _, tok := range variantTokens(deref(a.Variant)) {
		if strings.HasPrefix(tok, "runtime.") {
			return cliFail("usage", "--variant takes no runtime. token: the runtime is chosen with --runtime.", map[string]any{
				"next": nextstep.Frostline("setup", "--list").Hint("it names the runtimes: give the up one of them with --runtime")})
		}
	}
	if r.Types != nil { // two rules below ask for the types: one read serves both
		once := *r
		once.Types = sync.OnceValues(r.Types)
		r = &once
	}
	if f := r.foldRefusal(a); f != nil {
		return f
	}
	if a.Runtime == nil {
		return r.typeOnDefault(a)
	}
	want := strings.TrimSpace(*a.Runtime)
	if r.Runtimes == nil {
		return cliFail("unsupported", "This core reads no iOS runtimes, so it cannot launch on --runtime "+want+".", nil)
	}
	rts, err := r.Runtimes()
	if err != nil {
		return cliFail("unsupported", "The kit's iOS runtimes could not be read: "+err.Error(), map[string]any{"next": nextstep.Frostline("doctor")})
	}
	rt, ok := lifecycle.PickRuntime(rts, want)
	if !ok {
		return cliFail("usage", fmt.Sprintf("This kit has no iOS runtime %q.", want), map[string]any{
			"runtimes": runtimeNames(rts), "next": nextstep.Frostline("setup", "--list").Hint("it names this kit's runtimes")})
	}
	label := fmt.Sprintf("iOS %s (%s)", rt.Version, rt.Build)
	if rt.Status == "partial" {
		return cliFail("unsupported", label+" is data only in this kit: it has no launch inputs for it.", map[string]any{
			"runtime": rt.SetupKey, "next": nextstep.Frostline("setup", "--list").Hint("it names the runtimes this kit launches")})
	}
	if f := r.deviceFloor(a, &rt, want); f != nil {
		return f
	}
	if rt.Default {
		a.Runtime = nil
		return nil
	}
	if !rt.Derived {
		setUp := []string{"setup", "--runtime", rt.Version} // a list, as the parser takes only this kit's versions and archtest tries others
		return cliFail("unsupported", label+" is not set up on this box for this kit.", map[string]any{
			"runtime": rt.SetupKey, "next": nextstep.Frostline(setUp...).Hint("it says how much disk that takes, and names the command for root where root keeps the iOS files")})
	}
	key := rt.SetupKey
	a.Runtime = &key
	return nil
}

// deviceFloor refuses a device type whose profile needs a later iOS than rt (requires_runtime.min_version, as `device types`
// shows it); the type is --device-type, else the kit's default type. A type the kit lacks is left to the launch, which names it.
func (r *Reads) deviceFloor(a *schema.UpArgs, rt *lifecycle.Runtime, want string) *service.Failure {
	if r.Types == nil {
		return nil
	}
	types, err := r.Types()
	if err != nil { // an unreadable list cannot say the floor is met, so --runtime is not admitted on it
		return cliFail("unsupported", "The device types could not be read, so --runtime "+want+" cannot be checked against them: "+
			err.Error(), map[string]any{"runtime": rt.SetupKey, "next": nextstep.Frostline("doctor")})
	}
	t := typeNamed(types, deref(a.DeviceType))
	if t == nil || !lifecycle.VersionBelow(rt.Version, floorOf(t)) {
		return nil
	}
	floor := floorOf(t)
	return cliFail("unsupported", fmt.Sprintf("The %s device type needs iOS %s or later; --runtime %s is iOS %s.", t.ID, floor, want,
		rt.Version), map[string]any{"device_type": t.ID, "runtime": rt.SetupKey,
		"next": nextstep.Frostline("device", "types").Hint(fmt.Sprintf("it shows each type's iOS floor: give a --device-type that iOS %s runs, or a --runtime of iOS %s or later", rt.Version, floor))})
}

// typeOnDefault is deviceFloor for a launch without --runtime, which runs the kit's default iOS. The runner refuses such a type too, but only
// inside the launch: a phone was started, and the answer was launch-failed. The command that is printed here names an iOS that this box has
// set up and that runs the type. A launch that names no type reads nothing here, and what cannot be read is left to the launch.
func (r *Reads) typeOnDefault(a *schema.UpArgs) *service.Failure {
	word := cmp.Or(strings.TrimSpace(deref(a.DeviceType)), status.NamedDeviceType(deref(a.Variant)))
	if word == "" || r.Types == nil || r.Runtimes == nil {
		return nil
	}
	var t *lifecycle.DeviceType
	if types, err := r.Types(); err == nil {
		t = typeNamed(types, word)
	}
	if t == nil || floorOf(t) == "" {
		return nil
	}
	floor, standard, runs := floorOf(t), "", ""
	if rts, err := r.Runtimes(); err == nil {
		for i := range rts {
			switch rt := &rts[i]; {
			case rt.Default:
				standard = rt.Version
			case runs == "" && rt.Derived && rt.Status != "partial" && !lifecycle.VersionBelow(rt.Version, floor):
				runs = rt.Version
			}
		}
	}
	if !lifecycle.VersionBelow(standard, floor) { // also when no runtime was read: "" is below none
		return nil
	}
	next := nextstep.Frostline("setup", "--list").Hint(fmt.Sprintf("it names the runtimes: one of iOS %s or later runs this type", floor))
	if app := cmp.Or(deref(a.Target), deref(a.App)); runs != "" && nextstep.IsName(app) {
		next = startsUp(app, "--device-type", t.ID, "--runtime", runs)
	}
	return cliFail("unsupported", fmt.Sprintf("The %s device type needs iOS %s or later, and without --runtime a phone runs iOS %s. Nothing was started.",
		t.ID, floor, standard), map[string]any{"device_type": t.ID, "next": next})
}

// foldRefusal refuses what no iOS of this kit starts yet, whatever --runtime says: a device type that folds (foldingType), and --posture, which
// is for such a type alone. A later iOS is above their floor, and with it a phone came up whose sizes Frostline had guessed.
func (r *Reads) foldRefusal(a *schema.UpArgs) *service.Failure {
	if f := r.foldingType(deref(a.DeviceType), deref(a.Variant)); f != nil {
		return f
	}
	if a.Posture == nil && !slices.ContainsFunc(variantTokens(deref(a.Variant)), func(tok string) bool { return strings.HasPrefix(tok, "posture.") }) {
		return nil
	}
	next := nextstep.Words("give the same command without the posture")
	if app := cmp.Or(deref(a.Target), deref(a.App)); a.Posture != nil && a.Variant == nil && nextstep.IsName(app) {
		flags := []string{}
		for _, f := range [][2]string{{"--device-type", deref(a.DeviceType)}, {"--runtime", deref(a.Runtime)}} {
			if word := strings.TrimSpace(f[1]); nextstep.IsName(word) {
				flags = append(flags, f[0], word)
			}
		}
		next = startsUp(app, flags...).Hint("the same without the posture")
	}
	return cliFail("unsupported", "A posture is for a device that folds, and no iOS of this kit starts one yet. Nothing was started.",
		map[string]any{"next": next})
}

// foldingType refuses the folding device type that WORD names, else the one in VARIANT's devicetype. token; nil: neither names one. A list that
// cannot be read says nothing here: the launch checks the type's floor itself.
func (r *Reads) foldingType(word, variant string) *service.Failure {
	if r.Types == nil || strings.TrimSpace(word) == "" && status.NamedDeviceType(variant) == "" {
		return nil
	}
	types, err := r.Types()
	if err != nil {
		return nil //nolint:nilerr // the launch reads the list again and says why it cannot
	}
	for _, name := range []string{strings.TrimSpace(word), status.NamedDeviceType(variant)} {
		if t := typeNamed(types, name); name != "" && t != nil && folds(t) {
			return cliFail("unsupported", fmt.Sprintf("The %s device type does not start yet, on any iOS of this kit. Nothing was started.", t.ID),
				map[string]any{"device_type": t.ID, "next": nextstep.Frostline("device", "types").
					Hint("it lists the types: give --device-type one without a posture, or leave it out")})
		}
	}
	return nil
}

// folds says that T is a phone that folds: only such a profile has a posture.
func folds(t *lifecycle.DeviceType) bool {
	var posture string
	return json.Unmarshal(t.Posture, &posture) == nil && posture != ""
}

// typeNamed is the device type that WORD names, as the launch reads it: by its id, its name or a model it covers; "" is the kit's default type.
// nil: none, and the launch says so.
func typeNamed(types []lifecycle.DeviceType, word string) *lifecycle.DeviceType {
	word = strings.TrimSpace(word)
	for i := range types {
		t := &types[i]
		if word == "" && t.Default || word != "" && slices.ContainsFunc(append([]string{t.ID, t.Name}, t.Covers...),
			func(name string) bool { return strings.EqualFold(name, word) }) {
			return t
		}
	}
	return nil
}

// floorOf is the lowest iOS that T runs, "" for any.
func floorOf(t *lifecycle.DeviceType) string {
	return strings.Trim(strings.TrimPrefix(string(t.RequiresRuntime), "null"), `"`)
}

func runtimeNames(rts []lifecycle.Runtime) []string {
	out := make([]string, 0, len(rts))
	for i := range rts {
		out = append(out, fmt.Sprintf("%s (%s, %s)", rts[i].Version, rts[i].SetupKey, rts[i].Status))
	}
	return out
}
