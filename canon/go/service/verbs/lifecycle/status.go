package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/limits"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
)

// Status serves `frostline status` from host-owned facts: the selected session and its run owner, the supervisor's liveness (pidfs inode),
// the kit's device profiles and release. What only the device runtime knows (the guest's frames, the forwards, the shared cache
// and the background job, the processes and mounts of the launch) is asked of it (`_runtime state`) and merged over the
// answer.
type Status struct {
	Slots ports.SlotGate // a team box's device slots, for `free` (nil: a box with none)
	Reads
}

// statusReply is the answer before the result envelope frostline_core.emit adds (the clock, and what the runtime reports).
type statusReply struct {
	Command string `json:"cmd"`
	status.Result
	Standby bool `json:"standby,omitempty"` // an unclaimed warm-pool standby (unclaimedStandby): not the caller's device yet
}

// Native is status, ready to register: it changes nothing, and the pipeline reads the device's session record for it.
func (h *Status) Native() service.Native {
	return service.Native{Name: "status", Handle: h.Handle, Repeat: service.ReadOnly, ReadsSession: true}
}

// Handle answers one status call.
func (h *Status) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	if !statusArgv(c.Args.Argv()) {
		return statusFailure(wire.CodeUsage, "status takes no arguments in the native route"), nil
	}
	read := c.Read // the read stage's (readgate.go): the device and its record
	if read == nil || read.Err != nil {
		return statusFailure(wire.CodeDeviceFailure, "the device's session record could not be read; nothing was done"), nil //nolint:nilerr // the failure is the reply
	}
	device, sess := read.Device, read.Session
	now := float64(h.now().UnixNano()) / 1e9
	var result status.Result
	timeScale := 1
	if !read.Found {
		result = status.NoSession(h.StatusHost.Kit(), now)
	} else {
		parsed, perr := status.ParseSession(sess.Raw)
		if perr != nil {
			return statusFailure(wire.CodeDeviceFailure, "the device's session record is malformed; nothing was done"), nil //nolint:nilerr // the failure is the reply
		}
		profiles, perr := h.Profiles()
		if perr != nil {
			return statusFailure(wire.CodeDeviceFailure, "the kit's device profiles could not be read"), nil //nolint:nilerr // the failure is the reply
		}
		timeScale = status.TimeScaleN(parsed, parsed.State) // emit's session_time_scale reads the record as written
		result = status.Build(&status.Inputs{Session: parsed, Kit: h.StatusHost.Kit(), Device: device, Profiles: profiles, Now: now,
			Liveness: h.StatusHost.Liveness(parsed.PID, parsed.Ino), Limits: h.runLimits(ctx, parsed)})
	}
	reply := statusReply{Result: result, Command: "status"}
	if read.Found && result.Alive != nil {
		var doc map[string]any
		reply.Standby = json.Unmarshal(sess.Raw, &doc) == nil && unclaimedStandby(doc, *result.Alive)
	}
	body, err := json.Marshal(reply)
	if err != nil {
		return statusFailure(wire.CodeDeviceFailure, "could not encode status"), nil //nolint:nilerr // the failure is the reply
	}
	if !h.standsStill(ctx, device) {
		body = h.withCapture(ctx, c, body) // asks the app, which can end meanwhile: the records that say so are read after it
	}
	body = h.withHostRecords(ctx, c, body)
	body = h.withTrustedRoots(body, device)
	if read.Found {
		body = h.withHeldDisplay(ctx, h.withPaused(ctx, body, device), device)
	}
	webgl := ""
	if read.Found {
		body, webgl = h.withWebGL(body, sess.Raw)
	}
	var raw []byte
	if read.Found {
		raw = sess.Raw
	}
	body = h.withRoom(ctx, c, body, device, raw)
	ms := status.Round(float64(h.now().Sub(started).Microseconds())/1000, 1)
	body = withClock(body, ms, timeScale)
	if c.Reply == wire.ReplyTyped {
		if len(body) > wire.MaxFrame-4096 {
			return statusFailure(wire.CodeEvidenceUnavailable, "the status result exceeds the typed reply limit"), nil
		}
		return service.Reply{Started: true, Result: body}, nil
	}
	if c.Output != wire.OutputJSON {
		// frostline_human.render as the caller's CLI printed it: no colour, the marks of the caller's locale
		lines := status.HumanLines(h.statusMarks(c), body)
		if webgl != "" && len(lines) > 0 {
			lines = append(lines, "  WebGL   "+webgl)
		}
		if len(lines) > 0 {
			if _, err := fmt.Fprintln(c.Stdout, strings.Join(lines, "\n")); err != nil {
				return statusFailure(wire.CodeDeviceFailure, "could not write status"), nil //nolint:nilerr // the failure is the reply
			}
		}
		return service.Reply{Started: true}, nil
	}
	if _, err := fmt.Fprintln(c.Stdout, string(body)); err != nil {
		return statusFailure(wire.CodeDeviceFailure, "could not write status"), nil //nolint:nilerr // the failure is the reply
	}
	return service.Reply{Started: true}, nil
}

