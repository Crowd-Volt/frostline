package lifecycleverbs

import (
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
	"frostline/domain/lifecycle"
	"frostline/domain/status"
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
	Reads
}

// Native is `up`, ready to register: a launch is a state change that the device check decides late (a device nobody has
// started, a slot another account may claim), and a down or a relaunch must be able to reach the device while the launch waits.
// A call that names no device means the caller's own default device on a team box, never the solo session (REVIEW-1799 B1).
func (h *Up) Native() service.Native {
	return service.Native{Name: "up", Handle: h.Handle, Repeat: service.Converges, Gate: service.LateWrite, Concurrent: true, OwnDevice: true}
}

// Relaunch serves `frostline relaunch`: the app of the live session restarted by the runner, the record settled by the step.
type Relaunch struct {
	Runtime ports.Booter
	Add     *Add
	Reads
}

// Native is `relaunch`, ready to register (see Up.Native).
func (h *Relaunch) Native() service.Native {
	return service.Native{Name: "relaunch", Handle: h.Handle, Repeat: service.Converges, Gate: service.LateWrite, Concurrent: true, OnLiveDevice: true}
}

// launchExit is frostline_core.EXIT for the classes a launch answers with (anything else is a plain error, 1).
func launchExit(class string) (exit int, code wire.Code) {
	switch class {
	case "usage", "permission":
		code = wire.CodeUsage
		if class == "permission" {
			code = wire.CodeDenied
		}
		return 2, code
	case "no-session", "session":
		return 3, wire.CodeNoSession
	case "busy", "full":
		return 4, wire.CodeBusy
	case "timeout":
		return 5, wire.CodeDeadline
	case "gone":
		return 6, wire.CodeDeviceFailure
	case "not-found":
		return 7, wire.CodeDeviceFailure
	case "launch-failed":
		return 8, wire.CodeDeviceFailure
	case "disk":
		return 9, wire.CodeDeviceFailure
	case "verify":
		return 10, wire.CodeDeviceFailure
	case "unsupported", "no-first-frame":
		return 12, wire.CodeDeviceFailure
	case "still":
		return 17, wire.CodeDeviceFailure
	case "stage":
		return 125, wire.CodeUsage
	case "device-failed":
		return 20, wire.CodeDeviceFailure
	case "tool-failed":
		return 21, wire.CodeDeviceFailure
	case "internal":
		return 22, wire.CodeDeviceFailure
	}
	return 1, wire.CodeDeviceFailure
}

// launchNext is frostline_core.NEXT_BY_KIND for the classes a launch answers with: the next step of an error that names none.
var launchNext = map[string]string{ //nolint:gochecknoglobals // a fixed table
	"no-session":     "frostline up NAME   (frostline apps lists the names; frostline status says what is running)",
	"busy":           "frostline down   (or use another device: --device d2)",
	"timeout":        "frostline screenshot, then frostline wait-for LABEL --timeout 20 (or wait-stable --timeout 20)",
	"not-found":      "frostline ui-tree --compact   (the visible labels), or wait-for LABEL --timeout 10",
	"launch-failed":  "frostline doctor --last",
	"verify":         "frostline doctor",
	"error":          "frostline doctor --last",
	"internal":       "frostline report --out /tmp   (a bundle to attach)",
	"unsupported":    "frostline update   (a newer kit may have it)",
	"disk":           "free disk space (frostline doctor lists what Frostline keeps), then retry",
	"session":        "frostline status   (the session changed), then start the recording again",
	"cleanup-failed": "ask the administrator to check cleanup helper permissions and retry down",
	// the classes a take answers with beyond a launch's (frostline_core.NEXT_BY_KIND)
	"capture-start":  "frostline record --status DIR",
	"session-ended":  "frostline up NAME --minutes N   (a take records one session: start it with more --minutes; frostline status shows the time left)",
	"no-first-frame": "frostline status, then frostline screenshot PATH to check the device display",
	"still":          "frostline record DIR --start-on-motion --background, then the action, then frostline record --stop DIR   (--min-frames 1 keeps a take of a still screen)",
	"ownership":      "record into a new output directory (the existing take is kept as it is)",
	"publication":    "keep the recording named in the message and ask the administrator to check the outputs directory",
}

