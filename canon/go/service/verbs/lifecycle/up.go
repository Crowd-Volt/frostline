package lifecycleverbs

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/internal/events"
	"frostline/internal/sampler"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Up serves `frostline up` (frostline_commands.up_effects): it installs the app folder a caller uploaded, asks the host to
// reserve, stage and start the launch, waits for the supervisor to say the app is on screen (or that it is not coming), and
// answers. The host's part is the Launcher's steps; the supervisor itself is still the runner's.
type Up struct {
	Runtime  ports.Booter
	Sessions DownSessions
	Add      *Add
	// Slots is the team box's device-slot precheck (nil on a box with none): a refused slot answers here at once.
	Slots ports.SlotGate
	// Boost is the share launch boost (nil: none): told of every launch that started.
	Boost ports.LaunchBoost
	// Sleep tells the core's sleeper that a device sleeps once it had no call for idle, 0 for never (nil: none sleeps).
	Sleep func(device string, idle time.Duration)
	// Line shows the ups that wait, in `device list`; nil shows none.
	Line *Line
	// ups are the launches in flight, which a down cancels and waits for (Family shares them with down).
	ups *launches
	// ahead has the next launch step stand ready (nil: each step starts its own process).
	ahead *ahead
	// Saved is the account's snapshots (nil on a box that keeps none): an agent's up --from may not name another session's.
	Saved ports.SavedData
	// Stopper is down's: an `up --queue` whose caller went away while its launch waited in line asks that launch to stop (nil: none).
	Stopper ports.Stopper
	// Stop is the core's `down`, and DecodeDown makes its words: it ends the device of an `up --private` that is not private at the end
	// (nil: the answer says to do so).
	Stop       service.Handler
	DecodeDown service.ArgsDecoder
	// After is what follows a launch's answer: the records' retention pass when one is due (nil: nothing, the lab route).
	After ports.AfterLaunch
	// State serves --state RUN:STATE (nil: a core that keeps no flow runs refuses it).
	State *UpState
	Reads
	// room is the line of the ups that wait for a phone that has the whole machine (machine.go).
	room machineLine
}

// stoppedBeforeLaunch is the refusal of an up that a down cancelled before it asked the runtime for anything.
func stoppedBeforeLaunch() *service.Failure {
	return cliFail("launch-failed", "down stopped the launch before it started", map[string]any{"next": nextstep.Words("run the same up again")})
}

// Native is `up`, ready to register: a launch is a state change that the device check decides late (a device nobody has
// started, a slot another account may claim), and a down or a relaunch must be able to reach the device while the launch waits.
// A call that names no device means the caller's own default device on a team box, never the solo session (REVIEW-1799 B1).
func (h *Up) Native() service.Native {
	return service.Native{Name: "up", Handle: h.Handle, Repeat: service.Converges, Concurrent: true}
}

// Relaunch serves `frostline relaunch`: the app of the live session restarted by the runner, the record settled by the step.
type Relaunch struct {
	Runtime ports.Booter
	Add     *Add
	// Down is the core's `down`, for its sessions and its WebGL watch, which relaunch shares (nil: neither).
	Down *Down
	// Up and Stop are the core's `up` and `down`, which start a device again to apply a setting only a new launch takes, and
	// DecodeUp and DecodeDown make their words (nil: relaunch only says so).
	Up, Stop             service.Handler
	DecodeUp, DecodeDown service.ArgsDecoder
	// Owners reads who owns a device (nil: nobody to ask).
	Owners func(ctx context.Context) SessionOwners
	// Wake brings back the device's runner when it is parked, so that it does so while the runtime's step starts (nil: the step's
	// request wakes it).
	Wake func(ctx context.Context, device string)
	Reads
	restarts namedLocks // one restart of a device at a time, from its check to its new launch
}

// Native is `relaunch`, ready to register (see Up.Native).
func (h *Relaunch) Native() service.Native {
	return service.Native{Name: "relaunch", Handle: h.Handle, Repeat: service.Converges, Concurrent: true}
}

// refuseLaunch is frostline_core's Fail for a launch's verbs (up, relaunch, test, record, wait, stats and the steps' own refusals): the JSON
// object on stdout (the human lines on stderr), the exit of its class.
func (r *Reads) refuseLaunch(c *service.Request, cmd string, started time.Time, f *service.Failure) service.Reply {
	f.Started = true
	return r.refuseUnstarted(c, cmd, started, f)
}

// refuseUnstarted is refuseLaunch for a call that did nothing before it failed (f.Started stays false): past the call's deadline
// the pipeline's settle answers a started launch "it may have taken effect", and this one plainly.
func (r *Reads) refuseUnstarted(c *service.Request, cmd string, started time.Time, f *service.Failure) service.Reply {
	f.Cmd = cmd
	f.Default(nextOfKind(f, cmd))
	f.SetMS(float64(r.now().Sub(started).Microseconds()) / 1000)
	f.Human = func(m status.Marks) []string { return launchFailureLines(m, f) }
	return f.Reply(c, r.marks(c))
}

// nextOfKind is the next step of a launch's error that names none.
func nextOfKind(f *service.Failure, cmd string) nextstep.Step {
	if f.Class == service.ClassPermission { // the table's words are about a file that a call writes
		return nextstep.Step{}
	}
	return nextstep.OfKind(f.Public(), cmd)
}

// marks are the marks the caller's locale prints with.
func (r *Reads) marks(c *service.Request) status.Marks {
	if r.Marks != nil {
		return r.Marks(c)
	}
	return status.UnicodeMarks
}

// launchWhy is frostline_human.HINTS' why for the classes a launch answers with, when the error names none of its own.
var launchWhy = map[string]string{ //nolint:gochecknoglobals // a fixed table
	"busy":      "Another launch is using this box or device.",
	"disk":      "Launches need free space for their working copy.",
	"verify":    "The installed kit or runtime isn't what this kit expects.",
	"gone":      "The app process exited.",
	"not-found": "Nothing on screen has that label.",
}

// rawText is the string a refusal's field holds ("" for none or another kind of value).
func rawText(fields map[string]json.RawMessage, key string) string {
	var out string
	if raw, ok := fields[key]; ok {
		_ = json.Unmarshal(raw, &out)
	}
	return out
}

// launchFailureLines is frostline_human.failure for `up` and `relaunch`: the sentence, why (the error's own, else its
// class's), the next step, the other ways out and the log.
func launchFailureLines(m status.Marks, f *service.Failure) []string {
	why := rawText(f.Fields, "why")
	if why == "" {
		why = launchWhy[f.Public()]
	}
	said := f.Said()
	var options []string
	if raw, ok := f.Fields["next_options"]; ok {
		_ = json.Unmarshal(raw, &options)
	}
	for _, alt := range options {
		if alt != said.Next && !slices.Contains(said.Or, alt) {
			said.Or = append(said.Or, alt)
		}
	}
	lines := service.FailureLines(m, f.Message, why, said)
	if log := rawText(f.Fields, "log"); log != "" {
		lines = append(lines, "  Log:   "+log)
	}
	return lines
}

