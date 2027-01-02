package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/logs"
	"frostline/domain/nextstep"
	"frostline/domain/room"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Take is one recording in the core's custody: the private folder its recorder writes, bound to the caller, the device and the
// session it was started on. The custody is the core's (cmd/frostline-core): this verb asks for it and never opens a path a
// caller named.
type Take interface {
	// Path is the take's private folder, which the capture step is told (FROSTLINE_CORE_IO_DIR); the recorder writes the folder
	// named output in it.
	Path() string
	// Check says the take's session is still the device's: it is asked right before a step starts.
	Check() error
	// Send hands the finished folder to the caller as the call's artifact; the folder is then kept as handed over.
	Send(ctx context.Context, c *service.Request) error
	// Exported says the folder has been handed to the caller.
	Exported() bool
	// Instance is the take's own name: a later take into the same folder has another.
	Instance() string
	// Foreground says a call waited for the take: it is let go once its caller has the files (`--received`).
	Foreground() bool
	// Discard removes the take unless a recorder still holds it.
	Discard(ctx context.Context) error
	Close()
}

// Takes is the core's custody of recordings. A fresh take is a new one for the call's output name; otherwise Take finds the one a
// stop or a status names (the caller's own, on this device and session).
type Takes interface {
	Take(ctx context.Context, c *service.Request, fresh bool) (Take, error)
}

// The refusals the custody gives (the verb says each in the CLI's words).
var (
	ErrTakeNone    = errors.New("no such recording")
	ErrTakeExists  = errors.New("the recording's folder is taken")
	ErrTakeSpace   = errors.New("no room for the recording")
	ErrTakeBusy    = errors.New("the recording is in use")
	ErrTakeSession = errors.New("the recording's source session is not the device's now")
	// ErrTakeForeground comes with ErrTakeBusy for a take that a `record` without --background started.
	ErrTakeForeground = errors.New("a call waits for the recording")
)

// TakeKeptError is ErrTakeExists where the name is held by a take that a call waited for and that its caller never confirmed. Device is
// the one it was recorded on ("" is the account's default), Made when it began.
type TakeKeptError struct {
	Made   time.Time
	Device string
}

func (e *TakeKeptError) Error() string {
	return "the recording's folder is taken by one that was not confirmed"
}
func (e *TakeKeptError) Unwrap() error { return ErrTakeExists }

// Record serves `frostline record` (frostline_commands.capture.record): it checks the words, keeps the take's custody, asks the
// capture step for the take, ends it on --stop and answers what a running or finished take says. The capture itself, the device
// runtime (the present record, the frame writers, the encoder), is the host's step until the runtime is Go.
type Record struct {
	Steps    ports.RecordSteps
	Folders  ports.RecordFolders
	Takes    Takes
	Sessions DownSessions
	Reads
	StopWait time.Duration
}

// Native is `record`, ready to register: a device read.
func (h *Record) Native() service.Native {
	return service.Native{Name: "record", Handle: h.Handle, Usage: recordUsage, Repeat: service.ReadOnly}
}

type recordAction int

const (
	recordForeground recordAction = iota
	recordBackground
	recordStopTake
	recordStatusTake
	recordReceivedTake
)

// recordChoice is the action the call's flags choose, and the refusal of a call whose flags do not agree (no folder, two actions,
// an option a remote caller may not ask for): the checks that need no device, in the order the CLI made them.
func recordChoice(args *schema.RecordArgs, remote bool) (recordAction, *service.Failure) {
	action := recordForeground
	chosen, received := 0, args.Received != nil
	for _, choice := range []struct {
		set    *bool
		action recordAction
	}{{args.Background, recordBackground}, {args.Stop, recordStopTake}, {args.Status, recordStatusTake}, {&received, recordReceivedTake}} {
		if isSet(choice.set) {
			action, chosen = choice.action, chosen+1
		}
	}
	if chosen > 1 {
		return action, usageFailure("choose one of --background, --stop or --status")
	}
	if args.Out == nil || *args.Out == "" {
		return action, usageFailure("record needs the folder the take is written in")
	}
	if remote {
		if f := checkRemote(args); f != nil {
			return action, f
		}
	}
	return action, nil
}