// refuseLaunch is frostline_core's Fail for `up` or `relaunch` (cmd): the JSON object on stdout (the human line on stderr),
// the exit of its class.
func (r *Reads) refuseLaunch(c *service.Request, cmd string, started time.Time, f *ports.StopFailure) service.Reply {
	exit, code := launchExit(f.Class)
	obj := map[string]any{"ok": false, "cmd": cmd, "error": f.Class, "message": f.Message}
	for k, v := range f.Fields {
		obj[k] = v
	}
	next := ""
	if raw, ok := f.Fields["next"]; ok {
		_ = json.Unmarshal(raw, &next) // the fields are raw JSON: a string only after decoding
	}
	if next == "" {
		switch f.Class {
		case "usage":
			next = "frostline " + cmd + " --help"
		default:
			next = launchNext[f.Class]
		}
		if next != "" {
			obj["next"] = next
		}
	}
	obj["ms"] = round1(float64(r.now().Sub(started).Microseconds()) / 1000)
	body, err := json.Marshal(obj)
	if err != nil {
		body = nil
	}
	out, text := c.Stdout, string(body)+"\n"
	if c.Output != wire.OutputJSON {
		marks := status.UnicodeMarks
		if r.Marks != nil {
			marks = r.Marks(c)
		}
		out, text = c.Stderr, strings.Join(launchFailureLines(marks, f, next), "\n")+"\n"
	}
	if out != nil {
		_, _ = fmt.Fprint(out, text)
	}
	return service.Reply{Code: exit, Started: true, Err: &wire.Error{Code: code, Message: f.Message, Effect: wire.EffectNone, Data: body}}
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
func launchFailureLines(m status.Marks, f *ports.StopFailure, next string) []string {
	why := rawText(f.Fields, "why")
	if why == "" {
		why = launchWhy[f.Class]
	}
	lines := failureLines(m, f.Message, why, next)
	var options []string
	if raw, ok := f.Fields["next_options"]; ok {
		_ = json.Unmarshal(raw, &options)
	}
	for _, alt := range options {
		if alt != next {
			lines = append(lines, "  Or:    "+alt)
		}
	}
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
		return r.refuseLaunch(c, cmd, started, stopFailure(class, message, fields)), nil
	}
	return r.reply(c, cmd, started, res, func(m status.Marks) []string { return lines(m, res) })
}