// withHostRecords merges what the device runtime reports over the answer built from host-owned facts. A runtime that cannot be
// asked leaves the answer as it is and says so.
func (h *Status) withHostRecords(ctx context.Context, c *service.Request, body []byte) []byte {
	var answer map[string]json.RawMessage
	if json.Unmarshal(body, &answer) != nil || answer == nil {
		return body
	}
	var extras ports.Report
	var err error
	if h.State == nil {
		err = errors.New("no runtime state")
	} else {
		extras, err = h.State.Status(ctx, h.asker(c))
	}
	if err != nil {
		answer["host_records_error"] = rawString("the device runtime's records could not be read")
	}
	for k, v := range extras {
		if k != "ok" && k != "cmd" && k != "ms" {
			answer[k] = v
		}
	}
	merged, err := json.Marshal(answer)
	if err != nil {
		return body
	}
	return merged
}

// withTrustedRoots adds the development roots the device trusts on its later launches (`frostline device trust` adds one,
// `device untrust` removes it): where `trust list` listed them.
func (h *Status) withTrustedRoots(body []byte, device string) []byte {
	if h.TrustedRoots == nil {
		return body
	}
	var answer map[string]json.RawMessage
	if json.Unmarshal(body, &answer) != nil || answer == nil {
		return body
	}
	roots, err := json.Marshal(h.TrustedRoots(device))
	if err != nil {
		return body
	}
	answer["trusted_roots"] = roots
	merged, err := json.Marshal(answer)
	if err != nil {
		return body
	}
	return merged
}

// withWebGL adds `webgl`: the saved WebGL setting of the session's app (up --variant webgl or nowebgl set it, or the app
// asked) beside the running launch (lifecycle.WebGLDevice). An app with no setting has no field. line is what the human
// form says, "" for no field.
func (h *Status) withWebGL(body, session []byte) (merged []byte, line string) {
	var answer map[string]json.RawMessage
	setting, device, found := h.webglOf(session)
	if !found || json.Unmarshal(body, &answer) != nil || answer == nil {
		return body, ""
	}
	value, err := json.Marshal(device)
	if err != nil {
		return body, ""
	}
	answer["webgl"] = value
	if device.Refused != "" {
		answer["webgl_note"] = rawString(device.Why() + ".")
	}
	if merged, err = json.Marshal(answer); err != nil {
		return body, ""
	}
	return merged, setting.DeviceSentence(device)
}

// standsStill says that device's processes are stopped: it sleeps between calls (`up --sleep-idle`), or `device pause` stopped it. Its app
// answers nothing then, and a question to it lasts until the observer's own limit (MEASURED: a status of 15.2 s), which a status is not
// worth: it wakes nobody.
func (h *Status) standsStill(ctx context.Context, device string) bool {
	if device == bgDevice || device == lsDevice {
		return false
	}
	state, sleeps, err := h.sleeping(ctx, device)
	return err == nil && sleeps && state.Asleep || h.Paused != nil && h.Paused(ctx, device)
}

// withCapture adds `capture`, the motion capture state of a live device (`motion status` was its verb): whether a capture runs and what
// it holds. A device that is not up, or whose observer cannot answer, has none.
func (h *Status) withCapture(ctx context.Context, c *service.Request, body []byte) []byte {
	if h.Capture == nil {
		return body
	}
	var answer map[string]json.RawMessage
	if json.Unmarshal(body, &answer) != nil || answer == nil {
		return body
	}
	state := h.Capture(ctx, c)
	if state == nil {
		return body
	}
	answer["capture"] = state
	merged, err := json.Marshal(answer)
	if err != nil {
		return body
	}
	return merged
}