// recordUsage is the verb's check that runs before any gate (service.Native.Usage): the words of a start that need no device, which are
// the handler's own (recordChoice, and checkRecord at the unscaled clock; a remote caller's options are the handler's, from the
// call). A duration above the host's cap is a usage error whether or not the device has an app running.
func recordUsage(args service.Args) *service.Failure {
	a, ok := typedArgs[schema.RecordArgs](args)
	if !ok {
		return nil // the handler words it
	}
	action, failed := recordChoice(a, false)
	if failed != nil {
		return failed
	}
	if action != recordForeground && action != recordBackground {
		return nil
	}
	echo := echoSet{}
	if failed := checkRecord(a, echo); failed != nil {
		if len(echo) != 0 && failed.Fields["time"] == nil {
			failed.Set("time", mustRaw(map[string]any{"base": "app", "scale": 1.0, "durations": echo}))
		}
		return failed
	}
	return nil
}

// Handle answers one record call.
func (h *Record) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.RecordArgs](c.Args)
	if !ok {
		return service.Reply{}, failure(wire.CodeUsage, "record takes no arguments of that kind")
	}
	action, failed := recordChoice(args, c.Remote)
	if failed != nil {
		return h.refuseLaunch(c, "record", started, failed), nil
	}
	call := &recordCall{Record: h, c: c, args: args, started: started, action: action, echo: echoSet{}, scale: 1}
	switch action {
	case recordStopTake:
		return call.stop(ctx)
	case recordStatusTake:
		return call.status(ctx)
	case recordReceivedTake:
		return call.received(ctx)
	case recordForeground, recordBackground:
	}
	return call.start(ctx)
}

// recordCall is one call of record: the words, the clock, and what the answer will say of time.
type recordCall struct {
	started time.Time
	*Record
	c       *service.Request
	args    *schema.RecordArgs
	echo    echoSet
	session map[string]any
	raw     json.RawMessage
	action  recordAction
	scale   float64
}

func (r *recordCall) out() string { return *r.args.Out }

// device is the session key the call's device names.
func (r *recordCall) key() string {
	if r.c.Device == "" || r.c.Device == "solo" {
		return soloKey
	}
	return string(r.c.Device)
}

// load reads the device's session record and its time scale.
// errRecordMalformed is a session record that is not a JSON object: its words name no folder.
var errRecordMalformed = errors.New("the device's session record is malformed")

func (r *recordCall) load(ctx context.Context) error {
	raw, found, err := r.Sessions.Get(ctx, r.key())
	if err != nil {
		return &ports.PrivateError{What: "the device's session record could not be read", Err: err}
	}
	r.session, r.raw = nil, nil
	if found {
		if json.Unmarshal(raw, &r.session) != nil || r.session == nil {
			return errRecordMalformed
		}
		if !openSession(r.c, string(r.c.Device), r.session) { // a private device's last session, whose word has ended: there is none to this call
			r.session = nil
			return nil
		}
		r.raw = raw
		if n, ok := r.session["time_scale"].(float64); ok && n >= 1 {
			r.scale = n
		}
	}
	return nil
}

// target is who the capture step runs as: the caller, with the call's environment and an admin's --force.
func (r *recordCall) target() ports.RunAs {
	t := launchTarget(r.c)
	t.Device = string(r.c.Device)
	return t
}

// words are the call's words as the capture step parses them: the action is the step's own (start or run), never a flag.
func (r *recordCall) words() []string {
	argv := slices.Clone(r.c.Args.Argv())
	return slices.DeleteFunc(argv, func(a string) bool { return a == "--background" || a == "--stop" || a == "--status" || a == "--force" })
}

// refuse answers a refusal of the call in the CLI's words (the class's exit, JSON on stdout or the human lines on stderr).
func (r *recordCall) refuse(f *service.Failure) service.Reply {
	if len(r.echo) != 0 && f.Fields["time"] == nil {
		f.Set("time", mustRaw(r.timeBlock()))
	}
	return r.refuseLaunch(r.c, "record", r.started, f)
}

func (r *recordCall) timeBlock() map[string]any {
	return map[string]any{"base": "app", "scale": r.scale, "durations": r.echo}
}