// answerLaunch is a step's answer as the verb's: the object, or the refusal it carries.
func (r *Reads) answerLaunch(c *service.Request, cmd string, started time.Time, res map[string]any, lines func(status.Marks, map[string]any) []string) (service.Reply, error) {
	if res["ok"] == false {
		class, _ := res["error"].(string)
		message, _ := res["message"].(string)
		fields := map[string]any{}
		for k, v := range res {
			if k != "ok" && k != "error" && k != "message" {
				fields[k] = v
			}
		}
		return r.refuseLaunch(c, cmd, started, cliFail(class, message, fields)), nil
	}
	// the launch names the ssh form for agents; a call through a context comes from the person's own machine, which `mcp install` serves
	if _, named := res["mcp"]; named && c.Origin == wire.OriginServe {
		res["mcp"] = mcpInstall
	}
	return r.reply(c, cmd, started, res, func(m status.Marks) []string { return lines(m, res) })
}

// claimStarted makes a device an agent's call starts its session's before the launch (service.Caller.ClaimStarted), so it is
// never a device of no session; a refusal when another session owns it. A device already running is left to whoever owns it: the
// call only reaches it (custody said it may), and its session's end does not stop it. `auto` is the launch's to resolve, and the
// device it takes is the session's own (its record's). A command of the agent's own shell claims as its scripts do
// (service.Caller.Claims). LAUNCH is the claim's launch token, for the launch's run record (#2089).
func (h *Up) claimStarted(ctx context.Context, c *service.Request, device string) (claimed bool, launch string, f *service.Failure) {
	if failed := c.MarkUsed(device); failed != nil { // every launch, a person's too: a session whose device starts is not unused
		return false, "", failed
	}
	if device == "auto" || !c.Claims() || device == "" && c.FromShell() {
		return false, "", nil
	}
	if device == "" {
		// the session started without --device: custody let this agent session through because it names it. The claim only
		// checks that again under the account's claims lock (a session that stopped naming it since is refused) and records
		// nothing: it is never an agent's started device, so its session's end leaves it up.
		if _, f = c.ClaimStarted(device, false); f != nil {
			return false, "", f
		}
		return false, "", nil
	}
	if r := h.read(ctx, device); r != nil && !terminal(str(r.doc, "state")) {
		return false, "", nil
	}
	if launch, f = c.ClaimStarted(device, h.holdsData(ctx, device)); f != nil {
		if !c.RunOwnerOnly { // a plain command of the agent's shell starts what a person's does: what it cannot claim it leaves as it was
			return false, "", nil
		}
		return false, "", f
	}
	return true, launch, nil
}

// holdsData says whether device already holds saved app data, which the claim's session must leave at its end (REVIEW-2008c N1):
// an agent may launch any stopped device no session owns, a person's included. A box that keeps no saved data holds none; one
// whose stores cannot be read is taken to hold some.
func (h *Up) holdsData(ctx context.Context, device string) bool {
	if h.Saved == nil {
		return false
	}
	stores, err := h.Saved.Stores(ctx)
	if err != nil {
		return true
	}
	key := dataKey(device)
	return slices.ContainsFunc(stores, func(s appdata.Store) bool { return s.Key == key })
}

// launched settles the claim claimStarted made once the launch has answered, however it answered: with MADE, the run this call's
// launch made, when the device's record still names it (live or ended: its saved data is the session's, REVIEW-2008b L2), else
// none, which drops the claim (REVIEW-2017 K2). A run that was not this call's (a person's `up` that won the name between the
// claim and the launch) is never adopted (REVIEW-2008b L7). A claim whose record cannot be written keeps holding in the core's
// memory as the claim of the run made (session.Store.Launched, SEC-3418 M2); one of no run lapses after its launch window.
func (h *Up) launched(ctx context.Context, c *service.Request, device, made string) {
	run := ""
	if r := h.read(context.WithoutCancel(ctx), device); made != "" && r != nil && str(r.doc, "id") == made {
		run = made
	}
	if err := c.Launched(device, run); err != nil && c.Stderr != nil {
		_, _ = fmt.Fprintf(c.Stderr, "frostline: device %s: its session's claim was not written (%v); the core keeps it the session's while the device runs this launch's run\n", device, err)
	}
}

// launchTarget is who the steps run as: the caller (the service for the service's own call), with the call's environment.
func launchTarget(c *service.Request) ports.RunAs {
	t := target(c, string(c.Device))
	t.Env = c.Env
	return t
}

// launchSecrets are the call's launch secrets, checked: the values the runtime reads once for --secret-env and --secret-arg (nil for none).
func launchSecrets(values map[string]string) (map[string]string, error) {
	if len(values) == 0 {
		return nil, nil //nolint:nilnil // no secrets: none handed over
	}
	if err := wire.ValidateLaunchSecrets(values); err != nil {
		return nil, fmt.Errorf("launch secrets: %w", err)
	}
	return values, nil
}

// bootSpec is the call's typed arguments as the runtime's launch: `--force` stays only where it means something (with
// --clear-state, beside the keychain words).
func bootSpec(a *schema.UpArgs) ports.BootSpec {
	spec := ports.BootSpec{App: a.App, AppLogs: a.AppLogs, Appearance: a.Appearance, AutoAllowAlerts: a.AutoAllowAlerts,
		ClearState: a.ClearState, Cpus: a.Cpus, Deadline: a.Deadline, Dev: a.Dev, DeviceType: a.DeviceType,
		Ephemeral: a.Ephemeral, ExecHost: a.ExecHost, FromDevice: a.FromDevice,
		Idle: a.Idle, InstantNavigation: a.InstantNavigation, KeepKeychain: a.KeepKeychain, Keychain: a.Keychain, Label: a.Label, Language: a.Language, Locale: a.Locale,
		Location: a.Location, MachineLocalhost: a.MachineLocalhost, Minutes: a.Minutes, Name: a.Name, NoRecipe: a.NoRecipe, NoWait: a.NoWait, NoWarm: a.NoWarm, OwnLocalhost: a.OwnLocalhost,
		Posture: a.Posture, Profile: a.Profile, Queue: a.Queue, Runtime: a.Runtime,
		Scale: a.Scale, Sigtrace: a.Sigtrace, Slots: a.Slots, Standby: a.Standby,
		StandbyIdle: a.StandbyIdle, StatusBar941: a.StatusBar941, StatusBarTime: a.StatusBarTime, TakeOverData: a.TakeOverData,
		Target: a.Target, TimeScale: a.TimeScale, Timeout: a.Timeout, Timezone: a.Timezone, UITimeout: a.UiTimeout, Variant: a.Variant,
		FixtureRoute: a.FixtureRoute, SecretEnv: a.SecretEnv}
	if isSet(a.ClearState) {
		spec.Force = a.Force
	}
	for _, arg := range a.AppArg {
		spec.AppArg = append(spec.AppArg, ports.BootArg{Text: arg.Text, Secret: arg.Secret})
	}
	return spec
}

