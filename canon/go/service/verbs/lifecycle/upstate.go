package lifecycleverbs

import (
	"bytes"
	"cmp"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"math/bits"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"frostline/api/wire"
	"frostline/domain/flowplan"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/internal/sampler"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// UpState is up's --state RUN:STATE (take-over is core, founder 12-16): a device at one state of a kept flow run, with the same
// handle as any up. Two ways get there, and the answer's `reached` says which and how long it took:
//
//	copy    a paused copy of the state (an earlier `up --state RUN:STATE --paused` left it) is resumed, its screen is checked
//	        against the one it was paused on, and its session is moved under the caller's device name (a live session there
//	        swaps places with it and goes down)
//	replay  the device runs the run's app (an up when nothing runs there) and the run's flow up to the state; the labels the
//	        flow asserted there must be on screen
//
// Which build: people change their code and come back to the same place, so the replay starts what is filed now under the run's
// app, and says when that is not the build of the run (statebuild.go).
//
// A copy that fails its check goes down and the replay runs, saying why. --paused replays and then pauses the device: it is a
// copy for a later up --state. Each copy is a device with an `at_state` note in its session record; nothing else keeps them.
type UpState struct {
	Runs    ports.FlowRunStore
	Flows   ports.FlowRuns
	Pauser  ports.DevicePauser
	Observe ports.ObserverOpener
	// Sessions is the session store `_session` serves: the records, their merges and the move of a copy's session.
	Sessions *Session
	// Down stops a device as the caller's own call (DecodeDown makes its words); DecodeTest makes the flow's, DecodeUp an up's.
	Down                             service.Handler
	DecodeDown, DecodeTest, DecodeUp service.ArgsDecoder
	// Relaunch gives a device that is up the build that is filed now (nil: it keeps its own).
	Relaunch       service.Handler
	DecodeRelaunch service.ArgsDecoder
	// Forget drops the pause gate's cached answer for a device (nil: no gate).
	Forget func(device string)
	// Now is the clock (nil: time.Now).
	Now func() time.Time
	// Recheck is how long a thawed copy that missed its check is given before the one read more (0: thawRecheck).
	Recheck time.Duration
}

const (
	// anchorBits is how far a thawed copy's screen may be from the one it was paused on (64-bit difference hash).
	anchorBits = 10
	// thawRecheck: the first read after a thaw can miss labels the app has (review measured 2 of 30 states).
	thawRecheck = 300 * time.Millisecond
	// replayWall bounds a replay of the run's flow.
	replayWall = 10 * time.Minute
	// turnWait is how long a replay waits after its flow for a call that came in between: a launch or a down ends within it.
	turnWait = time.Minute
)

// atState is a device's `at_state` note: the state of the kept run it was brought to, and for a copy, the screen it was paused on.
type atState struct {
	Run    ports.FlowRunID `json:"run"`
	State  string          `json:"state"`
	By     string          `json:"by,omitempty"`
	DHash  string          `json:"dhash,omitempty"`
	Labels []string        `json:"labels,omitempty"`
	Step   int             `json:"step"`
	// FrozenAt is when a copy was paused (0: not a copy, or not yet paused); Taken is when an up --state claimed it.
	FrozenAt float64 `json:"frozen_at,omitempty"`
	Taken    float64 `json:"taken,omitempty"`
	Copy     bool    `json:"copy,omitempty"`
}

// atStateRecord is what up --state reads of a session record.
type atStateRecord struct {
	AtState *atState        `json:"at_state"`
	ID      string          `json:"id"`
	Phase   string          `json:"state"`
	Device  string          `json:"device"`
	Variant string          `json:"variant"`
	App     json.RawMessage `json:"app"`
	Up      float64         `json:"t_up"` // when its launch began
}

func (u *UpState) now() time.Time {
	if u.Now != nil {
		return u.Now()
	}
	return time.Now()
}

func (u *UpState) forget(device string) {
	if u.Forget != nil {
		u.Forget(device)
	}
}

// reached is the answer's `reached`.
type reached struct {
	build    *builds         // the answer's `build`, of a device that was up
	Bits     *int            `json:"bits,omitempty"`
	Run      ports.FlowRunID `json:"run"`
	State    string          `json:"state"`
	Via      string          `json:"via"`
	Copy     string          `json:"copy,omitempty"`
	Fallback string          `json:"fallback,omitempty"`
	// OtherBuild says that the device does not run the build the run ran on ("not the build of the run: ...").
	OtherBuild string `json:"other_build,omitempty"`
	// OwnCopy says that the device runs the run's app from a copy, as another app, or none, is filed under its name now.
	OwnCopy string `json:"own_copy,omitempty"`
	// NewerBuild says that the device was up with another build of the app than the one filed now, and which of the two it runs since.
	NewerBuild string  `json:"newer_build,omitempty"`
	MS         float64 `json:"ms"`
	ThawMS     float64 `json:"thaw_ms,omitempty"`
	CheckMS    float64 `json:"check_ms,omitempty"`
	UpMS       float64 `json:"up_ms,omitempty"`
	ReplayMS   float64 `json:"replay_ms,omitempty"`
	Step       int     `json:"step"`
	Paused     bool    `json:"paused,omitempty"`
}

// stateUsage is a refusal of an up --state the caller words wrong.
func stateUsage(message string, next nextstep.Step) *service.Failure {
	return cliFail("usage", message, map[string]any{"next": next})
}

// newRun is the way on of a call that names no flow run this core keeps.
func newRun(what string) nextstep.Step { return nextstep.Help("test flow").Hint(what) }

// handleState answers an up --state call.
func (h *Up) handleState(ctx context.Context, c *service.Request, args *schema.UpArgs, started time.Time) (service.Reply, error) {
	u := h.State
	if u == nil {
		return h.refuseUnstarted(c, "up", started, cliFail("unsupported", "this core keeps no flow runs: up --state needs a newer kit", nil)), nil
	}
	run, plan, state, f := u.resolve(ctx, c, deref(args.State))
	if f != nil {
		return h.refuseUnstarted(c, "up", started, f), nil
	}
	if app := cmp.Or(deref(args.Target), deref(args.App)); app != "" && run.App != "" && app != run.App {
		return h.refuseUnstarted(c, "up", started, stateUsage("run "+string(run.ID)+" is a run of "+run.App+", not "+app,
			nextstep.Frostline("up", "--state", string(run.ID)+":"+state.ID).Hint("no app: the run names it"))), nil
	}
	device := string(c.Device)
	if device == "" || device == soloKey || device == ports.SoloDevice {
		return h.refuseUnstarted(c, "up", started, stateUsage("up --state starts a named device",
			nextstep.Frostline("device", "list").Hint("give the same call with --device and a name: one of the list, or a new one"))), nil
	}
	paused := args.Paused != nil && *args.Paused
	if paused && launchShaped(args, c) != "" { // a copy is taken by a plain up --state, which never names what the copy was launched with
		return h.refuseUnstarted(c, "up", started, stateUsage("--paused makes a copy for a plain up --state to take: it takes no launch options",
			nextstep.Frostline("up", "--state", deref(args.State), "--paused").Hint("the copy alone, without the launch options"))), nil
	}
	took := &reached{Run: run.ID, State: state.ID, Step: state.Step, Paused: paused}
	switch {
	case paused, c.Pinned: // a pinned token reaches only its own device: no copy is moved into it
	case launchShaped(args, c) != "":
		took.Fallback = "the call names launch options a paused copy was not launched with: " + launchShaped(args, c)
	default:
		if reply, ok := h.takeCopy(ctx, c, run, state, took, started); ok {
			return reply, nil
		}
	}
	return h.replayState(ctx, c, args, run, plan, state, took, started)
}

// launchShaped names how an up --state call has its device launched (--requires, secrets, an environment, a locale, an uploaded
// app, ...), "" when it names nothing: a paused copy was launched without such options, so only a replay's fresh launch honours
// them. How long the device lives and how long the call waits shape no launch, and neither does an option left at its
// zero value, which the CLI sends for every option it was not given (MEASURED lab 6, 12-17: every take was replayed).
func launchShaped(args *schema.UpArgs, c *service.Request) string {
	sub := *args
	sub.State, sub.Paused, sub.Target, sub.App, sub.Minutes, sub.Deadline, sub.Timeout, sub.Queue, sub.NoWait = nil, nil, nil, nil, nil, nil, nil, nil, nil
	var named []string
	raw, err := json.Marshal(&sub)
	var fields map[string]json.RawMessage
	if err != nil || json.Unmarshal(raw, &fields) != nil {
		return "its options"
	}
	for k, v := range fields {
		switch string(v) {
		case "null", "false", "0", `""`, "[]", "{}":
		default:
			named = append(named, "--"+strings.ReplaceAll(k, "_", "-"))
		}
	}
	if len(c.LaunchSecrets) > 0 {
		named = append(named, "launch secrets")
	}
	if c.InputFile != nil { // an uploaded app: not the copy's
		named = append(named, "an uploaded app")
	}
	slices.Sort(named)
	return strings.Join(named, ", ")
}

// resolve reads RUN:STATE: the kept run, its flow's plan and the state.
func (u *UpState) resolve(ctx context.Context, c *service.Request, handle string) (*flowRun, *flowplan.Plan, flowplan.State, *service.Failure) {
	id, name, ok := strings.Cut(handle, ":")
	if !ok || id == "" || name == "" {
		return nil, nil, flowplan.State{}, stateUsage("--state takes RUN:STATE: a flow run (the flow_run a test flow answered) and one of its states or a step number",
			newRun("the answer of a flow names its run and the states of it"))
	}
	doc, tree, found, err := u.Runs.FlowRun(ctx, ports.FlowRunID(id))
	if err != nil {
		return nil, nil, flowplan.State{}, failureOf(err)
	}
	run := &flowRun{}
	if !found || json.Unmarshal(doc, run) != nil {
		return nil, nil, flowplan.State{}, cliFail("not-found", "no flow run "+id+" is kept here (a core keeps its newest 50)",
			map[string]any{"next": newRun("run the flow again: its answer names the new run")})
	}
	if c.Foreign(run.By) {
		return nil, nil, flowplan.State{}, service.CustodyFailure(&c.Caller, "flow run "+id)
	}
	if c.Pinned && (run.Device == "" || run.Device != string(c.Device)) { // as a snapshot: only what ran on the pinned device
		f := service.Fail(service.ClassPermission, "flow run "+id+" did not run on device "+string(c.Device)+
			", the device this token is pinned to: a pinned token replays only that device's flow runs")
		f.Step = newRun("run the flow on this device: its answer names the run")
		return nil, nil, flowplan.State{}, f.WithText("refused_by", "pin")
	}
	held := &flowTree{tar: tree, file: strings.TrimPrefix(strings.TrimPrefix(run.File, strings.TrimSuffix(run.Root, "/")), "/")}
	text, err := held.text()
	var plan *flowplan.Plan
	if err == nil {
		plan, err = flowplan.Read(text)
	}
	if err != nil || plan == nil {
		return nil, nil, flowplan.State{}, cliFail("error", "flow run "+id+" cannot be read: "+fmt.Sprint(err), nil)
	}
	state, why := untilStep(plan, name)
	if why != "" {
		return nil, nil, flowplan.State{}, stateUsage(strings.Replace(why, "--until "+name, "--state "+handle, 1), nextstep.Step{})
	}
	run.tree = held
	return run, plan, state, nil
}

// takeCopy takes a paused copy of the state into the caller's device, when one is ready and passes its check. ok false: no copy
// was taken (took.Fallback says why when one was tried), and nothing was changed on the caller's device.
func (h *Up) takeCopy(ctx context.Context, c *service.Request, run *flowRun, state flowplan.State, took *reached, started time.Time) (service.Reply, bool) {
	u := h.State
	device := string(c.Device)
	for range 4 { // a copy another take claimed first, or one that failed its check, makes way for the next
		key, rec, raw := u.pick(ctx, c, run.ID, state.Step, device)
		if rec == nil {
			return service.Reply{}, false
		}
		why := u.claim(ctx, key, rec, raw)
		if why == "" {
			var reply service.Reply
			if reply, why = h.thawCopy(ctx, c, run, key, rec, took, started); why == "" {
				return reply, true
			}
		}
		took.Fallback = why
		slog.Info("up --state: a copy was not taken", "copy", key, "why", why)
	}
	return service.Reply{}, false
}

// pick is the oldest paused copy of run's step the caller may take: a live record at another key whose note says it was paused
// there, made by no other agent session, with the localhost of the launch it replaces, if device runs one. raw is the note as stored, for the
// claim's compare.
func (u *UpState) pick(ctx context.Context, c *service.Request, run ports.FlowRunID, step int, device string) (string, *atStateRecord, json.RawMessage) {
	all, err := u.Sessions.Store.Sessions(ctx)
	if err != nil {
		return "", nil, nil
	}
	now := unixSeconds(u.now())
	var live map[string]any // the launch that the copy replaces
	if json.Unmarshal(all[device], &live) != nil || !runsAnApp(live) {
		live = nil
	}
	var best string
	var bestRec *atStateRecord
	var bestRaw json.RawMessage
	for key, doc := range all {
		var rec atStateRecord
		var fields map[string]json.RawMessage
		if key == device || json.Unmarshal(doc, &rec) != nil || json.Unmarshal(doc, &fields) != nil {
			continue
		}
		at := rec.AtState
		// an agent's call takes only the copies its own session made; a person's, those no agent session made
		if at == nil || !at.Copy || at.Run != run || at.Step != step || at.FrozenAt == 0 || !claimLapsed(at.Taken, now) || rec.Phase != "ready" ||
			at.By != runBy(c) {
			continue
		}
		if live != nil && lifecycle.OwnLocalhost(rec.Variant) != lifecycle.OwnLocalhost(str(live, "variant")) {
			continue
		}
		if bestRec != nil && at.FrozenAt >= bestRec.AtState.FrozenAt {
			continue
		}
		var folder string
		// a copy stays at the name it was paused under: a session a take moved off it is a device in use, whatever its note
		// still says
		if json.Unmarshal(fields["stop_dir"], &folder) != nil || folder == "" || filepath.Base(folder) != key {
			continue
		}
		if same, err := u.Sessions.sameOwner(ctx, device, key); err != nil || !same { // another member's copy is theirs
			continue
		}
		best, bestRec, bestRaw = key, &rec, fields["at_state"]
	}
	return best, bestRec, bestRaw
}

// staleClaim is how long a copy's claim holds: a take thaws, checks and moves its copy within seconds, so a claim older than this
// is one whose up --state ended before it finished (the core stopped), and the copy may be taken again.
const staleClaim = 60.0

// claimLapsed says whether a copy claimed at taken (unix seconds; 0: never) is free to take at now.
func claimLapsed(taken, now float64) bool { return taken == 0 || now-taken > staleClaim }

// claim marks the copy taken, only if its note is still the one read (another take claims it at most once).
func (u *UpState) claim(ctx context.Context, key string, rec *atStateRecord, raw json.RawMessage) string {
	note := *rec.AtState
	note.Taken = unixSeconds(u.now())
	doc, _ := json.Marshal(map[string]any{"id": rec.ID, "at_state": note}) //nolint:errchkjson // plain values
	wrote, _, err := u.Sessions.Store.MergeSession(ctx, key, doc, []string{"at_state"}, map[string]json.RawMessage{"at_state": raw})
	switch {
	case err != nil:
		return "copy " + key + " could not be claimed (" + err.Error() + ")"
	case !wrote:
		return "copy " + key + " was taken by another up --state"
	}
	rec.AtState = &note
	return ""
}

// thawCopy resumes a claimed copy, checks it and moves it under the caller's device name; a why when it was not used (the copy
// then goes down).
func (h *Up) thawCopy(ctx context.Context, c *service.Request, run *flowRun, key string, rec *atStateRecord, took *reached,
	started time.Time) (service.Reply, string) {
	u := h.State
	device := string(c.Device)
	drop := func(why string) (service.Reply, string) {
		bg := context.WithoutCancel(ctx)
		if _, err := u.Pauser.Resume(bg, model.DeviceID(key)); err == nil {
			u.forget(key)
		}
		go u.down(bg, c, key, rec.ID)
		return service.Reply{}, why
	}
	why, own := h.outdated(rec)
	if why != "" {
		return drop("copy " + key + " was not taken: " + why)
	}
	t0 := u.now()
	if _, err := u.Pauser.Resume(ctx, model.DeviceID(key)); err != nil {
		return drop("copy " + key + " could not be thawed (" + err.Error() + ")")
	}
	u.forget(key)
	thawed := u.now()
	var bitsOff int
	bitsOff, why = u.check(ctx, key, rec.AtState, true)
	if why != "" {
		_ = sampler.PauseOrWake(ctx, cmp.Or(u.Recheck, thawRecheck)) // the app draws a moment after its thaw; ctx's end fails the read
		bitsOff, why = u.check(ctx, key, rec.AtState, true)
	}
	if why != "" {
		return drop("copy " + key + " was not at the state after its thaw: " + why)
	}
	checked := u.now()
	claimed, _, f := h.claimStarted(ctx, c, device)
	if f != nil {
		_, _ = u.Pauser.Pause(context.WithoutCancel(ctx), model.DeviceID(key))
		u.forget(key)
		u.release(ctx, key, rec)
		return h.refuseLaunch(c, "up", started, f), ""
	}
	used, err := u.place(ctx, device, key, rec.ID)
	if claimed {
		made := rec.ID
		if err != nil {
			made = ""
		}
		h.launched(ctx, c, device, made)
	}
	if err != nil {
		return drop("copy " + key + " could not be moved to " + device + " (" + err.Error() + ")")
	}
	u.forget(device)
	note := *rec.AtState
	note.Copy, note.FrozenAt, note.Taken = false, 0, 0
	doc, _ := json.Marshal(map[string]any{"id": rec.ID, "at_state": note}) //nolint:errchkjson // plain values
	if _, _, err = u.Sessions.Store.MergeSession(ctx, device, doc, []string{"at_state"}, nil); err != nil {
		slog.Warn("up --state: the taken copy's note could not be written", "device", device, "err", err)
	}
	if used != "" {
		go u.down(context.WithoutCancel(ctx), c, key, used)
	}
	took.Via, took.Copy, took.Bits, took.OwnCopy = "copy", key, &bitsOff, own
	took.ThawMS, took.CheckMS, took.MS = sinceMS(t0, thawed), sinceMS(thawed, checked), sinceMS(t0, u.now())
	answer := map[string]any{"ok": true, "device": device, "session": rec.ID, "reached": took}
	var app map[string]any
	if json.Unmarshal(rec.App, &app) == nil && app != nil {
		answer["app"] = app
		took.OtherBuild = otherBuild(run, app)
	}
	reply, _ := h.answerUp(ctx, c, started, answer)
	return reply, ""
}

// release gives a claimed copy back (it was not taken): its note loses its claim.
func (u *UpState) release(ctx context.Context, key string, rec *atStateRecord) {
	note := *rec.AtState
	note.Taken = 0
	doc, _ := json.Marshal(map[string]any{"id": rec.ID, "at_state": note}) //nolint:errchkjson // plain values
	_, _, _ = u.Sessions.Store.MergeSession(context.WithoutCancel(ctx), key, doc, []string{"at_state"}, nil)
}

// place moves session id at key under device: a live session there swaps places with it, and is the session to stop ("" when
// device held none).
func (u *UpState) place(ctx context.Context, device, key, id string) (used string, err error) {
	raw, found, err := u.Sessions.Get(ctx, device)
	if err != nil {
		return "", err
	}
	var cur atStateRecord
	if found && json.Unmarshal(raw, &cur) == nil && !recordOver(cur.Phase) && cur.ID != "" {
		swapped, swapErr := u.Sessions.swap(ctx, device, key, cur.ID, id)
		if swapErr == nil && !swapped {
			swapErr = errors.New("a session changed while it was moved")
		}
		return cur.ID, swapErr
	}
	return "", u.Sessions.move(ctx, device, key, id)
}

// down stops session id on device as the caller's own call, with no warm-pool refill.
func (u *UpState) down(ctx context.Context, c *service.Request, device, id string) {
	if u.DecodeDown == nil || u.Down == nil {
		return
	}
	raw, _ := json.Marshal(map[string]any{"session": id, "no_refill": true}) //nolint:errchkjson // plain values
	args, err := u.DecodeDown(raw)
	if err == nil {
		var reply service.Reply
		if reply, err = u.Down(ctx, lentCall(c, device, "down", args)); err == nil && reply.Err != nil {
			err = errors.New(reply.Err.Message)
		}
	}
	if err != nil {
		slog.Warn("up --state: down", "device", device, "err", err)
	}
}

// checkLooks is how often check looks for labels that are missing from a screen of which a part was not read.
const checkLooks = 4

// check reads device's screen against a state's anchor: every label must be on screen, and, with picture, the screen within
// anchorBits of the one recorded. It answers the bits off and why not ("" when it holds).
func (u *UpState) check(ctx context.Context, device string, at *atState, picture bool) (int, string) {
	if picture && len(at.Labels) == 0 && at.DHash == "" { // a copy is taken on what its note says it shows: a note of nothing is no copy
		return 0, "the copy's note records neither labels nor a picture"
	}
	obs, err := u.Observe(ctx, model.DeviceID(device))
	if err != nil {
		return 0, "the screen could not be read (" + err.Error() + ")"
	}
	missing, looks := "", 0
	err = sampler.Until(ctx, sampler.Retry, cmp.Or(u.Recheck, thawRecheck), func(ctx context.Context) (bool, error) {
		screen, readErr := obs.Read(ctx, true)
		if readErr != nil {
			return false, fmt.Errorf("read the screen: %w", readErr)
		}
		missing, looks = "", looks+1
		if lost := missingLabels(at.Labels, screenLabels(&screen)); len(lost) > 0 {
			missing = "missing “" + strings.Join(lost, "”, “") + "”" + screen.Cut.But()
		}
		return missing == "" || screen.Cut == nil || looks == checkLooks, nil // they may be in the part that was not read
	})
	if err != nil {
		return 0, "the screen could not be read (" + err.Error() + ")"
	}
	if missing != "" {
		return 0, missing
	}
	if !picture || at.DHash == "" {
		return 0, ""
	}
	frame, err := obs.Frame(ctx)
	if err != nil {
		return 0, "the screen could not be read (" + err.Error() + ")"
	}
	var want [8]byte
	if n, err := hex.Decode(want[:], []byte(at.DHash)); err != nil || n != len(want) {
		return 0, "the copy's recorded picture is unreadable"
	}
	got := dhash(frame)
	off := 0
	for i, b := range got {
		off += bits.OnesCount8(b ^ want[i])
	}
	if off > anchorBits {
		return off, fmt.Sprintf("the picture differs (%d of 64 bits)", off)
	}
	return off, ""
}

// screenLabels are the words a screen shows: each node's label, text and value.
func screenLabels(s *ports.Screen) []string {
	out := make([]string, 0, len(s.Nodes))
	for i := range s.Nodes {
		n := &s.Nodes[i]
		for _, w := range []string{n.Label, n.Text, n.Value} {
			if w != "" {
				out = append(out, w)
			}
		}
	}
	return out
}

// missingLabels are the anchor texts no label on screen matches. A flow's text is a regular expression matched in full, case
// folded, as Maestro reads it; one that is not a valid expression matches itself.
func missingLabels(want, seen []string) []string {
	var lost []string
	for _, text := range want {
		re, err := regexp.Compile(`(?is)^(?:` + javaEscapes(text) + `)$`)
		match := func(label string) bool {
			return strings.EqualFold(strings.TrimSpace(label), strings.TrimSpace(text)) || (err == nil && re.MatchString(strings.TrimSpace(label)))
		}
		if !slices.ContainsFunc(seen, match) {
			lost = append(lost, text)
		}
	}
	return lost
}

// javaEscapes is a flow's pattern as RE2 reads it: Maestro's (Java's) regular expressions take a backslash before any character
// that is not a letter or digit ("Trail\ running" is what Python's re.escape writes), RE2 only before punctuation.
func javaEscapes(text string) string {
	var b strings.Builder
	for i := 0; i < len(text); i++ {
		if text[i] != '\\' || i+1 == len(text) {
			b.WriteByte(text[i])
			continue
		}
		next := text[i+1]
		i++
		switch {
		case next < utf8.RuneSelf && (unicode.IsLetter(rune(next)) || unicode.IsDigit(rune(next)) || unicode.IsPunct(rune(next)) ||
			unicode.IsSymbol(rune(next))):
			b.WriteByte('\\')
			b.WriteByte(next)
		default: // a space or a character past ASCII stands for itself
			b.WriteString(regexp.QuoteMeta(string(next)))
		}
	}
	return b.String()
}

// dhash is a frame's 64-bit difference hash: a 9x8 grey thumbnail (area means), each bit one pixel brighter than its right neighbour.
func dhash(p ports.Pixels) [8]byte {
	var grey [8][9]uint64
	var out [8]byte
	if p.Width < 9 || p.Height < 8 || len(p.RGBA) < p.Width*p.Height*4 {
		return out
	}
	for y := range 8 {
		y0, y1 := y*p.Height/8, (y+1)*p.Height/8
		for x := range 9 {
			x0, x1 := x*p.Width/9, (x+1)*p.Width/9
			var sum, n uint64
			for yy := y0; yy < y1; yy += max(1, (y1-y0)/16) {
				row := p.RGBA[yy*p.Width*4:]
				for xx := x0; xx < x1; xx += max(1, (x1-x0)/16) {
					o := xx * 4
					sum += (uint64(row[o])*299 + uint64(row[o+1])*587 + uint64(row[o+2])*114) / 1000
					n++
				}
			}
			grey[y][x] = sum / max(n, 1)
		}
	}
	for y, row := range &grey {
		left := row[0]
		for x, v := range row[1:] {
			if left > v {
				out[y] |= 1 << (7 - x)
			}
			left = v
		}
	}
	return out
}

// replayState brings the caller's device to the state by the run's flow: an up of the run's app when the device runs nothing,
// then the flow's steps up to the state, then its labels checked; --paused pauses the device there as a copy.
func (h *Up) replayState(ctx context.Context, c *service.Request, args *schema.UpArgs, run *flowRun, plan *flowplan.Plan,
	state flowplan.State, took *reached, started time.Time) (service.Reply, error) {
	u := h.State
	device := string(c.Device)
	t0 := u.now()
	answer, live, f := h.stateDevice(ctx, c, args, run, took)
	if f != nil {
		return h.refuseLaunch(c, "up", started, f), nil
	}
	fresh := !live // the app was started a moment ago
	if live {
		if fresh, f = h.takeFiled(ctx, c, plan, state.Step, took); f != nil {
			return h.refuseLaunch(c, "up", started, f), nil
		}
	}
	upped := u.now()
	if fresh {
		took.UpMS = sinceMS(t0, upped)
	}
	if r := h.read(ctx, device); r != nil {
		app, _ := r.doc["app"].(map[string]any)
		took.OtherBuild = otherBuild(run, app)
	}
	but := "" // a changed app is the first thing to think of when the flow does not get there
	for _, note := range []string{took.NewerBuild, took.OtherBuild} {
		if note != "" {
			but += " (" + note + ")"
		}
	}
	note := atState{Run: run.ID, State: state.ID, Step: state.Step, Labels: state.Labels, By: runBy(c), Copy: took.Paused}
	if id := str(answer, "session"); id != "" { // before the flow's launchApp: the device keeps no prepared devices
		doc, _ := json.Marshal(map[string]any{"id": id, "at_state": note}) //nolint:errchkjson // plain values
		_, _, _ = u.Sessions.Store.MergeSession(ctx, device, doc, []string{"at_state"}, nil)
	}
	if why := u.replay(ctx, c, run, plan, state.Step, fresh); why != "" {
		return h.refuseLaunch(c, "up", started, cliFail("launch-failed", "the replay of flow run "+string(run.ID)+" to "+state.ID+" failed: "+why+but,
			map[string]any{"device": device, "reached": took, "next": nextstep.Frostline("--device", device, "look").Hint("the screen it stopped on")})), nil
	}
	took.ReplayMS = sinceMS(upped, u.now())
	if _, why := u.check(ctx, device, &note, false); why != "" {
		return h.refuseLaunch(c, "up", started, cliFail("launch-failed", "the replay reached another screen than "+state.ID+": "+why+but,
			map[string]any{"device": device, "reached": took, "next": nextstep.Frostline("--device", device, "look")})), nil
	}
	took.Via = "replay"
	if took.Paused {
		if f := u.freeze(ctx, device, str(answer, "session"), &note); f != nil {
			return h.refuseLaunch(c, "up", started, f), nil
		}
	}
	took.MS = sinceMS(t0, u.now())
	answer["reached"] = took
	if took.build != nil {
		answer["build"] = took.build
	}
	return h.answerUp(ctx, c, started, answer)
}

// stateDevice is the caller's device running the run's app: the answer of the up that started it (live false), or of the device
// as it runs (live true). A device that runs another app is refused.
func (h *Up) stateDevice(ctx context.Context, c *service.Request, args *schema.UpArgs, run *flowRun, took *reached) (map[string]any,
	bool, *service.Failure) {
	device := string(c.Device)
	r := h.read(ctx, device)
	var moved map[string]any // the record of a session that goes down here for a fresh launch
	if r != nil && !terminal(str(r.doc, "state")) && movedIn(r.doc, device) {
		moved = r.doc
		// a session a take moved here from its copy's name: its relaunch (the flow's launchApp) leaves its control server
		// reading the folder of the name it started under (MEASURED lab 4: 30 of 30 replays onto a taken device read no
		// screen). It goes down and the replay starts from a fresh launch, as on a device that runs none.
		h.State.down(ctx, c, device, str(r.doc, "id"))
		r = h.read(ctx, device)
	}
	// a warm-pool standby waits for its app: the up below claims it, as any up does (MEASURED lab 4: an up --state that read one
	// as a device that runs the app left it a standby, not at the state)
	if r != nil && runsAnApp(r.doc) {
		app, _ := r.doc["app"].(map[string]any)
		source := str(app, "source")
		if runs := str(app, "bundle_id"); run.Build.Bundle != "" && runs != "" && runs != run.Build.Bundle {
			return nil, false, cliFail("busy", "device "+device+" runs "+runs+", and flow run "+string(run.ID)+" ran "+run.Build.Bundle,
				map[string]any{"next": nextstep.Frostline("--device", device, "status").
					Hint("give this up a device of its own, with another name after --device, or stop this one once nobody needs it")})
		}
		if run.Build.Bundle == "" && run.App != "" && !strings.HasSuffix(strings.TrimSuffix(source, "/"), "/"+run.App+".app") {
			return nil, false, cliFail("busy", "device "+device+" runs another app than "+run.App+", the run's",
				map[string]any{"next": nextstep.Frostline("--device", device, "status").
					Hint("give this up a device of its own, with another name after --device, or stop this one once nobody needs it")})
		}
		own := lifecycle.OwnLocalhost(str(r.doc, "variant"))
		if isSet(args.OwnLocalhost) && !own || isSet(args.MachineLocalhost) && own { // as a plain up says it
			without := "a localhost of its own"
			if own {
				without = "this machine's localhost"
			}
			return nil, false, cliFail("busy", "device "+device+" is up without "+without+": whose localhost it has is decided when it starts",
				map[string]any{"next": nextstep.Frostline("--device", device, "status").
					Hint("give this up a device of its own, with another name after --device, or stop this one once nobody needs it")})
		}
		return map[string]any{"ok": true, "already": true, "device": device, "session": str(r.doc, "id"), "app": r.doc["app"]}, true, nil
	}
	if run.App == "" {
		return nil, false, stateUsage("flow run "+string(run.ID)+" ran on the app that was up, and device "+device+" runs none",
			nextstep.Frostline("app", "list").Hint("start the run's app on "+device+" first, then give this up again"))
	}
	sub := *args
	sub.State, sub.Paused, sub.Target, sub.App = nil, nil, &run.App, nil
	if f := h.runtimeChoice(&sub); f != nil {
		return nil, false, f
	}
	words := map[string]any{}
	raw, err := json.Marshal(&sub)
	if err == nil {
		err = json.Unmarshal(raw, &words)
	}
	standsIn := moved != nil && !isSet(args.OwnLocalhost) && !isSet(args.MachineLocalhost)
	if standsIn {
		sameLocalhost(words, str(moved, "variant"))
	}
	var decoded service.Args
	if err == nil {
		raw, err = json.Marshal(words)
	}
	if err == nil {
		decoded, err = h.State.DecodeUp(raw)
	}
	if err != nil {
		return nil, false, failureOf(err)
	}
	start, release, f := h.runsApp(ctx, device, deref(sub.Runtime), run, took)
	if f != nil {
		return nil, false, f
	}
	defer release()
	inner := *c // its answer comes back as the reply's result: this call answers once, with reached
	inner.Args, inner.Reply, inner.Stdout, inner.StandsIn = decoded, wire.ReplyTyped, io.Discard, standsIn
	reply, err := h.Handle(start, &inner)
	if err != nil {
		return nil, false, failureOf(err)
	}
	var answer map[string]any
	if reply.Err != nil || json.Unmarshal(reply.Result, &answer) != nil || answer == nil || answer["ok"] != true {
		why := "the up of " + run.App + " failed"
		if reply.Err != nil {
			why += ": " + reply.Err.Message
		}
		return nil, false, cliFail("launch-failed", why, nil)
	}
	return answer, false, nil
}

// runsAnApp says whether the session doc is a live launch of somebody's app, and no warm-pool standby that waits for one.
func runsAnApp(doc map[string]any) bool {
	state := str(doc, "state")
	return doc != nil && !terminal(state) && state != "standby" && !unclaimedStandby(doc, true)
}

// movedIn says whether the session doc stored at device started under another name (a take, or a prepared device's swap,
// moved it here). A swap rewrites the record's device; its stop_dir stays the folder of the name it started under, as
// preparedRecord.folder reads it.
func movedIn(doc map[string]any, device string) bool {
	folder := str(doc, "stop_dir")
	return device != "" && folder != "" && filepath.Base(folder) != device
}

// replay runs the run's flow on the caller's device up to step n (dropLaunch: less its leading plain launchApp, the app having
// just been started), answering why it failed ("" when every step passed).
func (u *UpState) replay(ctx context.Context, c *service.Request, run *flowRun, plan *flowplan.Plan, n int, dropLaunch bool) string {
	cut, dropped, err := run.tree.cut(plan, n, dropLaunch)
	if err != nil {
		return err.Error()
	}
	if dropped && n == 1 {
		return "" // the step is the launch itself, which the up made
	}
	words := map[string]any{"action": "flow", "file": run.File, "flow_root": run.Root}
	if run.App != "" && run.Build.Bundle == "" { // else the device was judged by its bundle id, and the name may be another app's by now
		words["app"] = run.App
	}
	if run.AppID != "" {
		words["app_id"] = run.AppID
	}
	raw, _ := json.Marshal(words) //nolint:errchkjson // plain values
	args, err := u.DecodeTest(raw)
	if err != nil {
		return "the flow's words: " + err.Error()
	}
	var out bytes.Buffer
	runCtx, stop := context.WithTimeout(ctx, replayWall)
	defer stop()
	// A step that is a call on the device itself (pressKey home, setDarkMode, addMedia) would wait for this one's turn for ever.
	back := func() <-chan struct{} { return nil }
	if c.StandAside != nil {
		back = c.StandAside()
	}
	ran, err := u.Flows.Run(runCtx, &ports.FlowStep{Env: c.Env, Stdout: &out, Stderr: io.Discard, Output: string(wire.OutputJSON),
		Device: string(c.Device), Args: args.Argv(), RunOwnerOnly: c.RunOwnerOnly, Tree: copier(cut)})
	var report struct {
		Failure struct {
			Step  any    `json:"step"`
			Cmd   string `json:"cmd"`
			Error string `json:"error"`
		} `json:"failure"`
		Message string `json:"message"`
		OK      bool   `json:"ok"`
	}
	_ = json.Unmarshal(bytes.TrimSpace(out.Bytes()), &report)
	again := true // the device is this call's again: what comes now looks at its screen and may pause it
	if resumed := back(); resumed != nil {
		limit := time.NewTimer(turnWait)
		defer limit.Stop()
		select {
		case <-resumed:
		case <-ctx.Done():
			again = false
		case <-limit.C:
			again = false
		}
	}
	switch {
	case err != nil && !ran.Started:
		return "the flow did not start (" + err.Error() + ")"
	case ran.Code == 0 && report.OK && !again:
		return "another call had the device when the flow had ended"
	case ran.Code == 0 && report.OK:
		return ""
	case report.Failure.Cmd != "":
		step := fmt.Sprint(report.Failure.Step)
		if dropped { // the engine numbered the steps of the flow without its launch
			var k int
			if _, scanErr := fmt.Sscan(step, &k); scanErr == nil {
				step = fmt.Sprint(k + 1)
			}
		}
		return "step " + step + " (" + report.Failure.Cmd + "): " + report.Failure.Error
	}
	return cmp.Or(report.Message, fmt.Sprintf("the flow ended with status %d", ran.Code))
}

// freeze records the screen of a device at its state and pauses it: a copy for a later up --state.
func (u *UpState) freeze(ctx context.Context, device, id string, note *atState) *service.Failure {
	obs, err := u.Observe(ctx, model.DeviceID(device))
	var frame ports.Pixels
	if err == nil {
		frame, err = obs.Frame(ctx)
	}
	if err != nil {
		return cliFail("error", "the copy's screen could not be read: "+err.Error(), nil)
	}
	sum := dhash(frame)
	note.DHash = hex.EncodeToString(sum[:])
	if _, err = u.Pauser.Pause(ctx, model.DeviceID(device)); err != nil {
		return cliFail("session", "device "+device+" could not be paused: "+err.Error(), map[string]any{"next": nextstep.Frostline("--device", device, "status").
			Hint("it may still run: when it does, `down` with its name stops the copy that this up began")})
	}
	u.forget(device)
	note.FrozenAt = unixSeconds(u.now())
	doc, _ := json.Marshal(map[string]any{"id": id, "at_state": note}) //nolint:errchkjson // plain values
	if wrote, _, mergeErr := u.Sessions.Store.MergeSession(ctx, device, doc, []string{"at_state"}, nil); mergeErr != nil || !wrote {
		return cliFail("error", "the copy's record could not be written", nil)
	}
	return nil
}