// noSession is the refusal of a take on a device with no running app: the words of the session's end (logs.NoSession).
func (r *recordCall) noSession() service.Reply {
	state, alive := "", false
	if r.session != nil {
		state, _ = r.session["state"].(string)
		var rec service.SessionRecord
		if json.Unmarshal(r.raw, &rec) == nil {
			alive = rec.SupervisorPID > 0 && r.Judge().Judge(&rec) == service.Alive
		}
		if !alive && !terminal(state) {
			state = "failed" // an orphaned record reads failed, as the CLI shows it
		}
	}
	device := string(r.c.Device)
	if device == "solo" {
		device = ""
	}
	message, fields := logs.NoSession(r.raw, state, alive, device)
	f := cliFail("no-session", message, nil)
	for _, field := range fields {
		f.Set(field.Key, field.Value)
	}
	if state == "" {
		f.Set("state", mustRaw(nil))
	}
	return r.refuse(f)
}

// custodyFailure is a take the custody would not give, as the CLI says it.
func (r *recordCall) custodyFailure(err error) service.Reply {
	var host *ports.HostRefusal
	var kept *TakeKeptError
	switch {
	case errors.As(err, &host): // the box's setup, in words that name only the cause and the administrator's fix
		return r.refuse(cliFail("publication", host.Message, map[string]any{"next": nextstep.Words(hostHint)}))
	case errors.Is(err, ErrTakeNone):
		return r.refuseNoTake()
	case errors.As(err, &kept):
		// another folder first: the held recording may be another machine's, and two recordings in one folder mix their frames
		return r.refuse(cliFail("ownership", "nothing was recorded: the box still has a recording into "+r.out()+", made "+kept.Made.UTC().Format("2006-01-02 15:04:05 UTC")+
			", and nothing said that it arrived. It may come from another machine that uses your account",
			map[string]any{"next": takeStatus(r.out(), kept.Device).
				Hint("record into another folder. If the recording on the box is yours, the same call with --stop in place of --status returns it")}))
	case errors.Is(err, ErrTakeForeground):
		return r.refuse(cliFail("busy", "the recording into "+r.out()+" runs in the foreground of another command, or is still ending: nothing was changed",
			map[string]any{"next": takeStatus(r.out(), "").Hint("it ends after its --seconds, or with Ctrl-C in that command: then --stop with the same folder returns it. " +
				"Start a recording with --background to stop it from elsewhere")}))
	case errors.Is(err, ErrTakeBusy):
		return r.refuse(cliFail("busy", "the recording into "+r.out()+" is still ending, or another call is using it: nothing was changed",
			map[string]any{"next": takeStatus(r.out(), "").Hint("try again in a few seconds: the status says how far it is")}))
	case errors.Is(err, ErrTakeExists):
		return r.refuse(cliFail("ownership", "recording evidence already exists; use a new output directory", nil))
	case errors.Is(err, ErrTakeSpace):
		return r.refuse(takeSpaceFailure(err, "there is no room for another recording of yours",
			nextstep.Words("record a take that holds less, with --seconds or --max-mb")))
	case errors.Is(err, ErrTakeSession):
		return r.refuse(cliFail("session", "the recording's source session changed or is not running", nil))
	}
	// the custody's own words name the box's private folders: the caller is told what to do, not where; the core's journal keeps
	// them for the account's administrator
	slog.Warn("record: the take custody refused", "call", r.c.ID, "err", err)
	return r.refuse(cliFail("publication", "the recording could not be prepared on the box", nil))
}

// recordRoomWhy is why a take may be refused room with the disk far from full: it is held for what its folder may reach while it is
// recorded, in the account's share of the box beside its apps and uploads.
const recordRoomWhy = "A recording holds the room its folder may reach while it records, then what it wrote, in your share of the box with your " +
	"apps and uploads. It is kept until its device starts again or the box restarts, and once its device has stopped, for a day after it ended."

// takeSpaceFailure is a take refused room (ErrTakeSpace), in the words of the budget's refusal: which limit, what holds the room
// (the recordings among it) and this call's ask. smaller is what to do when this call asks for the most. Error `disk` is the CLI's
// kind for it.
func takeSpaceFailure(err error, message string, smaller nextstep.Step) *service.Failure {
	next := nextstep.Frostline("doctor").Hint("it lists what Frostline keeps on the disk")
	var refused *room.Refusal
	if errors.As(err, &refused) {
		message += ": " + refused.What
		next = refused.Step
		if next.Said("").Hint == room.Smaller().Said("").Hint { // the words of an upload: a take holds less by its length or its stop
			next = smaller
		}
	}
	return cliFail("disk", message, map[string]any{"next": next, "why": recordRoomWhy})
}