// relaunchSpec is the call's typed arguments as the runtime's relaunch.
func relaunchSpec(a *schema.RelaunchArgs) ports.RelaunchSpec {
	return ports.RelaunchSpec{App: a.App, ClearState: a.ClearState, Deadline: a.Deadline, Timeout: a.Timeout, Until: a.Until}
}

// addWarmUp is the session-name prefix of app add's warm-up launch (up_effects.ADD_WARM_UP in the Python core). The warm-up
// starts through the core's own _runtime step, which no Frostline route a member types reaches; the core reads the prefix to
// let a plain up take a free device beside it (#3334) and to call a dev client's warm-up ready at its first UI (#3436). So no
// up typed by a person or an agent may carry it. A member who runs their own core's step from a shell still can, and the
// effect stays inside their own account.
const addWarmUp = "add-warm-"

// Handle answers one up call.
func (h *Up) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.UpArgs](c.Args)
	if !ok {
		return service.Reply{}, failure(wire.CodeUsage, "up takes no arguments of that kind")
	}
	if f := askedSleep(args, c.Env); f != nil {
		return h.refuseUnstarted(c, "up", started, f), nil
	}
	if args.Private != nil && args.State != nil {
		return h.refuseUnstarted(c, "up", started, stateUsage("--private starts a device from its own data: --state starts from a flow's copies, which are open", nextstep.Step{})), nil
	}
	if args.Private != nil && isSet(args.ExecHost) {
		return h.refuseUnstarted(c, "up", started, cliFail("usage", "a private device is no tool device: "+service.ExecHostIsOpen, nil)), nil
	}
	if args.State != nil {
		return h.handleState(ctx, c, args, started)
	}
	if args.Paused != nil && *args.Paused {
		return h.refuseUnstarted(c, "up", started, stateUsage("--paused leaves a device paused at a state: it goes with --state RUN:STATE", nextstep.Step{})), nil
	}
	if strings.HasPrefix(deref(args.Name), addWarmUp) { // SEC-3436 FU-3: the warm-up's name is what marks it (see addWarmUp)
		return h.refuseUnstarted(c, "up", started, cliFail("usage", "a name starting "+addWarmUp+
			" is kept for app add's own first launch: pass another --name", nil)), nil
	}
	if args.Requires != nil { // before anything starts: a launch that lacks what its test needs never boots
		if f := h.requiresRefusal(args, c.Device); f != nil {
			return h.refuseUnstarted(c, "up", started, f), nil
		}
	}
	if f := h.runtimeChoice(args); f != nil { // before anything starts: a runtime this box has not set up never boots
		return h.refuseUnstarted(c, "up", started, f), nil
	}
	if args.FromDevice != nil {
		err := foreignSnapshot(ctx, h.Saved, c, *args.FromDevice)
		if err == nil {
			err = pinnedSource(ctx, h.Saved, c, *args.FromDevice)
		}
		if err != nil {
			f := refusalOf(err)
			if f == nil {
				f = failureOf(err)
			}
			return h.refuseLaunch(c, "up", started, f), nil
		}
	}
	tgt := launchTarget(c)
	began := started
	if since := service.ContinuedOf(ctx).Since; since > 0 { // a restart's up: a stop meant for the launch it continues means this one too
		began = time.Unix(0, int64(since*float64(time.Second)))
	}
	pending := h.ups.begin(string(c.Device), began)
	defer func() { h.ups.finish(pending, false) }()
	steps := 1
	if c.InputFile != nil { // the folder is checked by one step while it is taken in, and started by the next
		steps = 2
	}
	defer h.ahead.launch(tgt, steps)()
	prog := h.progress(c, args, h.typed(c, started))
	prepared := prog.busy(ctx, h.now)
	defer prepared()
	refuse := func(f *service.Failure) service.Reply { // printed on a clear line
		prepared()
		return h.refuseLaunch(c, "up", started, f)
	}
	queued := args.Queue != nil && *args.Queue > 0 // `--queue 0` waits in no line, as the launch reads it
	if f := h.slotRoom(ctx, tgt, queued, upInLine(c, args)); f != nil {
		return refuse(f), nil
	}
	secrets, err := launchSecrets(c.LaunchSecrets)
	if err != nil {
		return refuse(cliFail("usage", err.Error(), nil)), nil
	}
	spec := bootSpec(args)
	// a script's or an agent's up (fork's and fl.each's included) replays the person's saved launch options and never replaces
	// them; only the person's own up saves them
	spec.RecipeReadOnly, spec.StandsIn = c.RunOwnerOnly, c.StandsIn
	gave := ownInto(ctx, &spec) // the bundle id of the app this up was given, "" for a name
	var filed *ports.AppAdded   // the build the caller's folder was filed as
	uploaded := ""
	if c.InputFile != nil {
		added, failed := h.Add.installUpload(ctx, c, tgt, h.Runtime, &spec, deref(args.App), deref(args.Target), startsUp)
		if failed != nil {
			return refuse(failed), nil
		}
		filed, spec.AppPath, spec.AppBuild = added, added.Path, added.Build
		gave, uploaded = bundleOf(added.Info), added.Path
		defer letGo(filed)
	}
	if spec.AppCopy == "" { // the build a device ran starts from its copy, whatever has its name now
		if f := h.Add.runsThere(deref(args.Target), deref(spec.Runtime), startsUp); f != nil {
			return refuse(f), nil
		}
	}
	spec.Secrets = secrets // only the launch itself reads them, never the device check or the upload's install
	if h.ups.wasCancelled(pending) {
		return refuse(stoppedBeforeLaunch()), nil
	}
	asked := cmp.Or(spec.AppPath, deref(args.App), deref(args.Target))
	var begun ports.Launch
	made := ""       // the run this call's launch made: the only one its claim may settle with (REVIEW-2008b L7)
	claimed := false // the device is held as the calling session's until the launch settles
	settled := func() {}
	letDevice := func() { // what a try holds of the device
		if claimed {
			claimed = false
			h.launched(ctx, c, tgt.Device, made)
		}
		settled()
		settled = func() {}
	}
	defer func() { letDevice() }()
	try := func() (*service.Failure, error) { // one ask of the runtime to start the launch
		done, f := h.holdStart(ctx, c, tgt.Device, args.Private != nil)
		if f != nil {
			return f, nil
		}
		settled = done
		var launch string
		if claimed, launch, f = h.claimStarted(ctx, c, tgt.Device); f != nil {
			return f, nil
		}
		spec.Launch = launch // the claim's token, which only the core sets (no word of up's grammar carries it)
		spec.StartedBy = starter(c, tgt.Device)
		if h.Add != nil { // before the launch copies the app: an add that runs meanwhile no longer finds it unused (unused.go)
			h.stampLaunch(ctx, h.Add.Store, "", deref(args.Target), spec.AppPath)
		}
		var refused error
		begun, refused = h.Runtime.Boot(ctx, tgt, &spec)
		return nil, refused
	}
	if prog != nil {
		spec.Say = prog.say
	}
	var waited time.Duration // in line for the machine
	var f *service.Failure
	if queued {
		waited, f, err = h.tryInLine(ctx, c, &spec, tgt.Device, prog, &pending, try, letDevice)
	} else {
		f, err = try()
	}
	if f != nil {
		return refuse(f), nil
	}
	letGo(filed) // the launch has its copy, or starts nothing
	prepared()
	if err == nil { // before a down that waits for this launch step reads the record
		h.keepContinued(ctx, cmp.Or(begun.Device, soloKey), begun.Session)
		if h.Boost != nil { // a share device's boot (it decides; a device already running is left as it is)
			h.Boost.Begin(cmp.Or(begun.Device, tgt.Device))
		}
		if h.Add != nil { // started, answered early (--no-wait) or already running: the app is in use (unused.go)
			h.stampLaunch(ctx, h.Add.Store, cmp.Or(begun.Device, soloKey), deref(args.Target), spec.AppPath)
		}
	}
	h.ups.finish(pending, err == nil && begun.Done == nil)
	if err != nil {
		f := launchFailure(err, cmp.Or(deref(args.App), deref(args.Target)), "up")
		h.sayMachineBusy(ctx, c, f, tgt.Device, waited)
		if f.Class == service.ClassBusy {
			both, older := h.sayBuild(ctx, c, tgt.Device, asked)
			if both != nil {
				f.Set("build", mustRaw(both))
			}
			if older != "" {
				f.Message += " " + older + "."
				f.Set("newer_build", mustRaw(older))
			}
		}
		return refuse(f), nil
	}
	saved := h.saveWebGL(ctx, c, deref(args.Variant), tgt.Device, &begun)
	tell := func(r ports.Report) map[string]any {
		answer := saved.tell(plain(r))
		if filed != nil {
			tellCleared(answer, filed.Cleared)
		}
		return answer
	}
	if begun.Done != nil {
		answer := tell(begun.Done)
		if f := wrongApp(answer, gave); f != nil {
			return h.refuseLaunch(c, "up", started, f), nil
		}
		if already, _ := answer["already"].(bool); already {
			answer = h.sayMissingWebGL(ctx, h.Sessions, tgt.Device, answer)
			both, older := h.sayBuild(ctx, c, cmp.Or(str(answer, "device"), tgt.Device), asked)
			if both != nil {
				answer["build"] = both
			}
			if older != "" {
				answer["newer_build"] = older
			}
		} else if ok, _ := answer["ok"].(bool); ok {
			if f := h.awaitAnswers(ctx, answersGrace, cmp.Or(str(answer, "device"), begun.Device, soloKey), str(answer, "session")); f != nil {
				return h.refuseLaunch(c, "up", started, f), nil
			}
			h.keepUp(ctx, cmp.Or(str(answer, "device"), begun.Device, soloKey), str(answer, "session"), args, uploaded, len(c.LaunchSecrets))
			h.keepPlainMoved(ctx, c, cmp.Or(str(answer, "device"), begun.Device, soloKey), str(answer, "session"), answer)
			h.afterLaunch(ctx, tgt)
		}
		return h.answerUp(ctx, c, started, h.withPressure(ctx, h.sayRefusedWebGL(ctx, h.Sessions, tgt.Device, answer)))
	}
	made = begun.Session
	if r := h.read(ctx, tgt.Device); claimed && made != "" && r != nil && str(r.doc, "id") == made {
		// settled as soon as the record names the launch's run, so a core that ends during the up leaves the claim on that run
		// (REVIEW-2028b G2): the end's settling would say the same, and is skipped
		if settleErr := c.Launched(tgt.Device, made); settleErr == nil {
			claimed = false
		}
	}
	key := soloKey
	if begun.Device != "" {
		key = begun.Device
	}
	// `auto`, or a plain up whose launch moved to a free device (reserve_launch, L4-0232 c), was the launch's to resolve:
	// the answer is read, and a stop for a caller gone from the line asked, on the device it took (REVIEW-1799 N1, REV-2495)
	if (tgt.Device == "auto" || tgt.Device == "") && key != soloKey {
		tgt.Device = key
	}
	if prog != nil {
		prog.uncached = begun.Uncached
	}
	h.ahead.next(tgt)
	running, transient := h.follow(ctx, key, &begun, prog)
	if ctx.Err() != nil && queued {
		h.leaveLine(context.WithoutCancel(ctx), tgt, key, begun.Session)
	}
	spec.Secrets = nil // the launch has read them
	finished, err := h.Runtime.Settle(context.WithoutCancel(ctx), tgt, &spec, &begun, ports.Observed{Running: running, Transient: transient})
	if err != nil {
		return h.refuseLaunch(c, "up", started, failureOf(err)), nil
	}
	answer := tell(finished)
	if f := wrongApp(answer, gave); f != nil {
		return h.refuseLaunch(c, "up", started, f), nil
	}
	if ok, _ := answer["ok"].(bool); ok {
		if f := h.awaitAnswers(ctx, answersGrace, key, begun.Session); f != nil {
			return h.refuseLaunch(c, "up", started, f), nil
		}
		h.keepUp(ctx, key, begun.Session, args, uploaded, len(c.LaunchSecrets))
		h.keepPlainMoved(ctx, c, key, begun.Session, answer)
		h.afterLaunch(ctx, tgt)
	}
	return h.answerUp(ctx, c, started, h.withPressure(ctx, h.sayRefusedWebGL(ctx, h.Sessions, key, answer)))
}