// withRoom adds what a caller who waits for the machine asks: `free`, whether an `up` of this device would be let in now, and `holders`, the
// phones that keep it out, and why_busy in words. A session that has ended stands under `last` alone, so nobody takes its name for a phone that runs; a live one
// says who started it.
func (h *Status) withRoom(ctx context.Context, c *service.Request, body []byte, device string, session []byte) []byte {
	var answer map[string]json.RawMessage
	if json.Unmarshal(body, &answer) != nil || answer == nil {
		return body
	}
	own := namedDevice(device)
	state := rawText(answer, "state")
	switch {
	case session == nil || state == "none":
	case terminal(state):
		last := map[string]any{"state": state}
		var doc map[string]any
		if json.Unmarshal(session, &doc) == nil {
			last["session"], last["app"] = nilIfEmpty(str(doc, "id")), nil
			if app, _ := doc["app"].(map[string]any); str(app, "app_name") != "" {
				last["app"] = strings.TrimSuffix(str(app, "app_name"), ".app")
			}
			if at := num(doc, "ended"); at > 0 {
				last["ended"] = clockOf(time.Unix(int64(at), 0), h.now())
			}
		}
		answer["last"], answer["session"] = mustRaw(last), json.RawMessage("null")
	default:
		for key, value := range h.starterFields(c, own, session) {
			answer[key] = mustRaw(value)
		}
	}
	if room := h.free(ctx, c, own); room != nil {
		answer["free"] = mustRaw(room.free)
		if len(room.holders) > 0 {
			answer["holders"] = mustRaw(room.holders)
		}
		if room.why != "" {
			answer["why_busy"] = mustRaw(room.why)
		}
	}
	merged, err := json.Marshal(answer)
	if err != nil {
		return body
	}
	return merged
}

// namedDevice is a device as the session records' rows name it: "" for the phone without a name.
func namedDevice(device string) string {
	if device == soloKey || device == ports.SoloDevice {
		return ""
	}
	return device
}

// vacancy is whether an `up` of a device would be let in now, and what keeps it out when not.
type vacancy struct {
	why     string           // in words
	holders []map[string]any // the other phones that do
	free    bool
}

// free is the room for device, nil when nobody can say.
func (h *Status) free(ctx context.Context, c *service.Request, device string) *vacancy {
	if h.Sessions == nil {
		return nil
	}
	held, err := h.keepOut(ctx, device)
	if err != nil {
		return nil
	}
	all, err := h.load(ctx)
	if err != nil {
		return nil
	}
	for _, s := range all {
		if s.device() == device && s.alive && !terminal(str(s.doc, "state")) && !unclaimedStandby(s.doc, s.alive) {
			row := h.holder(c, s)
			if row["mine"] == true { // the answer is about the caller's own phone, and says what runs there
				return &vacancy{}
			}
			return &vacancy{why: sayHolder(row) + " runs here"}
		}
	}
	if len(held) > 0 {
		out := &vacancy{holders: make([]map[string]any, len(held))}
		for i, s := range held {
			out.holders[i] = h.holder(c, s)
		}
		out.why = sayHeld(out.holders, held[0].key == soloKey)
		return out
	}
	if h.Slots != nil {
		if refusal, rerr := h.Slots.Room(ctx); rerr == nil && refusal != nil {
			return &vacancy{why: refusal.Message}
		}
	}
	return &vacancy{free: true}
}

// withClock puts the wall time on the answer, and the app time it was under a time scale (frostline_core.emit).
func withClock(body []byte, ms float64, timeScale int) []byte {
	var answer map[string]json.RawMessage
	if json.Unmarshal(body, &answer) != nil || answer == nil {
		return body
	}
	put := func(k string, v any) {
		if b, err := json.Marshal(v); err == nil {
			answer[k] = b
		}
	}
	put("ms", ms)
	if timeScale > 1 {
		put("app_ms", status.Round(ms/float64(timeScale), 1))
		put("time_scale", timeScale)
	}
	out, err := json.Marshal(answer)
	if err != nil {
		return body
	}
	return out
}