// refuseNoTake is a stop or a status of a folder no take of the caller's is in (the answer of the CLI client before the core served
// it: not-found, exit 2, no "why").
func (r *recordCall) refuseNoTake() service.Reply {
	f := service.Fail(service.ClassUsage, "no recording at "+r.out()+" (no running take of yours, no finished one)").WithInt("exit", 2)
	f.Name, f.Cmd, f.Started = string(service.ClassNotFound), "record", true
	f.Step = nextstep.Help("record").Hint("a take starts with --background and a folder; the same folder with --stop ends it")
	return f.Reply(r.c, r.marks(r.c))
}

// unmask puts the caller's name for the folder where the step wrote the take's private one, in every text of the answer.
func unmask(answer map[string]any, private, public string) { unmaskUnder("", answer, private, public) }

// unmaskUnder is unmask for what stands under key. A command there gets the name in its words, each quoted anew: the caller's folder may have a
// space or a quote in its name, and the private one had none.
func unmaskUnder(key string, v any, private, public string) any {
	switch x := v.(type) {
	case string:
		if key == "next" || key == "or" {
			return nextstep.Renamed(x, private, public)
		}
		return strings.ReplaceAll(x, private, public)
	case map[string]any:
		for k, item := range x {
			x[k] = unmaskUnder(k, item, private, public)
		}
		return x
	case []any:
		for i, item := range x {
			x[i] = unmaskUnder(key, item, private, public)
		}
		return x
	}
	return v
}

// answer writes the answer of a take that ended or started: the object the step or the stop made, with the time of the call.
func (r *recordCall) answer(res map[string]any) (service.Reply, error) {
	res["out"] = r.out()
	if _, has := res["time"]; !has && len(r.echo) != 0 {
		res["time"] = r.timeBlock()
	}
	delete(res, "app_ms")
	delete(res, "time_scale")
	if r.scale > 1 {
		ms := round1(float64(r.now().Sub(r.started).Microseconds()) / 1000)
		res["app_ms"], res["time_scale"] = round1(ms/r.scale), int64(r.scale)
	}
	delete(res, "ms")
	return r.answerLaunch(r.c, "record", r.started, res, recordLines)
}

// plainNumbers is a step's answer as the object the verb works on, numbers kept as written.
func plainNumbers(a ports.StopAnswer) map[string]any {
	out := make(map[string]any, len(a))
	for k, v := range a {
		dec := json.NewDecoder(bytes.NewReader(v))
		dec.UseNumber()
		var value any
		if dec.Decode(&value) == nil {
			out[k] = value
		}
	}
	return out
}

// number is a JSON number of an answer as a float (0 for anything else).
func number(v any) float64 {
	switch x := v.(type) {
	case json.Number:
		f, _ := x.Float64()
		return f
	case float64:
		return x
	case int:
		return float64(x)
	case int64:
		return float64(x)
	}
	return 0
}