// letGo tells the registry that the launch needs the build it filed no longer (nil: it filed none).
func letGo(filed *ports.AppAdded) {
	if filed != nil && filed.Release != nil {
		filed.Release()
	}
}

// replacedField is the field of the runtime's refusal of a launch whose filed build is neither under its name nor aside
// (frostline_appstage.filed_tree): the bundle id of what lies under the name now. Nothing was started.
const replacedField = "filed_now"

// buildReplaced says whether err is that refusal.
func buildReplaced(err error) bool {
	var step *ports.StopFailure
	return errors.As(err, &step) && step != nil && step.Fields[replacedField] != nil
}

// launchFailure is err as the launch answers it. One whose build was replaced says how to keep the caller's FOLDER apart from the
// other of its name: VERB is the command that starts it by a name of its own.
func launchFailure(err error, folder, verb string) *service.Failure {
	f := failureOf(err)
	if buildReplaced(err) {
		f.Step = nextstep.Frostline("app", "add", folder, "--name", strings.TrimSuffix(filepath.Base(folder), ".app")+"-2").
			Hint("it gives this build a name of its own, for " + verb + " to take; or run the same " + verb + " again")
	}
	return f
}

func bundleOf(info *lifecycle.AppInfo) string {
	if info == nil {
		return ""
	}
	return deref0(info.BundleID)
}

