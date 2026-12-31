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
// runtime this box has not derived for this kit; a device type whose iOS floor is above the runtime, or that Apple's runtime does not
// run; --posture on a device that does not fold (postureRefusal). No other runtime stands in for the one named. A runtime. token in --variant
// is refused: --runtime is the one way to choose. nil: launch.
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
	if f := r.postureRefusal(a); f != nil {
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
	label := fmt.Sprintf("iOS %s (%s)", rt.Name(), rt.Build)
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
		return cliFail("unsupported", label+" is not set up on this box for this kit.", map[string]any{
			"runtime": rt.SetupKey, "next": setUpStep(&rt).Hint("it says how much disk that takes")})
	}
	key := rt.SetupKey
	a.Runtime = &key
	return nil
}

// setUpStep is the command that sets RT up on this machine: `frostline setup`, or root's installer where root keeps the iOS files. The words
// are a list, as the parser takes only this kit's versions and archtest tries others.
func setUpStep(rt *lifecycle.Runtime) nextstep.Step {
	if rt.Installer != "" {
		return nextstep.Program("sudo", "bash", rt.Installer, "--runtime", rt.Name()).Hint("root keeps the iOS files on this machine, once for every account")
	}
	words := []string{"setup", "--runtime", rt.Name()}
	return nextstep.Frostline(words...)
}

// deviceFloor refuses a device type whose profile needs a later iOS than rt (requires_runtime.min_version, as `device types`
// shows it), or that rt does not run: Apple makes an iOS for one phone alone, and its ordinary one refuses that phone. The type is
// --device-type or the variant's, else the kit's default type. A type the kit lacks is left to the launch, which names it.
func (r *Reads) deviceFloor(a *schema.UpArgs, rt *lifecycle.Runtime, want string) *service.Failure {
	if r.Types == nil {
		return nil
	}
	types, err := r.Types()
	if err != nil { // an unreadable list cannot say the floor is met, so --runtime is not admitted on it
		return cliFail("unsupported", "The device types could not be read, so --runtime "+want+" cannot be checked against them: "+
			err.Error(), map[string]any{"runtime": rt.SetupKey, "next": nextstep.Frostline("doctor")})
	}
	t := typeNamed(types, cmp.Or(strings.TrimSpace(deref(a.DeviceType)), status.NamedDeviceType(deref(a.Variant))))
	if t == nil {
		return nil
	}
	floor := floorOf(t)
	if !lifecycle.VersionBelow(rt.Version, floor) {
		return r.deviceRuns(a, rt, t, types)
	}
	return cliFail("unsupported", fmt.Sprintf("The %s device type needs iOS %s or later; --runtime %s is iOS %s.", t.ID, floor, want,
		rt.Version), map[string]any{"device_type": t.ID, "runtime": rt.SetupKey,
		"next": nextstep.Frostline("device", "types").Hint(fmt.Sprintf("it shows each type's iOS floor: give a --device-type that iOS %s runs, or a --runtime of iOS %s or later", rt.Version, floor))})
}

// deviceRuns refuses the phone T on RT, whose own profile does not have it. The next step is the same start with what runs it: another iOS
// for this phone, or, on an iOS for one phone alone, that phone.
func (r *Reads) deviceRuns(a *schema.UpArgs, rt *lifecycle.Runtime, t *lifecycle.DeviceType, types []lifecycle.DeviceType) *service.Failure {
	if rt.Runs(modelOf(t)) {
		return nil
	}
	app, why := cmp.Or(deref(a.Target), deref(a.App)), fmt.Sprintf("Apple's iOS %s (%s) does not run the %s device type. Nothing was started.", rt.Name(), rt.Build, t.ID)
	next := nextstep.Frostline("device", "types").Hint("it names the device types, and the iOS that each one needs")
	if len(rt.OnlyModels) > 0 {
		var phone *lifecycle.DeviceType // a folding phone has a type for each posture that it starts in: the one with the plain name
		for i := range types {
			if rt.Runs(modelOf(&types[i])) && (phone == nil || len(types[i].ID) < len(phone.ID)) {
				phone = &types[i]
			}
		}
		if phone != nil {
			name, _, _ := strings.Cut(phone.Name, " (")
			why = fmt.Sprintf("Apple's iOS %s (%s) runs the %s alone, not the %s device type. Nothing was started.", rt.Name(), rt.Build, name, t.ID)
			if nextstep.IsName(app) {
				next = startsUp(app, "--device-type", phone.ID, "--runtime", rt.Name())
			}
		}
	} else if other, _ := r.runner(t); other != nil {
		next = r.onRuntime(app, t, other)
	}
	return cliFail("unsupported", why, map[string]any{"device_type": t.ID, "runtime": rt.SetupKey, "next": next})
}