// start serves a take that starts: --background asks the step to start the recorder and returns once it writes; without it the
// take runs to its end in this call and its folder is then the call's artifact.
func (r *recordCall) start(ctx context.Context) (service.Reply, error) {
	if err := r.load(ctx); err != nil {
		f := failure(wire.CodeDeviceFailure, service.Cause("record", err, err.Error()))
		f.Step = nextstep.Words(service.InCoreLog)
		return service.Reply{}, f
	}
	if f := checkRecord(r.args, r.echo); f != nil {
		return r.refuse(f), nil
	}
	if r.session == nil || str(r.session, "state") != "ready" || !r.alive() {
		return r.noSession(), nil
	}
	if f := checkRecordSession(r.args, r.scale, r.echo); f != nil {
		return r.refuse(f), nil
	}
	take, err := r.Takes.Take(ctx, r.c, true)
	if err != nil {
		return r.custodyFailure(err), nil
	}
	defer take.Close()
	r.announce(take)
	in := &ports.RecordIn{Argv: r.words(), Work: take.Path(), Commit: commitWith(r.c.Commit, take), RunOwnerOnly: r.c.RunOwnerOnly}
	background := r.action == recordBackground
	var answered ports.StopAnswer
	if background {
		answered, err = r.Steps.Start(ctx, r.target(), in)
	} else {
		in.Stderr = maskWriter(r.c.Stderr, [2]string{output(take), r.out()}, [2]string{take.Path(), "the recording"})
		answered, err = r.Steps.Run(ctx, r.target(), in)
	}
	switch {
	case errors.Is(err, ports.ErrNotCommitted):
		// the sender or its authorization changed between admission and the step's start: nothing started
		_ = take.Discard(context.WithoutCancel(ctx))
		return service.RefusedFailure().Outcome(), nil
	case err != nil && !background && (r.finished(take) || r.Folders.Kept(output(take))):
		// the take ran and ended in a failure of its own (a still screen, no first frame), or its recorder was cut off with frames on the
		// disk: its folder is kept and handed over
		failed := failureOf(err)
		if sent := r.deliver(ctx, take); sent != nil {
			return *sent, nil
		}
		return r.refuse(r.unmasked(failed, take)), nil
	case err != nil:
		_ = take.Discard(context.WithoutCancel(ctx)) // nothing a caller could stop or collect
		return r.refuse(r.unmasked(failureOf(err), take)), nil
	}
	res := plainNumbers(answered)
	unmask(res, output(take), r.out())
	if background && res["ok"] == false {
		_ = take.Discard(context.WithoutCancel(ctx)) // the recorder did not start: nothing a caller could stop, and its space is free
	}
	if !background {
		if sent := r.deliver(ctx, take); sent != nil {
			return *sent, nil
		}
	}
	return r.answer(res)
}

// alive says the device's session record has a running supervisor.
func (r *recordCall) alive() bool {
	var rec service.SessionRecord
	return json.Unmarshal(r.raw, &rec) == nil && rec.SupervisorPID > 0 && r.Judge().Judge(&rec) == service.Alive
}

// finished says the take's folder holds a take that ended, whatever its verdict.
func (r *recordCall) finished(take Take) bool { return r.Folders.Complete(output(take)) }

// unmasked is a step's refusal with the caller's name for the take's folder in its words.
func (r *recordCall) unmasked(f *service.Failure, take Take) *service.Failure {
	private := output(take)
	f.Message, f.Next = strings.ReplaceAll(f.Message, private, r.out()), nextstep.Renamed(f.Next, private, r.out())
	for k, v := range plainNumbers(f.Fields) {
		f.Set(k, mustRaw(unmaskUnder(k, v, private, r.out())))
	}
	f.Set("out", mustRaw(r.out()))
	return f
}

// announce tells the front the name of a take that a call waited for. The front says it back once the files are written (received).
func (r *recordCall) announce(take Take) {
	if r.c.Event != nil && take.Foreground() {
		_ = r.c.Event(wire.Event{Kind: wire.EventTake, Data: mustRaw(map[string]string{"instance": take.Instance()})})
	}
}

// received is the front's word that the files of a take are written, and the only thing that lets the custody go of it: what Send sent may
// sit in a pipe nobody reads, or be a blob nobody fetches. Only a take a call waited for goes, and only by its own name: any other
// word, a wrong or a repeated one, finds no recording and changes nothing.
func (r *recordCall) received(ctx context.Context) (service.Reply, error) {
	take, failed := r.open(ctx)
	if take == nil || failed != nil {
		return openedReply(failed), nil
	}
	defer take.Close()
	if !take.Foreground() || !take.Exported() || take.Instance() != *r.args.Received {
		return r.refuseNoTake(), nil
	}
	if err := take.Discard(context.WithoutCancel(ctx)); err != nil {
		slog.Warn("record: a confirmed take was not removed", "call", r.c.ID, "err", err)
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the recording was not removed from the box: it goes with the device's next start")
	}
	return r.answer(map[string]any{"ok": true, "received": true})
}

// stopTake returns the take recorded into out on device ("" for the call's own).
func stopTake(out, device string) nextstep.Step {
	if noName(device) {
		return nextstep.Frostline("record", "--stop", out)
	}
	return nextstep.Frostline("--device", device, "record", "--stop", out)
}