// wrongApp is the last guard of an `up PATH`, a fork and a restart: the refusal of a launch that says ok while the device runs an
// app of another bundle id than GAVE, the one of the build it was given (nil: the same, or an answer that names no app; "" is a
// launch by name). The launch copies that very build or refuses, so this speaks only when that is broken.
func wrongApp(answer map[string]any, gave string) *service.Failure {
	if gave == "" || answer["ok"] != true {
		return nil
	}
	app, _ := answer["app"].(map[string]any)
	runs := str(app, "bundle_id")
	if runs == "" || runs == gave {
		return nil
	}
	next := nextstep.Frostline("down").Hint("then run the same up again")
	if answer["already"] == true { // this up did not start it: somebody may be at work on it
		next = nextstep.Frostline("status").Hint("the device was up before this call: give the up a device of another name, or end this one first if you started it")
	}
	return cliFail("launch-failed", "the device runs "+runs+", but the app this up was given is "+gave,
		map[string]any{"session": str(answer, "session"), "next": next}).For(wire.DeviceID(str(answer, "device")))
}

// leaveLine ends an `up --queue` launch whose caller went away before the launch was granted its slot, while it staged or waited in
// line: the launch is the ticket, and a device granted later would
// be nobody's. A launch already granted keeps booting, as every up's does; `--no-wait` never gets here (its ticket is the caller's
// by intent, until `down`).
func (h *Up) leaveLine(ctx context.Context, tgt ports.RunAs, key, session string) {
	if h.Stopper == nil || session == "" {
		return
	}
	cur := h.read(ctx, key)
	if cur == nil || str(cur.doc, "id") != session || queueGranted(cur.doc) || str(cur.doc, "state") == "ready" {
		return
	}
	why := "the up that waited in line for a device slot ended"
	_, _ = h.Stopper.Ask(ctx, tgt, ports.StopSpec{Session: session, Why: why}, session) //nolint:errcheck // best effort: the bound ends it anyway
}

// afterLaunch is what follows a launch that answered ok: the records' retention pass, never on the launch's path (go-port-lifecycle
// round 10: up to 5 s of a launch's preflight before).
func (h *Up) afterLaunch(ctx context.Context, as ports.RunAs) {
	if h.After != nil {
		h.After.AfterUp(ctx, as)
	}
}

// progress is the call's view of its own wait since begun: nothing for a call that has no stderr or whose environment says no progress.
func (h *Up) progress(c *service.Request, args *schema.UpArgs, begun time.Time) *launchProgress {
	if c.Env["FROSTLINE_NO_PROGRESS"] != "" {
		return nil
	}
	name := deref(args.Target)
	if name == "" {
		name = filepath.Base(strings.TrimSuffix(deref(args.App), "/"))
	}
	return newLaunchProgress(c.Stderr, c.TTY.Stderr && c.Output != wire.OutputJSON, strings.TrimSuffix(name, ".app"), begun)
}

// record is the device's session record as the wait reads it.
type record struct {
	doc map[string]any
	rec service.SessionRecord
}

func (h *Up) read(ctx context.Context, key string) *record {
	if h.Sessions == nil { // a handler's test that reads no record
		return nil
	}
	if key == "" {
		key = soloKey // the session started without --device, as every lifecycle read keys it
	}
	raw, found, err := h.Sessions.Get(ctx, key)
	if err != nil || !found {
		return nil
	}
	r := &record{}
	if json.Unmarshal(raw, &r.doc) != nil || json.Unmarshal(raw, &r.rec) != nil {
		return nil
	}
	return r
}

// pollVerdict is frostline_core.up_poll_verdict: what one read of the record means to the wait. "stop" ends it;
// "foreign_reads" is the record of another session while this launch's supervisor still runs, a transient read to ignore.
func pollVerdict(doc map[string]any, sid string, running bool) string {
	id, state := str(doc, "id"), str(doc, "state")
	if running && id != "" && id != sid {
		return "foreign_reads"
	}
	switch state {
	case "ready", "failed", "ended", "launch-pending":
		return "stop"
	case "standby":
		if doc["standby"] != nil && doc["standby"] != false {
			return "stop" // lab 3 v193: the device is up and waits for its app
		}
	}
	if !running && state != "ready" {
		return "stop"
	}
	return "wait"
}

// follow follows the launch's record until it is ready, over, or the host's time for it has run out (a ready that is being
// confirmed is given its short grace). It reports whether the supervisor still ran at the end and the reads it ignored.
func (h *Up) follow(ctx context.Context, key string, st *ports.Launch, prog *launchProgress) (running bool, transient map[string]int) {
	defer prog.done()
	transient = map[string]int{"orphan_reads": 0, "foreign_reads": 0}
	deadline := h.now().Add(time.Duration(st.WaitS * float64(time.Second)))
	// What ends a wait: the record changing (every write goes through the core's _session, which signals it) or the supervisor
	// exiting; waitSafety bounds a wake that never came. Where no signal is wired, the old look every quarter second stands.
	for {
		var changed <-chan struct{} // taken before the read: a write between the read and the wait is not missed
		if h.Sessions != nil {
			changed = h.Sessions.Changed(key)
		}
		look := waitSafety
		cur := h.read(ctx, key)
		running = cur != nil && cur.rec.SupervisorPID > 0 && h.Judge().Judge(&cur.rec) == service.Alive
		doc := map[string]any{}
		if cur != nil {
			doc = cur.doc
		}
		verdict := pollVerdict(doc, st.Session, running)
		prog.look(h.now(), str(doc, "state"), queuePlace(doc))
		confirming := false
		if until, ok := doc["ready_confirm_until"].(float64); ok && str(doc, "id") == st.Session {
			confirming = unixSeconds(h.now()) < until+0.5
		}
		if (!h.now().Before(deadline) && !confirming) || ctx.Err() != nil {
			return running, transient
		}
		switch verdict {
		case "foreign_reads":
			transient[verdict]++
			if !awaitRecord(ctx, 50*time.Millisecond, nil, changed) { // another session's record: a short wait, or its change
				return running, transient
			}
			continue
		case "stop":
			return running, transient
		}
		next := look
		if confirming {
			until, _ := doc["ready_confirm_until"].(float64)
			next = min(next, time.Duration(max(0, until+0.5-unixSeconds(h.now()))*float64(time.Second)))
		}
		if left := deadline.Sub(h.now()); left > 0 {
			next = min(next, left)
		}
		if !awaitRecord(ctx, next, cur, changed) {
			return running, transient
		}
	}
}