// launchTarget is who the steps run as: the caller (the service for the service's own call), with the call's environment. An
// admin's --force (the owner gate: act on another account's device) goes to the steps beside the verb's own words.
func launchTarget(c *service.Request, args service.Args) ports.RunAs {
	t := target(c, string(c.Device))
	t.Env = c.Env
	t.Force = args.Force()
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

// bootSpec is the call's typed arguments as the runtime's launch: `--force` stays only where it is the verb's own (with
// --clear-state, beside the keychain words), else it is the owner gate's and went with the target.
func bootSpec(a *schema.UpArgs, secrets map[string]string) ports.BootSpec {
	spec := ports.BootSpec{App: a.App, Appearance: a.Appearance, AutoAllowAlerts: a.AutoAllowAlerts, Autocorrect: a.Autocorrect,
		ClearState: a.ClearState, Cpus: a.Cpus, Deadline: a.Deadline, Dev: a.Dev, DeviceType: a.DeviceType, Doctor: a.Doctor,
		Ephemeral: a.Ephemeral, ExecHost: a.ExecHost, FrameRate: a.FrameRate, FromDevice: a.FromDevice, FromLimitMib: a.FromLimitMib,
		Idle: a.Idle, KeepKeychain: a.KeepKeychain, Keychain: a.Keychain, Label: a.Label, Language: a.Language, Locale: a.Locale,
		Location: a.Location, Minutes: a.Minutes, Name: a.Name, NoRecipe: a.NoRecipe, NoWait: a.NoWait, NoWarm: a.NoWarm,
		NonBlinkingCursor: a.NonBlinkingCursor, Posture: a.Posture, Prediction: a.Prediction, Profile: a.Profile,
		ReduceMotion: a.ReduceMotion, Scale: a.Scale, Sigtrace: a.Sigtrace, Slots: a.Slots, Standby: a.Standby,
		StandbyIdle: a.StandbyIdle, StatusBar941: a.StatusBar941, StatusBarTime: a.StatusBarTime, TakeOverData: a.TakeOverData,
		Target: a.Target, TimeScale: a.TimeScale, Timeout: a.Timeout, Timezone: a.Timezone, UITimeout: a.UiTimeout, Variant: a.Variant,
		FixtureRoute: a.FixtureRoute, SecretEnv: a.SecretEnv, Secrets: secrets}
	if isSet(a.ClearState) {
		spec.Force = a.Force
	}
	for _, arg := range a.AppArg {
		spec.AppArg = append(spec.AppArg, ports.BootArg{Text: arg.Text, Secret: arg.Secret})
	}
	return spec
}

// relaunchSpec is the call's typed arguments as the runtime's relaunch (see bootSpec for --force).
func relaunchSpec(a *schema.RelaunchArgs) ports.RelaunchSpec {
	spec := ports.RelaunchSpec{App: a.App, AppOnly: a.AppOnly, ClearState: a.ClearState, Deadline: a.Deadline, KeepAllState: a.KeepAllState,
		KeepKeychain: a.KeepKeychain, Keychain: a.Keychain, StateFrom: a.StateFrom, Timeout: a.Timeout, Until: a.Until, Reset: a.Reset}
	if isSet(a.ClearState) {
		spec.Force = a.Force
	}
	return spec
}

// Handle answers one up call.
func (h *Up) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.UpArgs](c.Args)
	if !ok {
		return service.Reply{}, failure(wire.CodeUsage, "up takes no arguments of that kind")
	}
	tgt := launchTarget(c, c.Args)
	secrets, err := launchSecrets(c.LaunchSecrets)
	if err != nil {
		return h.refuseLaunch(c, "up", started, stopFailure("usage", err.Error(), nil)), nil
	}
	spec := bootSpec(args, nil)
	if c.InputFile != nil {
		path, failed := h.Add.installUpload(ctx, c, tgt, h.Runtime, &spec, deref(args.App), deref(args.Target))
		if failed != nil {
			return h.refuseLaunch(c, "up", started, failed), nil
		}
		spec.AppPath = path
	}
	spec.Secrets = secrets // only the launch itself reads them, never the device check or the upload's install
	begun, err := h.Runtime.Boot(ctx, tgt, &spec)
	if err != nil {
		return h.refuseLaunch(c, "up", started, failureOf(err)), nil
	}
	if begun.Done != nil {
		return h.answerLaunch(c, "up", started, plain(begun.Done), upLines)
	}
	key := soloKey
	if begun.Device != "" {
		key = begun.Device
	}
	running, transient := h.wait(ctx, key, &begun, h.progress(c, args))
	spec.Secrets = nil                          // the launch has read them
	if tgt.Device == "auto" && key != soloKey { // `auto` was the launch's to resolve: the answer is read on the device it took (REVIEW-1799 N1)
		tgt.Device = key
	}
	finished, err := h.Runtime.Settle(context.WithoutCancel(ctx), tgt, &spec, &begun, ports.Observed{Running: running, Transient: transient})
	if err != nil {
		return h.refuseLaunch(c, "up", started, failureOf(err)), nil
	}
	return h.answerLaunch(c, "up", started, plain(finished), upLines)
}

// progress is the call's view of its own wait: nothing for a call that has no stderr or whose environment says no progress.
func (h *Up) progress(c *service.Request, args *schema.UpArgs) *launchProgress {
	if c.Env["FROSTLINE_NO_PROGRESS"] != "" {
		return nil
	}
	name := deref(args.Target)
	if name == "" {
		name = filepath.Base(strings.TrimSuffix(deref(args.App), "/"))
	}
	return newLaunchProgress(c.Stderr, c.TTY.Stderr && c.Output != wire.OutputJSON, strings.TrimSuffix(name, ".app"), h.now())
}

// record is the device's session record as the wait reads it.
type record struct {
	doc map[string]any
	rec service.SessionRecord
}

func (h *Up) read(ctx context.Context, key string) *record {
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

// wait follows the launch's record until it is ready, over, or the host's time for it has run out (a ready that is being
// confirmed is given its short grace). It reports whether the supervisor still ran at the end and the reads it ignored.
func (h *Up) wait(ctx context.Context, key string, st *ports.Launch, prog *launchProgress) (running bool, transient map[string]int) {
	defer prog.done()
	transient = map[string]int{"orphan_reads": 0, "foreign_reads": 0}
	deadline := h.now().Add(time.Duration(st.WaitS * float64(time.Second)))
	pause := func(d time.Duration) bool {
		t := time.NewTimer(d)
		defer t.Stop()
		select {
		case <-t.C:
			return true
		case <-ctx.Done():
			return false
		}
	}
	for {
		cur := h.read(ctx, key)
		running = cur != nil && cur.rec.SupervisorPID > 0 && h.Judge().Judge(&cur.rec) == service.Alive
		doc := map[string]any{}
		if cur != nil {
			doc = cur.doc
		}
		verdict := pollVerdict(doc, st.Session, running)
		prog.look(h.now(), str(doc, "state"))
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
			if !pause(50 * time.Millisecond) {
				return running, transient
			}
			continue
		case "stop":
			return running, transient
		}
		next := 250 * time.Millisecond
		if str(doc, "state") == "first-ui" {
			next = 50 * time.Millisecond // canon4.23: return within 50 ms of ready
		}
		if !pause(next) {
			return running, transient
		}
	}
}