// runner is the runtime of this kit that runs the phone T: the one that Apple made for it before the others, then one that this box has set up
// before one that it has not, and never the default one: that is what a start without --runtime has. nil: none.
func (r *Reads) runner(t *lifecycle.DeviceType) (best *lifecycle.Runtime, standard string) {
	if r.Runtimes == nil {
		return nil, ""
	}
	rts, err := r.Runtimes()
	if err != nil {
		return nil, ""
	}
	for i := range rts {
		switch rt := &rts[i]; {
		case rt.Default:
			standard = rt.Version
		case rt.Status == "partial" || lifecycle.VersionBelow(rt.Version, floorOf(t)) || !rt.Runs(modelOf(t)):
		case best == nil || len(rt.OnlyModels) > 0 && len(best.OnlyModels) == 0,
			rt.Derived && !best.Derived && (len(rt.OnlyModels) > 0 || len(best.OnlyModels) == 0):
			best = rt
		}
	}
	return best, standard
}

// onRuntime is the step that starts APP on the phone T with RT and the words MORE, or the setup of RT where this box does not have it.
func (r *Reads) onRuntime(app string, t *lifecycle.DeviceType, rt *lifecycle.Runtime, more ...string) nextstep.Step {
	flags := append([]string{"--device-type", t.ID, "--runtime", rt.Name()}, more...)
	if !rt.Derived {
		return setUpStep(rt).Hint("then the same start with " + strings.Join(flags, " "))
	}
	if !nextstep.IsName(app) {
		return nextstep.Words("give the same start " + strings.Join(flags, " "))
	}
	return startsUp(app, flags...)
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
	floor := floorOf(t)
	runs, standard := r.runner(t)
	if !lifecycle.VersionBelow(standard, floor) { // also when no runtime was read: "" is below none
		return nil
	}
	next := nextstep.Frostline("setup", "--list").Hint(fmt.Sprintf("it names the runtimes: one of iOS %s or later runs this type", floor))
	if runs != nil {
		next = r.onRuntime(cmp.Or(deref(a.Target), deref(a.App)), t, runs)
	}
	return cliFail("unsupported", fmt.Sprintf("The %s device type needs iOS %s or later, and without --runtime a phone runs iOS %s. Nothing was started.",
		t.ID, floor, standard), map[string]any{"device_type": t.ID, "next": next})
}

// postureRefusal refuses --posture for a device with one screen, before anything starts: it has nothing that folds. The next step is the same
// start on the phone that folds. A type that the kit lacks and a list that cannot be read are left to the launch.
func (r *Reads) postureRefusal(a *schema.UpArgs) *service.Failure {
	posture := deref(a.Posture)
	for _, tok := range variantTokens(deref(a.Variant)) {
		if word, ok := strings.CutPrefix(tok, "posture."); ok {
			posture = cmp.Or(posture, word)
		}
	}
	if posture == "" || r.Types == nil {
		return nil
	}
	types, err := r.Types()
	if err != nil {
		return nil //nolint:nilerr // the launch reads the list again and says why it cannot
	}
	t := typeNamed(types, cmp.Or(strings.TrimSpace(deref(a.DeviceType)), status.NamedDeviceType(deref(a.Variant))))
	if t == nil || folds(t) {
		return nil
	}
	next := nextstep.Frostline("device", "types").Hint("it names the device types; one that folds takes a posture")
	if i := slices.IndexFunc(types, func(t lifecycle.DeviceType) bool { return folds(&t) }); i >= 0 {
		if rt, _ := r.runner(&types[i]); rt != nil {
			next = r.onRuntime(cmp.Or(deref(a.Target), deref(a.App)), &types[i], rt, "--posture", posture)
		}
	}
	return cliFail("unsupported", fmt.Sprintf("The %s device type has one screen: a posture is for a phone that folds. Nothing was started.", t.ID),
		map[string]any{"device_type": t.ID, "next": next})
}

// deviceForTests is what runtimeChoice asks of a device type, for a test run whose iOS testsRunOn has put into VARIANT.
func (r *Reads) deviceForTests(deviceType, variant string) *service.Failure {
	a := &schema.UpArgs{Variant: &variant}
	if strings.TrimSpace(deviceType) != "" {
		a.DeviceType = &deviceType
	}
	key := lifecycle.RuntimeOf(variant)
	if key == "" || r.Runtimes == nil {
		return r.typeOnDefault(a)
	}
	rts, err := r.Runtimes()
	if err != nil {
		return nil //nolint:nilerr // testsRunOn has read them; the launch reads them again
	}
	rt, ok := lifecycle.PickRuntime(rts, key)
	if !ok {
		return nil
	}
	return r.deviceFloor(a, &rt, rt.Name())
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

// modelOf is Apple's name for the phone T, iPhone19,4, "" when its profile has none.
func modelOf(t *lifecycle.DeviceType) string {
	return strings.Trim(strings.TrimPrefix(string(t.ModelIdentifier), "null"), `"`)
}

// floorOf is the lowest iOS that T runs, "" for any.
func floorOf(t *lifecycle.DeviceType) string {
	return strings.Trim(strings.TrimPrefix(string(t.RequiresRuntime), "null"), `"`)
}

func runtimeNames(rts []lifecycle.Runtime) []string {
	out := make([]string, 0, len(rts))
	for i := range rts {
		out = append(out, fmt.Sprintf("%s (%s, %s)", rts[i].Name(), rts[i].SetupKey, rts[i].Status))
	}
	return out
}