// awaitRecord waits for the session record to change, the launch's supervisor (when cur names one that still runs) to exit, or d.
// It reports false when ctx ended. A nil changed (a store with no signal) leaves d as the only thing that ends it.
func awaitRecord(ctx context.Context, d time.Duration, cur *record, changed <-chan struct{}) bool {
	wakes := []<-chan struct{}{changed}
	if cur != nil && cur.rec.SupervisorPID > 0 {
		exited, stop := events.ExitChan(cur.rec.SupervisorPID)
		defer stop()
		select {
		case <-exited: // gone already: the read just made saw it
		default:
			wakes = append(wakes, exited)
		}
	}
	return sampler.PauseOrWake(ctx, max(d, time.Millisecond), wakes...) == nil
}

// answerUp is `up`'s answer, worded for where the call came from.
func (h *Up) answerUp(ctx context.Context, c *service.Request, started time.Time, res map[string]any) (service.Reply, error) {
	device, waited := string(c.Device), h.now().Sub(h.typed(c, started))
	if f := h.openAfterAll(ctx, c, res); f != nil {
		return h.refuseLaunch(c, "up", started, f), nil
	}
	if c.Private(device) && res["ok"] == true {
		res["private"] = true
	}
	if said := sayGoesWithSession(c, device); said != "" && res["ok"] == true && res["already"] != true {
		res[goesField] = said
	}
	if res["ok"] == true && res["already"] != true {
		if said := sayFakes(h.read(ctx, cmp.Or(str(res, "device"), device))); said != "" {
			res["fakes"] = said
		}
	}
	h.keepSleep(ctx, c, res)
	return h.answerLaunch(c, "up", started, res, func(m status.Marks, o map[string]any) []string {
		lines := upLines(m, o, c.Origin, waited)
		if line := sleepLine(o); line != "" {
			lines = append(lines, line)
		}
		if o["private"] == true {
			lines = append(lines, privateLines(device)...)
		}
		return lines
	})
}

// sayFakes says that the app met fakes of `net fake` from its first call: they waited for this device's name, so whoever starts it need not
// be who asked for them, and an app whose every call fails would else look broken.
func sayFakes(r *record) string {
	if r == nil {
		return ""
	}
	n, _ := r.doc["net_fakes"].(float64)
	switch {
	case n < 1:
		return ""
	case n == 1:
		return "1 fake that waited for this start answers in the server's place: frostline net calls shows it, frostline net clear takes it back"
	}
	return fmt.Sprintf("%.0f fakes that waited for this start answer in the server's place: frostline net calls shows them, frostline net clear takes them back", n)
}

// goesField is what `up` says of a device that ends with the agent's session.
const goesField = "ends_with_session"

// sayGoesWithSession tells an agent whose shell started a device without a name what becomes of it, "" for every other caller and device: a
// device with a name stays, and so does each that a person's shell starts.
func sayGoesWithSession(c *service.Request, device string) string {
	switch goes, data := c.GoesWithSession(device); {
	case data:
		return "this device ends with your agent session, and its app data goes with it; one started with --device NAME stays and keeps its data" + whenDone
	case goes: // a session that somebody gave a name keeps the data for who comes back to it
		return "this device ends with your agent session; one started with --device NAME stays up" + whenDone
	}
	return ""
}

// whenDone is what an agent does with a device that it leaves up: five of ten that did said nothing of it (MEASURED 2026-12-25).
const whenDone = ". When done, take it down or tell the person it is up."

const mcpInstall = "frostline mcp install"

// upLines is what a person reads of a launch (no colour): what is on screen, what needs their attention and what to type next.
// Its seconds are the ones they waited, from the command to this answer. The launch's own timings and the cache's admission are the
// JSON's alone.
func upLines(m status.Marks, o map[string]any, from wire.Origin, waited time.Duration) []string {
	app, _ := o["app"].(map[string]any)
	name := str(app, "display")
	if name == "" {
		name = strings.TrimSuffix(str(app, "app_name"), ".app")
		if name == "" {
			name = "the app"
		}
	}
	lines := []string{m.OK + " " + name + " is on screen  (" + status.HumanTime(waited.Seconds()) + ")"}
	if o["state"] == "booting" {
		lines[0] = m.OK + " Device is booting · frostline wait --for ready"
	}
	if at, ok := o["reached"].(*reached); ok {
		for _, note := range []string{at.OwnCopy, at.NewerBuild, at.OtherBuild} {
			if note != "" {
				lines = append(lines, "  Build       "+note)
			}
		}
	}
	if older := str(o, "newer_build"); older != "" {
		lines = append(lines, "  Build       "+older)
	}
	if said := str(o, "fakes"); said != "" {
		lines = append(lines, "  Server      "+said)
	}
	if said := str(o, goesField); said != "" {
		lines = append(lines, "  Session     "+said)
	}
	if shot := str(o, "screenshot"); shot != "" {
		lines = append(lines, "  Screenshot  "+shot)
	}
	if warn := str(o, "memory_pressure"); warn != "" {
		lines = append(lines, "  Memory      "+warn, "              frostline limits")
	}
	if probe, ok := o["backend_probe"].(map[string]any); ok {
		text := str(probe, "message")
		if text == "" {
			text = fmt.Sprintf("%v HTTP %v", probe["origin"], probe["http_status"])
		}
		lines = append(lines, "  Backend     "+text)
	}
	if metal, ok := o["metal"].(map[string]any); ok && str(metal, "hint") != "" {
		lines = append(lines, "  Metal       off: "+str(metal, "hint"))
	}
	if line := webglLine(o); line != "" {
		lines = append(lines, line)
	}
	if life, ok := o["lifetime"].(map[string]any); ok {
		if scale, _ := life["time_scale"].(float64); scale > 1 {
			host, _ := life["host_minutes"].(float64)
			appMin, _ := life["app_minutes"].(float64)
			lines = append(lines, fmt.Sprintf("  Lives       %g host min = %g app min at --time-scale %d  (--minutes is host time)", host, appMin, int(scale)))
		}
	}
	// The serve origin is a call through a context (api/https forces it): the person is on their own machine, where `mcp install`
	// adds the server to their agents. A bare `mcp` is that server on stdio and only waits; on the box, install adds it to the
	// box's own agents and --connect prints the command for another machine.
	agents := "frostline mcp install  (agents on this box; another machine: frostline mcp --connect)"
	see := "frostline view  (live, in your browser) · frostline look --out phone.png"
	if from == wire.OriginServe {
		// view runs on the box alone; a picture asked for through a context is saved on the person's own machine
		agents, see = mcpInstall, "frostline look --out phone.png"
	}
	return append(lines, "  See it      "+see, `  Drive it    frostline look · frostline tap "A LABEL" · frostline tap 200 400`, "  Agents      "+agents, "  Stop        frostline down")
}