// takeStatus says how far the take recorded into out on device is.
func takeStatus(out, device string) nextstep.Step {
	if noName(device) {
		return nextstep.Frostline("record", "--status", out)
	}
	return nextstep.Frostline("--device", device, "record", "--status", out)
}

// noName is whether a record's device is the one that has no name.
func noName(device string) bool {
	return device == "" || device == soloKey || device == ports.SoloDevice
}

// deliver hands a finished take to the caller as the call's artifact. The take stays: a background take until its device's next start, one
// a call waited for until its caller says that it has the files (received). nil when it was sent; else the reply that says it was not.
func (r *recordCall) deliver(ctx context.Context, take Take) *service.Reply {
	again := stopTake(r.out(), string(r.c.Device))
	if err := take.Send(ctx, r.c); err != nil {
		if errors.Is(err, ErrTakeSpace) { // the take is kept as it was: a stop after room is freed packs it
			var refused *room.Refusal
			if errors.As(err, &refused) && refused.Removes { // it could remove this very recording
				refused.Step = room.Smaller()
			}
			f := takeSpaceFailure(err, "there is no room to pack the stopped recording for you (it is kept: free room, then collect it)",
				nextstep.Frostline("app", "list").Or(again).Hint("`app remove` with a name of the list frees room, and so does a new start of another device: it removes "+
					"the recordings of that device's last session. Then collect this one"))
			reply := r.refuse(f)
			return &reply
		}
		// the cause may name the take's private folder (a temp file of its archive): the caller reads it without
		cause := strings.ReplaceAll(strings.ReplaceAll(err.Error(), output(take), r.out()), take.Path(), "the recording")
		if ctx.Err() != nil {
			cause = "the call was interrupted"
		}
		f := service.CallerIO(r.c.Stderr, true, errors.New(cause+"; the recording is kept on the box: "+again.Said("").Next+" returns it"))
		f.Step = again
		reply := f.Outcome()
		return &reply
	}
	return nil
}

// openedReply is the reply a failed open made (a bare failure when it made none).
func openedReply(failed *service.Reply) service.Reply {
	if failed == nil {
		return service.FailCode(wire.CodeDeviceFailure, "the recording could not be opened").Outcome()
	}
	return *failed
}

// open finds the take a stop or a status names.
func (r *recordCall) open(ctx context.Context) (Take, *service.Reply) {
	take, err := r.Takes.Take(ctx, r.c, false)
	if err != nil {
		reply := r.custodyFailure(err)
		return nil, &reply
	}
	return take, nil
}

// status is what a running or finished take is doing (DIR/live.json), without stopping it.
func (r *recordCall) status(ctx context.Context) (service.Reply, error) {
	take, failed := r.open(ctx)
	if take == nil || failed != nil {
		return openedReply(failed), nil
	}
	defer take.Close()
	liveDoc, session, err := r.Folders.Live(output(take))
	if err != nil {
		return r.refuse(cliFail("not-found", "no recording status at "+r.out()+" (live.json): not a recording directory, or the take has not started",
			map[string]any{"next": nextstep.Help("record").Hint("a take starts with --background and a folder; the same folder with --status says how far it is")})), nil
	}
	live := plainNumbers(liveDoc)
	if state, _ := live["state"].(string); state == "recording" || state == "waiting-for-motion" {
		// the worker says so while it can; this says it when it cannot
		if gone := r.sessionEnded(ctx, session); gone != nil {
			live["state"], live["session_ended"] = "session-ended", gone
			live["note"] = fmt.Sprintf("the device session is over (%s): the take ends with the frames it has; frostline record --stop %s returns them", gone["reason"], lifecycle.ShellQuote(r.out()))
		} else if alive, known := r.Folders.Alive(output(take)); known && !alive {
			live["state"] = "recorder-gone"
			live["note"] = "the recorder process is no longer running and wrote no summary: frostline record --stop " + lifecycle.ShellQuote(r.out()) + " returns what is on disk"
		}
	}
	live["ok"] = true
	if take.Exported() {
		live["already_ended"] = true
	}
	return r.answer(live)
}

// sessionWords is frostline_core.SESSION_END_WORDS: why a session ended, in the words a person reads.
func sessionWords(why string) string {
	switch why {
	case "app bound reached", "bound":
		return "its --minutes limit ran out"
	case "down":
		return "it was taken down (frostline down)"
	case "app exited":
		return "the app had ended, and nobody started it again"
	}
	return why
}