// runLimits reads the bounds the session's run hit: each log from where the last call stopped, within a byte budget per
// call (a hit stays reported however much log follows it); limits_partial when a read stopped short. nil when they cannot be
// read; status then reports neither key, as status.py does.
func (h *Status) runLimits(ctx context.Context, s *status.Session) *status.RunLimits {
	if s.Run == "" {
		return nil
	}
	unit := ""
	if s.Unit != nil {
		unit = *s.Unit
	}
	res, err := h.StatusHost.Limits(ctx, s.Run, unit, s.AppRun, s.Frames)
	if err != nil {
		return nil
	}
	hits, note, present := limits.Status(limits.Aggregate(res.Rows))
	return &status.RunLimits{Hits: hits, Note: note, Present: present, Partial: res.Partial, GuestPartial: res.GuestPartial}
}

// statusArgv accepts the canonical argv of status's own arguments: nothing, or its --deadline (the core already holds the call to
// it). --solo is a global the schema does not carry, so it never reaches a handler.
func statusArgv(argv []string) bool {
	switch len(argv) {
	case 0:
		return true
	case 1:
		return strings.HasPrefix(argv[0], "--deadline=")
	default:
		return false
	}
}

func statusFailure(code wire.Code, message string) service.Reply {
	return service.FailCode(code, message).Outcome()
}

func (h *Status) statusMarks(c *service.Request) status.Marks {
	if h.Marks == nil {
		return status.UnicodeMarks
	}
	return h.Marks(c)
}

// stalled is the state of a device whose app runs and answers while its display draws nothing (`live` says the same word of its screen):
// it is not ready, since nobody can see it.
const stalled = "stalled"

// stalledReason is what a person reads of it, and stalledNext the way out: the display starts anew with the app.
const stalledReason = "the display stands still and did not start again by itself: no new picture comes, though the app may still answer"

func stalledNext() nextstep.Step {
	return nextstep.Frostline("relaunch").Hint("starts the app and its display again; the app's data stays")
}

// withHeldDisplay makes `ready` the state `stalled` when the device's own display host says that its clock stands and that it could not
// start it again. A paused device's display stands because everything does, and its mark says so.
func (h *Status) withHeldDisplay(ctx context.Context, body []byte, device string) []byte {
	if h.DisplayHeld == nil || device == bgDevice || device == lsDevice {
		return body
	}
	var answer map[string]json.RawMessage
	if json.Unmarshal(body, &answer) != nil || answer == nil || rawText(answer, "state") != "ready" || answer["paused"] != nil || !h.DisplayHeld(ctx, device) {
		return body
	}
	said := stalledNext().Said(namedDevice(device))
	answer["state"], answer["reason"] = mustRaw(stalled), mustRaw(stalledReason)
	answer["next"], answer["hint"] = mustRaw(said.Next), mustRaw(said.Hint)
	out, err := json.Marshal(answer)
	if err != nil {
		return body
	}
	return out
}

// withPaused adds the `paused` mark of a device that `device pause` stopped: its processes are stopped, so the answer's liveness is
// of processes that do not run until `device resume`.
func (h *Status) withPaused(ctx context.Context, body []byte, device string) []byte {
	if device == bgDevice || device == lsDevice {
		return body
	}
	state, sleeps, err := h.sleeping(ctx, device)
	if err != nil {
		body = withMarks(body, map[string]any{sleepUnreadField: sleepUnread(err)})
	}
	if sleeps {
		marks := map[string]any{sleepIdleField: state.Idle.Seconds()}
		if state.Asleep {
			marks["asleep"] = asleepMark(state)
		}
		body = withMarks(body, marks)
	}
	if h.Paused == nil || !h.Paused(ctx, device) {
		return body
	}
	return withMarks(body, map[string]any{"paused": pausedMark(device)})
}

// withMarks is body with marks added; body as it is when that cannot be done.
func withMarks(body []byte, marks map[string]any) []byte {
	var answer map[string]json.RawMessage
	if json.Unmarshal(body, &answer) != nil || answer == nil {
		return body
	}
	for name, value := range marks {
		mark, err := json.Marshal(value)
		if err != nil {
			return body
		}
		answer[name] = mark
	}
	out, err := json.Marshal(answer)
	if err != nil {
		return body
	}
	return out
}