// Handle answers one relaunch call.
func (h *Relaunch) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.RelaunchArgs](c.Args)
	if !ok {
		return service.Reply{}, failure(wire.CodeUsage, "relaunch takes no arguments of that kind")
	}
	tgt := launchTarget(c)
	spec := relaunchSpec(args)
	if own, ok := ctx.Value(ownBuildKey{}).(ownBuild); ok { // an `up --state`: the build that is filed now
		spec.AppPath, spec.AppBuild = own.Path, own.Filed
	}
	if c.InputFile == nil { // a folder is measured as it is filed
		if f := h.Add.runsThere(deref(args.App), deref(h.runningOn(ctx, tgt.Device)), startsAgain); f != nil {
			return h.refuseUnstarted(c, "relaunch", started, f), nil // before the app that runs is touched
		}
	}
	var ups *launches
	if h.Down != nil {
		ups = h.Down.ups
	}
	mark := ups.restarting(tgt.Device) // from here a `down` of the device calls a restart off
	defer ups.restarted(mark, nil)
	cleared := "" // the old records that went to make room for the folder
	if c.InputFile != nil {
		upload := ports.BootSpec{App: args.App, Runtime: h.runningOn(ctx, tgt.Device)}
		filed, failed := h.Add.installUpload(ctx, c, tgt, h.Runtime, &upload, deref(args.App), "", startsAgain)
		if failed != nil {
			return h.refuseLaunch(c, "relaunch", started, failed), nil
		}
		spec.AppPath, spec.AppBuild, cleared = filed.Path, filed.Build, filed.Cleared
		defer letGo(filed)
	}
	var sessions DownSessions
	if h.Down != nil {
		sessions = h.Down.Sessions
		// a request no look has read yet: the generation this relaunch ends takes its log with it
		h.Down.WebGL.Check(ctx, tgt.Device, "")
	}
	unlock, err := h.restarts.lock(ctx, cmp.Or(tgt.Device, soloKey), "the relaunch of "+cmp.Or(tgt.Device, "the solo device"), holderOf(c))
	if err != nil { // another relaunch of this device is still running
		f := service.Fail(service.ClassTimeout, err.Error()+"; nothing was stopped or started")
		f.Step = nextstep.Frostline("status").Hint("is the other relaunch done? Then give this one again")
		return h.refuseUnstarted(c, "relaunch", started, f), nil
	}
	defer unlock() // a relaunch that waited here reads the launch the other one made
	plan, held := h.restartFor(ctx, c, args, cmp.Or(tgt.Device, soloKey))
	if plan != nil {
		return h.restart(ctx, c, started, tgt.Device, plan, mark)
	}
	if h.Wake != nil {
		h.Wake(ctx, tgt.Device)
	}
	res, err := h.Runtime.Relaunch(ctx, tgt, &spec)
	if err != nil {
		return h.refuseLaunch(c, "relaunch", started, launchFailure(err, deref(args.App), "relaunch")), nil
	}
	if h.Add != nil {
		h.stampLaunch(ctx, h.Add.Store, cmp.Or(tgt.Device, soloKey), "", spec.AppPath)
	}
	answer := plain(res)
	tellCleared(answer, cleared)
	return h.answerLaunch(c, "relaunch", started, h.sayHeldWebGL(ctx, sessions, tgt.Device, held, answer), relaunchLines)
}

// relaunchLines is frostline_human.RENDER.relaunch (no colour).
func relaunchLines(m status.Marks, o map[string]any) []string {
	took, _ := o["relaunch_s"].(float64)
	did, why := " Relaunched  (", ""
	switch o["replaced"] {
	case "app":
		did = " Relaunched the app  ("
	case "services":
		did, why = " Relaunched the app and the device's services  (", str(o, "why")
	}
	if o["restarted"] == true {
		did, why = " Restarted the device  (", "" // the WebGL line says why
	}
	lines := []string{m.OK + did + status.HumanTime(took) + ")"}
	if why != "" {
		lines = append(lines, "  "+why)
	}
	if ended := str(o, "app_ended"); ended != "" { // it ended at its start and runs now
		lines = append(append(lines, "  "+ended), nextstep.Frostline("logs", "--native").Hint("what the first one said").Said(str(o, "device")).Lines()...)
	}
	if line := webglLine(o); line != "" {
		lines = append(lines, line)
	}
	return lines
}

var errUploadName = errors.New("the directory source must be an absolute .app path")

// installUpload is frostline_commands.lifecycle.install_upload: the install a caller's launch makes of an app folder it
// uploaded (`up` or `relaunch --app DIR`). It is filed under the caller's own name in the registry, replacing only an earlier
// upload of the same name, never an app someone added. The folder is staged and checked while the runtime checks the device (the step's
// own, as the caller); only then it is filed, and the LaunchServices prep of the app is queued. It answers the filed build,
// which the launch is given beside the path: another may be filed under the same name (every Flutter app is a Runner.app) before
// the launch has copied this one. start is what a refusal for a later iOS advises.
func (h *Add) installUpload(ctx context.Context, c *service.Request, tgt ports.RunAs, runtime ports.Booter, spec *ports.BootSpec,
	app, named string, start ports.Starting) (filed *ports.AppAdded, failed *service.Failure) {
	check := admission(ctx, runtime, tgt, spec)
	defer check.leave()
	filed, failed = h.takeUpload(ctx, c, spec, app, named, start, check)
	if failed != nil { // a launch that may not start is refused for that, whatever else is wrong with it
		if err := check.allowed(); err != nil {
			return nil, failureOf(err)
		}
	}
	return filed, failed
}

// check is the runtime's check of a launch (ports.Booter.Admit), which runs while the caller's build is taken in: 0.15 s, and most launches
// give the build that is installed already.
type check struct {
	done   chan struct{}
	err    error
	taking context.Context // ends when the launch is refused: no more of the build is copied then
	leave  context.CancelFunc
}

func admission(ctx context.Context, runtime ports.Booter, tgt ports.RunAs, spec *ports.BootSpec) *check {
	checking, leave := context.WithCancel(ctx)
	taking, refused := context.WithCancel(checking)
	k, asked := &check{done: make(chan struct{}), taking: taking, leave: leave}, *spec // what the caller adds to its spec later is the launch's alone
	go func() {
		defer close(k.done)
		if k.err = runtime.Admit(checking, tgt, &asked); k.err != nil {
			refused()
		}
	}()
	return k
}

// allowed waits for the check. Whatever a launch changes before it starts comes after this.
func (k *check) allowed() error {
	<-k.done
	return k.err
}

