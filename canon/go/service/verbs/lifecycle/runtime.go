package lifecycleverbs

import (
	"fmt"
	"strings"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/schema"
	"frostline/service"
)

// runtimeChoice is `up --runtime R` before anything starts (DESIGN-ios27-runtime §2 R1c). It resolves R, a version, build,
// descriptor key or setup key, to one of the kit's runtimes and puts its setup key in a.Runtime, which the launch turns into the
// variant token runtime.<setup key>. The kit's default runtime leaves a.Runtime nil, so that launch is the one with no --runtime.
// It refuses, with what to run next: a runtime the kit lacks; a partial runtime, which the kit holds as data only; an opt-in
// runtime this box has not derived for this kit; a device type whose iOS floor is above the runtime. No other runtime stands in
// for the one named. A runtime. token in --variant is refused: --runtime is the one way to choose; so is --runtime on a standby.
// nil: launch.
func (r *Reads) runtimeChoice(a *schema.UpArgs) *service.Failure {
	for _, tok := range variantTokens(deref(a.Variant)) {
		if strings.HasPrefix(tok, "runtime.") {
			return cliFail("usage", "--variant takes no runtime. token: the runtime is chosen with --runtime.", map[string]any{
				"next": nextstep.Frostline("setup", "--list").Hint("it names the runtimes: give the up one of them with --runtime")})
		}
	}
	if a.Runtime == nil {
		return nil
	}
	want := strings.TrimSpace(*a.Runtime)
	if a.Standby != nil && *a.Standby { // a standby boots the default runtime, and no claim could take it to another
		return cliFail("usage", "The warm pool boots the kit's default runtime only; drop --runtime from up --standby.", map[string]any{
			"next": nextstep.Words("a normal up takes --runtime: leave out --standby")})
	}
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
		setUp := []string{"setup", "--key", rt.Version} // a list, as the parser takes only this kit's keys and archtest tries others
		return cliFail("unsupported", label+" is not set up on this box for this kit.", map[string]any{
			"runtime": rt.SetupKey, "next": nextstep.Frostline(setUp...)})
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
	dt := strings.TrimSpace(deref(a.DeviceType))
	for i := range types {
		t := &types[i]
		if (dt == "" && !t.Default) || (dt != "" && !strings.EqualFold(dt, t.ID) && !strings.EqualFold(dt, t.Name)) {
			continue
		}
		floor := strings.Trim(string(t.RequiresRuntime), `"`)
		if floor == "" || floor == "null" || !lifecycle.VersionBelow(rt.Version, floor) {
			return nil
		}
		return cliFail("unsupported", fmt.Sprintf("The %s device type needs iOS %s or later; --runtime %s is iOS %s.", t.ID, floor, want,
			rt.Version), map[string]any{"device_type": t.ID, "runtime": rt.SetupKey,
			"next": nextstep.Frostline("device", "types").Hint(fmt.Sprintf("it shows each type's iOS floor: give a --device-type that iOS %s runs, or a --runtime of iOS %s or later", rt.Version, floor))})
	}
	return nil
}

func runtimeNames(rts []lifecycle.Runtime) []string {
	out := make([]string, 0, len(rts))
	for i := range rts {
		out = append(out, fmt.Sprintf("%s (%s, %s)", rts[i].Version, rts[i].SetupKey, rts[i].Status))
	}
	return out
}