// sessionEnded is frostline_core.session_end_info: nil while the take's session is up; else why it is over (its --minutes limit,
// down, a crash, the supervisor gone), or that the record now holds another session or none. A store that cannot answer says
// nothing: no answer is not "gone".
func (r *recordCall) sessionEnded(ctx context.Context, session string) map[string]any {
	if session == "" {
		return nil
	}
	raw, found, err := r.Sessions.Get(ctx, r.key())
	if err != nil {
		return nil
	}
	var cur map[string]any
	if found {
		_ = json.Unmarshal(raw, &cur)
	}
	if cur == nil || str(cur, "id") != session {
		return map[string]any{"state": "gone", "reason": "the device's session record is gone: it was taken down and started again, or removed", "ended_unix": nil}
	}
	var rec service.SessionRecord
	supervised := json.Unmarshal(raw, &rec) == nil && rec.SupervisorPID > 0 && r.Judge().Judge(&rec) == service.Alive
	state := str(cur, "state")
	if terminal(state) || !supervised {
		why := str(cur, "reason")
		why = sessionWords(why)
		if why == "" {
			why = "its supervisor stopped"
		}
		if !terminal(state) {
			state = "orphaned"
		}
		var ended any
		if n, ok := cur["ended"].(float64); ok {
			ended = n
		}
		return map[string]any{"state": state, "reason": why, "ended_unix": ended}
	}
	return nil
}

// stop ends a take and answers its summary (frostline_commands.capture._record's --stop): the recorder is asked to end, the
// finished folder is handed to the caller, and a take that had ended says so.
func (r *recordCall) stop(ctx context.Context) (service.Reply, error) {
	take, failed := r.open(ctx)
	if take == nil || failed != nil {
		return openedReply(failed), nil
	}
	defer take.Close()
	wait := r.StopWait
	if wait == 0 {
		wait = 60 * time.Second
	}
	doc, already, err := r.Folders.Stop(ctx, output(take), wait)
	if err != nil {
		var own *ports.OwnershipError
		if errors.As(err, &own) {
			return r.refuse(cliFail("ownership", strings.ReplaceAll(own.Message, output(take), r.out()), map[string]any{"recovery": []map[string]string{{
				"path": r.out(), "role": "recording", "state": "retained; stop incomplete", "authorization": "service-administrator"}}})), nil
		}
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the recording could not be ended: "+strings.ReplaceAll(err.Error(), output(take), r.out()))
	}
	summary := plainNumbers(doc)
	if already {
		summary["note"] = "this recording had already ended; this is its result (nothing was stopped)"
	}
	r.announce(take)
	if sent := r.deliver(ctx, take); sent != nil {
		return *sent, nil
	}
	unmask(summary, output(take), r.out())
	return r.answer(r.verdict(summary))
}

// verdict is the answer a stopped take's summary makes: the worker's own failure (a still take) is this command's result too,
// a recorder that died without frames says so, and anything else is ok when it kept frames.
func (r *recordCall) verdict(summary map[string]any) map[string]any {
	if failed, ok := summary["failure"].(map[string]any); ok {
		kind := str(failed, "kind")
		summary["ok"], summary["error"], summary["message"] = false, kind, str(failed, "message")
		if said := saidNext(failed); !said.IsZero() {
			sayNext(summary, said)
		} else {
			summary["next"] = nextstep.OfKind(kind, "record")
		}
		return summary
	}
	if summary["recovered"] == true && number(summary["kept"]) == 0 {
		summary["ok"], summary["error"], summary["message"] = false, "recorder-gone", summary["note"]
		return summary
	}
	summary["ok"] = summary["error"] == nil && summary["encode_status"] != "failed" && number(summary["kept"]) > 0
	return summary
}