// takeUpload is installUpload while check runs. The build that is installed already needs no answer of the check: nothing is changed for it,
// and the launch itself makes the same check as it begins.
func (h *Add) takeUpload(ctx context.Context, c *service.Request, spec *ports.BootSpec, app, named string, start ports.Starting,
	check *check) (filed *ports.AppAdded, failed *service.Failure) {
	stage := func(why string) *service.Failure {
		return cliFail("stage", why, map[string]any{"next": throughCommand()})
	}
	selected := app
	if selected == "" {
		selected = named
	}
	if selected == "" || (app != "" && named != "") || !filepath.IsAbs(selected) || filepath.Ext(selected) != ".app" || slices.Contains(strings.Split(selected, "/"), "..") {
		_ = errUploadName
		return nil, stage("could not stage app: invalid app input archive")
	}
	stem := strings.TrimSuffix(filepath.Base(selected), ".app")
	if problem := lifecycle.AppNameError(stem); problem != "" {
		return nil, cliFail("usage", "could not install the selected app: "+problem, map[string]any{"next": nextstep.Help("app add")})
	}
	rel := lifecycle.NamespacedApp(stem, "", false)
	noRoom := func(err error) *service.Failure {
		refused := stageRoomRefusal(err)
		said := map[string]any{"next": refused.Step}
		if refused.Why != "" {
			said["why"] = refused.Why
		}
		return cliFail(refused.Class, refused.What, said)
	}
	held, err := h.reserve(check.taking, c, check.allowed) //nolint:contextcheck // check.taking is the call's own, and ends with a refusal too
	if err != nil {
		return nil, noRoom(err)
	}
	defer held.release()
	staged, err := h.Store.Stage(check.taking, ports.AppStage{Copy: func(dst io.Writer, limit int64) (int64, error) { return wire.Quarantine(dst, c.InputFile, limit) }, //nolint:contextcheck // as above
		Grow: held.grow, Admit: held.admit, Root: filepath.Base(selected), Shown: filepath.Base(selected), Tree: c.InputKind == wire.FDInDir})
	if errors.Is(err, ports.ErrNoRoom) {
		return nil, noRoom(err)
	}
	if err != nil {
		return nil, uploadFailure(err)
	}
	defer func() { _ = staged.Close() }()
	defer func() {
		if filed != nil {
			filed.Cleared = held.cleared
		}
	}()
	if same := h.Store.SameBuild(rel, staged); same != nil { // this build is installed already, however it got there
		if refusal := h.Store.CheckRuns(rel, deref(spec.Runtime), start); refusal != nil { // for a later iOS than this launch's
			letGo(same)
			return nil, uploadFailure(refusal)
		}
		return same, nil
	}
	if refused := check.allowed(); refused != nil {
		return nil, failureOf(refused)
	}
	added, err := h.Store.Install(staged, &ports.AppPlan{Sig: staged.Sig(), Via: "upload", Runtime: deref(spec.Runtime), Source: selected, Start: start})
	if errors.Is(err, ports.ErrAddedApp) {
		return nil, cliFail("usage", "could not install the selected app: an app named "+rel+" was added with different files, and a launch does not replace an added app; nothing was launched",
			map[string]any{"next": nextstep.Frostline("app", "add", selected).
				Hint("it puts this build in the added one's place: then give the same call again. To keep both, rename the .app bundle")})
	}
	if err != nil {
		return nil, uploadFailure(err)
	}
	if deref(spec.Runtime) == "" { // that prep starts the app on the default runtime, which this one may not run on
		// the LaunchServices prep, not the warm-up launch
		_ = h.warm(ctx, c, WarmApp{Path: added.Path, Name: added.Name, BundleID: deref0(added.Info.BundleID), OwnLocalhost: isSet(spec.OwnLocalhost)})
	}
	return added, nil
}

// runsThere refuses the registry app the call names exactly when the chosen runtime (a setup key, "" the default one), or the one its
// device runs, cannot load it: an `up --runtime` of a later iOS filed it. start is what the refusal advises. A name
// `up` resolves loosely is left to the launch, and one of iOS's own apps (settings, safari) starts from the chosen runtime, whatever is
// filed under it.
func (h *Add) runsThere(target, runtime string, start ports.Starting) *service.Failure {
	name := strings.TrimSuffix(target, ".app")
	if _, its := lifecycle.SystemBundle(target); its {
		return nil
	}
	if h == nil || h.Store == nil || name == "" || strings.HasPrefix(name, "/") || strings.Contains(name, "..") {
		return nil
	}
	if _, found := h.Store.Existing(name); !found {
		return nil
	}
	refusal := h.Store.CheckRuns(name, runtime, start)
	if refusal == nil {
		return nil
	}
	return cliFail(refusal.Class, refusal.What, map[string]any{"why": refusal.Why, "next": refusal.Step})
}

// startsUp is how an up or an add starts its app on the iOS it needs: an up of it, on the device of the call.
func startsUp(app string, flag ...string) nextstep.Step {
	return nextstep.Frostline(append([]string{"up", app}, flag...)...)
}

// startsAgain is startsUp for a relaunch: the device has to start again for another iOS, and nobody here knows who works on it.
func startsAgain(_ string, flag ...string) nextstep.Step {
	how := "without --runtime"
	if len(flag) != 0 {
		how = "with " + strings.Join(flag, " ")
	}
	return nextstep.StartAgain(how)
}

// runningOn is the setup key of the runtime the device's session runs, nil for the default one or no session: a relaunch brings its
// app to that runtime.
func (h *Relaunch) runningOn(ctx context.Context, device string) *string {
	if h.Down == nil || h.Down.Sessions == nil {
		return nil
	}
	raw, found, err := h.Down.Sessions.Get(ctx, cmp.Or(device, soloKey))
	var session struct {
		Variant string `json:"variant"`
	}
	if err != nil || !found || json.Unmarshal(raw, &session) != nil {
		return nil
	}
	return runtimeOf(session.Variant)
}

// runtimeOf is the setup key of the runtime that a session's variant names, nil for the default one.
func runtimeOf(variant string) *string {
	for _, tok := range variantTokens(variant) {
		if key, ok := strings.CutPrefix(tok, "runtime."); ok {
			return &key
		}
	}
	return nil
}

// uploadFailure is an error of the install as the launch says it: the refusal of the caller's app in its class, else a
// failure to stage.
func uploadFailure(err error) *service.Failure {
	var refusal *ports.AppError
	if errors.As(err, &refusal) {
		fields := map[string]any{}
		if !refusal.Step.IsZero() {
			fields["next"] = refusal.Step
		}
		if refusal.Why != "" {
			fields["why"] = refusal.Why
		}
		return cliFail(refusal.Class, "could not install the selected app: "+refusal.What, fields)
	}
	return cliFail("stage", "could not install the selected app", map[string]any{"next": nextstep.Help("app add")})
}