// upLines is frostline_human.r_up (no colour).
func upLines(m status.Marks, o map[string]any) []string {
	app, _ := o["app"].(map[string]any)
	name := str(app, "display")
	if name == "" {
		name = strings.TrimSuffix(str(app, "app_name"), ".app")
		if name == "" {
			name = "the app"
		}
	}
	shown := 0.0
	if boot, ok := o["boot"].(map[string]any); ok {
		shown, _ = boot["first_frame"].(float64)
	}
	if shown == 0 {
		shown, _ = o["up_s"].(float64)
	}
	lines := []string{m.OK + " " + name + " is on screen  (" + status.HumanTime(shown) + ")"}
	if o["state"] == "booting" {
		lines[0] = m.OK + " Device is booting · frostline wait --for ready"
	}
	if phases, ok := o["phases"].(map[string]any); ok && len(phases) > 0 {
		var times []string
		for _, p := range [][2]string{{"prepare_s", "prepare"}, {"device_boot_s", "boot"}, {"install_s", "install"}, {"launch_s", "launch"},
			{"first_frame_s", "first frame"}, {"settle_s", "settle"}} {
			if v, ok := phases[p[0]].(float64); ok {
				times = append(times, fmt.Sprintf("%s %gs", p[1], v))
			}
		}
		cache := "unknown"
		switch phases["cache_admitted"] {
		case true:
			cache = "admitted"
		case false:
			cache = "uncached"
		}
		lines = append(lines, "  Phases      "+strings.Join(append(times, "cache "+cache), " · "))
	}
	if shot := str(o, "screenshot"); shot != "" {
		lines = append(lines, "  Screenshot  "+shot)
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
	if life, ok := o["lifetime"].(map[string]any); ok {
		if scale, _ := life["time_scale"].(float64); scale > 1 {
			host, _ := life["host_minutes"].(float64)
			appMin, _ := life["app_minutes"].(float64)
			lines = append(lines, fmt.Sprintf("  Lives       %g host min = %g app min at --time-scale %d  (--minutes is host time)", host, appMin, int(scale)))
		}
	}
	mcp := str(o, "mcp")
	if mcp == "" {
		mcp = "frostline mcp"
	}
	return append(lines, `  Drive it    frostline tap 200 400 · frostline tap-label "Settings" · frostline ui-tree`, "  Agents      "+mcp, "  Stop        frostline down")
}

// Handle answers one relaunch call.
func (h *Relaunch) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.RelaunchArgs](c.Args)
	if !ok {
		return service.Reply{}, failure(wire.CodeUsage, "relaunch takes no arguments of that kind")
	}
	tgt := launchTarget(c, c.Args)
	spec := relaunchSpec(args)
	if c.InputFile != nil {
		upload := ports.BootSpec{App: args.App}
		path, failed := h.Add.installUpload(ctx, c, tgt, h.Runtime, &upload, deref(args.App), "")
		if failed != nil {
			return h.refuseLaunch(c, "relaunch", started, failed), nil
		}
		spec.AppPath = path
	}
	res, err := h.Runtime.Relaunch(ctx, tgt, &spec)
	if err != nil {
		return h.refuseLaunch(c, "relaunch", started, failureOf(err)), nil
	}
	return h.answerLaunch(c, "relaunch", started, plain(res), relaunchLines)
}

// relaunchLines is frostline_human.RENDER.relaunch (no colour).
func relaunchLines(m status.Marks, o map[string]any) []string {
	took, _ := o["relaunch_s"].(float64)
	return []string{m.OK + " Relaunched  (" + status.HumanTime(took) + ")"}
}

var errUploadName = errors.New("the directory source must be an absolute .app path")