// recordLines is frostline_human.r_record (no colour): where the frames went and, with --video, whether a video was made.
func recordLines(m status.Marks, o map[string]any) []string {
	if _, has := o["stop"]; has && o["pid"] != nil { // --background
		return []string{fmt.Sprintf("%s Recording in the background  (pid %v)", m.OK, o["pid"]), fmt.Sprintf("  Stop  %v", o["stop"])}
	}
	if _, has := o["frames_written"]; has && o["kept"] == nil {
		state := "unknown"
		if s, ok := o["state"].(string); ok {
			state = s
		}
		lines := []string{fmt.Sprintf("%s Recording %s · %d frames", m.OK, state, int64(number(o["frames_written"])))}
		if p, ok := o["frame_progress"].(map[string]any); ok {
			lines = append(lines, fmt.Sprintf("  No new frame for %.1f app s while the tree changed", number(p["app_s"])))
		}
		return lines
	}
	kept := "?"
	if v, ok := o["kept"]; ok && v != nil {
		kept = fmt.Sprint(v)
	}
	fps := ""
	if f := number(o["fps"]); f != 0 {
		fps = fmt.Sprintf(" at %v fps", o["fps"])
	}
	lines := []string{fmt.Sprintf("%s Recorded %s frames%s  (%v)", m.OK, kept, fps, strOr(o["out"], ""))}
	if gap, ok := o["frame_gap"].(map[string]any); ok && len(gap) > 0 {
		lines = append(lines, fmt.Sprintf("  No new frame for %.1f app s while the tree changed", number(gap["app_s"])))
	}
	if line, ok := o["pace_line"].(string); ok && line != "" {
		if pace, isMap := o["pace"].(map[string]any); isMap && pace["full"] == false {
			lines = append(lines, "  Pace   "+line)
		}
	}
	if budget, ok := o["frame_budget"].(map[string]any); ok && number(budget["throttled_ms"]) != 0 {
		detail := ""
		if rate, has := budget["recorded_fps_wall"]; has && rate != nil {
			detail = fmt.Sprintf(" (%.2f recorded fps)", number(rate))
		}
		lines = append(lines, fmt.Sprintf("%s Frame sampling throttled for %.2f s%s", m.Warn, number(budget["throttled_ms"])/1000, detail))
	}
	if delivery, ok := o["frame_delivery"].(map[string]any); ok && number(delivery["longest_gap_ms"]) >= 1000 {
		lines = append(lines, fmt.Sprintf("  Longest interval without a recorded frame %.2f %v s", number(delivery["longest_gap_ms"])/1000, delivery["time_base"]))
	}
	if named, ok := o["navigation"].(string); ok && named != "" {
		lines = append(lines, fmt.Sprintf("%s Navigation %s", m.Warn, named))
	}
	switch video, _ := o["video"].(string); {
	case video != "":
		lines = append(lines, "  Video  "+video)
		if o["encode_status"] == "unfinished" { // the MP4 could not be finished: the line above names the kept intermediate
			lines = append(lines, fmt.Sprintf("%s %v", m.Warn, o["why"]))
		}
	case o["video_wanted"] == true || (o["video_wanted"] != nil && o["video_wanted"] != false):
		why := "the encoder failed"
		if w, ok := o["why"].(string); ok && w != "" {
			why = w
		}
		lines = append(lines, fmt.Sprintf("%s No video: %s", m.Warn, why))
		lines = append(lines, saidNext(o).Lines()...)
	}
	return lines
}

func strOr(v any, fallback string) string {
	if s, ok := v.(string); ok {
		return s
	}
	return fallback
}

// output is the folder in a take the recorder writes.
func output(take Take) string { return filepath.Join(take.Path(), "output") }

// commitWith is the last check before a step starts: the call's own, then that the take's session is still the device's.
func commitWith(prior func() error, take Take) func() error {
	return func() error {
		if prior != nil {
			if err := prior(); err != nil {
				return err
			}
		}
		return take.Check()
	}
}

// maskWriter is w with the take's private folders named as the caller reads them (the step's progress lines and warnings).
func maskWriter(w io.Writer, pairs ...[2]string) io.Writer {
	if w == nil {
		return nil
	}
	return &masker{w: w, pairs: pairs}
}

type masker struct {
	w     io.Writer
	pairs [][2]string
}

func (m *masker) Write(p []byte) (int, error) {
	masked := p
	for _, pair := range m.pairs {
		masked = bytes.ReplaceAll(masked, []byte(pair[0]), []byte(pair[1]))
	}
	if _, err := m.w.Write(masked); err != nil {
		return 0, fmt.Errorf("write progress: %w", err)
	}
	return len(p), nil
}