// installUpload is frostline_commands.lifecycle.install_upload: the install a caller's launch makes of an app folder it
// uploaded (`up` or `relaunch --app DIR`). It is filed under the caller's own name in the registry, replacing only an earlier
// upload of the same name, never an app someone added. The device check goes first (the step's own, as the caller), then the
// folder is staged, checked and filed, and the LaunchServices prep of the app is queued. It answers the registry path.
func (h *Add) installUpload(ctx context.Context, c *service.Request, tgt ports.RunAs, runtime ports.Booter, spec *ports.BootSpec,
	app, named string) (path string, failed *ports.StopFailure) {
	if err := runtime.Admit(ctx, tgt, spec); err != nil {
		return "", failureOf(err)
	}
	stage := func(why string) *ports.StopFailure {
		return stopFailure("stage", why, map[string]any{"next": "retry through the frostline command"})
	}
	selected := app
	if selected == "" {
		selected = named
	}
	if selected == "" || (app != "" && named != "") || !filepath.IsAbs(selected) || filepath.Ext(selected) != ".app" || slices.Contains(strings.Split(selected, "/"), "..") {
		_ = errUploadName
		return "", stage("could not stage app: invalid app input archive")
	}
	w := h.who(c)
	owner := ""
	if w.Team {
		owner = w.Account
	}
	stem := strings.TrimSuffix(filepath.Base(selected), ".app")
	if problem := lifecycle.AppNameError(stem); problem != "" {
		return "", stopFailure("usage", "could not install the selected app: "+problem, map[string]any{"next": addNext})
	}
	if strings.Contains(owner, ".") {
		return "", stopFailure("permission", "could not install the selected app: app registry namespace account names cannot contain dots",
			map[string]any{"next": "ask a box administrator for an account without dots"})
	}
	rel := lifecycle.NamespacedApp(stem, owner, false)
	check := func(app lifecycle.InstalledApp) *lifecycle.AppRefusal {
		if owner == "" {
			return nil
		}
		return lifecycle.CheckAppOwner(app, owner, w.Admin, false, "add")
	}
	existing, exists := h.Store.Existing(rel)
	if exists {
		if refused := check(existing); refused != nil {
			return "", stopFailure("permission", "could not install the selected app: "+refused.Message, map[string]any{"next": refused.Next})
		}
	}
	held, err := h.reserve(ctx, c)
	if err != nil {
		refused := stageRoomRefusal(err)
		return "", stopFailure(refused.Class, refused.What, map[string]any{"next": refused.Next})
	}
	defer held.release()
	staged, err := h.Store.Stage(ctx, ports.AppStage{Copy: func(dst io.Writer, limit int64) (int64, error) { return wire.Quarantine(dst, c.InputFile, limit) },
		Grow: held.grow, Root: filepath.Base(selected), Shown: filepath.Base(selected), Tree: c.InputKind == wire.FDInDir})
	if err != nil {
		return "", uploadFailure(err)
	}
	defer func() { _ = staged.Close() }()
	sig := staged.Sig()
	if kept := h.Store.Kept(rel, sig); kept != nil {
		return kept.Path, nil
	}
	if exists && h.Store.AddedVia(rel) != "upload" { // REVIEW-1562-1563-r2 N1: a launch's upload replaces only an earlier upload
		return "", stopFailure("usage", "could not install the selected app: an app named "+rel+" is already registered, and a launch did not install it; launching this build would replace it",
			map[string]any{"next": "frostline add " + selected + "   (replace it on purpose), or rename the .app bundle"})
	}
	plan := &ports.AppPlan{Owner: owner, Sig: sig, Via: "upload"}
	if owner != "" {
		plan.Check = check
	}
	added, err := h.Store.Install(staged, plan)
	if err != nil {
		return "", uploadFailure(err)
	}
	_ = h.warm(ctx, c, WarmApp{Path: added.Path, Name: added.Name, BundleID: deref0(added.Info.BundleID)}) // the LaunchServices prep, not the warm-up launch
	return added.Path, nil
}

// uploadFailure is an error of the install as the launch says it: the refusal of the caller's app in its class, else a
// failure to stage.
func uploadFailure(err error) *ports.StopFailure {
	var refusal *ports.AppError
	if errors.As(err, &refusal) {
		fields := map[string]any{}
		if refusal.Next != "" {
			fields["next"] = refusal.Next
		}
		if refusal.Why != "" {
			fields["why"] = refusal.Why
		}
		return stopFailure(refusal.Class, "could not install the selected app: "+refusal.What, fields)
	}
	return stopFailure("stage", "could not install the selected app", map[string]any{"next": addNext})
}
