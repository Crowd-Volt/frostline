package observeverbs

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/api/local"
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// frame serves `frostline frame freeze|step|resume|status`: the device's clocks stand still and frames advance only on request.
// The runner owns the freeze. This verb speaks its protocol in the host-owned control folder (a request to freeze, one command
// at a time to step or resume, the statuses and replies it writes back) and never reads what the device wrote.

const (
	frameRelaunch        = "frostline down; frostline up APP"
	frameForceRelaunch   = "frostline down; frostline up APP --variant framestep"
	frameCoreUnsupported = "the pinned core does not declare live-time-page (D251)"
	frameOffName         = "frostline-frame-step.off.json"
	frameOnName          = "frostline-frame-step.on.json"
	frameFreezeWait      = 120 * time.Second // warm-up, the pre-roll and an idle device (up to 30 s) before the freeze
	frameAliveEvery      = 500 * time.Millisecond
	frameStallAfter      = 90 * time.Second // one frame's own bounds: five quiet budgets (2 s) and the 30 s ack timeout, with room
	frameStepList        = 60               // frames listed in one step's result (the rest: the steps log)
	frameDocLimit        = 4096
	frameReplyLimit      = 1 << 20
	frameLogLimit        = 64 << 20
	frameFreezeNote      = "every device clock stands still at b0_ns; nothing renders until `frostline frame step [N]`. Each step moves device time by one frame (1/hz) and asks for one render. Input sent now (tap, swipe, key) goes out at the next step. The device resumes by itself after %ds without a command."
)

// frameOffNext is what to do about a reason the runner gives for starting a device without frame stepping. member says the
// caller is a team member, who cannot pass --variant and cannot change the box setting.
func frameOffNext(code string, member bool) string {
	switch code {
	case "box-off":
		if member {
			return "ask your box admin to turn frame stepping on, then frostline down; frostline up APP"
		}
		return frameForceRelaunch
	case "xct":
		return "frostline up APP (frame stepping does not run inside frostline test)"
	case "no-guard":
		return "frostline doctor"
	case "path":
		return "ask your box admin to give Frostline a shorter output path"
	case "core-lacks-d251":
		return "frostline update"
	}
	return frameRelaunch // time-scale, setup and anything else
}

// frameKind is the error name the runner's refusal codes answer with.
func frameKind(code string) string {
	switch code {
	case "core-lacks-d251":
		return "unsupported"
	case "refused":
		return "usage"
	case "busy":
		return "busy"
	}
	return "device-failed" // not-mapped, membership-unknown, clock-unknown and anything else
}

// doc is a JSON object of the runner's: its fields, and the text as written (the answers that carry it whole keep its order). A
// nil doc is a file that was not there or not an object; its methods answer as an empty one.
type doc = *runnerDoc

type runnerDoc struct {
	fields map[string]json.RawMessage
	raw    json.RawMessage
}

func parseDoc(data []byte) doc {
	d := &runnerDoc{raw: bytes.TrimSpace(data)}
	if json.Unmarshal(data, &d.fields) != nil || d.fields == nil {
		return nil
	}
	return d
}

func (d *runnerDoc) str(key string) string {
	var s string
	if d != nil {
		_ = json.Unmarshal(d.fields[key], &s)
	}
	return s
}

func (d *runnerDoc) get(key string) json.RawMessage {
	if d != nil {
		if v, ok := d.fields[key]; ok && len(v) > 0 {
			return v
		}
	}
	return json.RawMessage("null")
}

// truthy is Python's truth of a JSON value.
func truthy(raw json.RawMessage) bool {
	var v any
	if json.Unmarshal(raw, &v) != nil {
		return false
	}
	switch x := v.(type) {
	case nil:
		return false
	case bool:
		return x
	case float64:
		return x != 0
	case string:
		return x != ""
	case []any:
		return len(x) > 0
	case map[string]any:
		return len(x) > 0
	}
	return true
}

// integer is a JSON value that is a whole number and no boolean.
func integer(raw json.RawMessage) (int, bool) {
	var n json.Number
	if json.Unmarshal(raw, &n) != nil {
		return 0, false
	}
	i, err := strconv.ParseInt(n.String(), 10, 64)
	return int(i), err == nil
}

// orderedDoc reads a JSON object keeping its keys' order.
func orderedDoc(raw json.RawMessage) *object {
	dec := json.NewDecoder(bytes.NewReader(raw))
	if tok, err := dec.Token(); err != nil || tok != json.Delim('{') {
		return nil
	}
	out := newObject()
	for dec.More() {
		keyTok, err := dec.Token()
		key, ok := keyTok.(string)
		if err != nil || !ok {
			return nil
		}
		var value json.RawMessage
		if dec.Decode(&value) != nil {
			return nil
		}
		out.set(key, value)
	}
	return out
}

func (o *object) drop(key string) {
	if o == nil || o.values[key] == nil {
		return
	}
	delete(o.values, key)
	o.keys = slices.DeleteFunc(o.keys, func(k string) bool { return k == key })
}

func frameID(kind string) string {
	var salt [4]byte
	_, _ = rand.Read(salt[:])
	return fmt.Sprintf("%s%d%s", kind, time.Now().UnixMilli(), hex.EncodeToString(salt[:]))
}

// frameCall is one call of the frame verb: the runner's control folder, and the clock its waits run on.
type frameCall struct {
	v   *Verbs
	m   *mediaCall
	dev ports.Frame
}

func (fc *frameCall) now() time.Time { return fc.v.Clock.Now() }

func (fc *frameCall) pause(ctx context.Context, d time.Duration) *failure {
	if err := fc.v.Clock.Wait(ctx, d); err != nil {
		return fail("timeout", "the call ended while the frame command was waiting").with("next", "frostline frame status")
	}
	return nil
}

func (fc *frameCall) readDoc(name string, limit int) doc {
	data, err := fc.dev.Read(name, limit)
	if err != nil {
		return nil
	}
	return parseDoc(data)
}

// reply is the runner's final word on a freeze (frostline-time-scale-<id>.json), nil until it is written.
func (fc *frameCall) reply(rid string) doc {
	return fc.readDoc("frostline-time-scale-"+rid+".json", frameReplyLimit)
}

func (fc *frameCall) statusDoc(rid string) doc {
	return fc.readDoc("frostline-frame-step-"+rid+".status", frameDocLimit)
}

// hold is the status of the freeze or take that holds this device's clock, when the runner still lives.
func (fc *frameCall) hold() doc {
	raw, held := fc.dev.Hold()
	if !held {
		return nil
	}
	return parseDoc(raw)
}

// frozen is the status of this device's interactive freeze while it holds the clock.
func (fc *frameCall) frozen() doc {
	if d := fc.hold(); d != nil && truthy(d.get("interactive")) {
		return d
	}
	return nil
}

// clockUnknown is the runner's last word on the device clock when it is not plainly live: its reason.
func (fc *frameCall) clockUnknown() (json.RawMessage, bool) {
	d := fc.readDoc("frostline-time-page.state.json", frameDocLimit)
	if d != nil && d.str("clock") == "unknown" {
		return d.get("why"), true
	}
	return nil, false
}

// unavailable says why this device cannot be frozen and stepped, and what to do, or nothing when it can.
func (fc *frameCall) unavailable(ctx context.Context) (why, next string, off bool) {
	switch {
	case !fc.dev.HasLaunch():
		return "this session's launch run is not known", "frostline status", true
	case !fc.dev.HasControl():
		return "this launch has no host-owned control folder (start it again with this kit's up)", frameRelaunch, true
	case fc.dev.Exists("frostline-time-page.unsupported"):
		return frameCoreUnsupported, "frostline update", true
	}
	step, err := fc.dev.DisplayStep(ctx)
	if err != nil {
		return "the device has no frames directory", frameRelaunch, true
	}
	if !step {
		why, next = fc.stepOff()
		return why, next, true
	}
	return "", "", false
}

// stepOff is the reason a device started without the frame-step pieces: the runner's own, else DisplayHost's.
func (fc *frameCall) stepOff() (why, next string) {
	if d := fc.readDoc(frameOffName, frameDocLimit); d != nil {
		if reason := d.str("why"); reason != "" {
			next = frameOffNext(d.str("code"), fc.m.c.Principal.Role == local.RoleMember)
			return "this device started without frame stepping: " + firstRunes(reason, 300), next
		}
	}
	if fc.dev.Exists(frameOnName) {
		return "DisplayHost did not set up frame stepping on this device (no FRAMES/display.step; its lines are in frostline logs)", frameRelaunch
	}
	return "this device started without frame stepping (no FRAMES/display.step: a launch from an older kit, or one started with it off)", frameRelaunch
}

func firstRunes(s string, n int) string {
	r := []rune(s)
	if len(r) > n {
		return string(r[:n])
	}
	return s
}

// runnerGone is the answer when the runner died under a frame command: what its warden gave back.
func (fc *frameCall) runnerGone(what string) *failure {
	note := fc.readDoc("frostline-time-page.warden.json", frameDocLimit)
	given := "no warden note (the clock may still be held)"
	if note.str("clock") == "live" || truthy(note.get("display")) {
		given = "the warden put the clock back to live time"
		if truthy(note.get("display")) {
			given += " and released the display"
		}
	}
	f := fail("gone", what+": the device's runner is gone (its time-page lock is free); "+given).
		with("code", "runner-gone").with("next", "frostline status; frostline down")
	if note != nil && len(note.fields) > 0 {
		f.with("warden", note.raw)
	} else {
		f.with("warden", nil)
	}
	return f
}

// refused is the runner's refusal of a freeze or a command.
func refused(reply doc, what string) *failure {
	code := reply.str("code")
	if code == "" {
		code = "refused"
	}
	kind := frameKind(code)
	text := reply.str("error")
	if text == "" {
		text = "refused"
	}
	f := fail(kind, what+": "+text).with("code", code)
	switch code {
	case "core-lacks-d251":
		f.with("next", "frostline update (a kit with the 4.38 core), then frostline down; frostline up APP")
	case "busy":
		f.with("next", "frostline frame status; repeat when the other command or take has ended")
	}
	return f.with("reply", reply.raw)
}

// aliveWatch checks the runner's lock on its time page, at most every frameAliveEvery, for one wait.
type aliveWatch struct {
	next time.Time
	fc   *frameCall
	what string
}

func (w *aliveWatch) check() *failure {
	if now := w.fc.now(); !now.Before(w.next) {
		w.next = now.Add(frameAliveEvery)
		if w.fc.dev.Alive() == ports.AliveNo {
			return w.fc.runnerGone(w.what)
		}
	}
	return nil
}

func (v *Verbs) serveFrame(ctx context.Context, c *service.Request) (service.Reply, error) {
	m := v.mediaBegin(c, "frame")
	args, ok := service.TypedArguments(c.Args).(*schema.FrameArgs)
	if !ok {
		return m.r.failed(fail("usage", "invalid frame arguments")), nil
	}
	rec, _, f := m.session(ctx)
	if f != nil {
		return m.r.failed(f), nil
	}
	if rec == nil || rec.State != "ready" {
		state := "no session"
		if rec != nil && rec.State != "" {
			state = rec.State
		}
		return m.r.failed(fail("no-session", "frame needs a running device ("+state+")").with("next", "frostline up APP")), nil
	}
	fc, f := v.frameOpen(ctx, m)
	if f != nil || fc == nil {
		return m.r.failed(orNoSession(f)), nil
	}
	defer fc.dev.Close()
	var reply *object
	var artifact *service.Reply
	switch deref(args.Action) {
	case "freeze":
		reply, f = fc.freeze(ctx, args)
	case "step":
		reply, f, artifact = fc.step(ctx, args)
	case "resume":
		reply, f = fc.resume(ctx)
	default:
		reply, f = fc.status(ctx)
	}
	if artifact != nil {
		return *artifact, nil
	}
	if f != nil {
		return m.r.failed(f), nil
	}
	return m.r.finish(reply, nil), nil
}

func (v *Verbs) frameOpen(ctx context.Context, m *mediaCall) (*frameCall, *failure) {
	if v.Frame == nil {
		return nil, fail("device-failed", "this core cannot reach the device's frame control")
	}
	if err := m.c.Commit(); err != nil {
		return nil, denial(&authz.Denial{Message: "authorization changed"})
	}
	dev, err := v.Frame(ctx, model.DeviceID(m.c.Device))
	if err != nil || dev == nil {
		return nil, readFailure(err)
	}
	if m.c.RunOwnerOnly && !OwnsDevice(&m.c.Principal, dev.Owner()) {
		dev.Close()
		return nil, fail("permission", "the run is private to its owner")
	}
	return &frameCall{v: v, m: m, dev: dev}, nil
}

func (fc *frameCall) status(ctx context.Context) (*object, *failure) {
	why, next, off := fc.unavailable(ctx)
	if !off && fc.dev.Alive() == ports.AliveNo {
		return nil, fc.runnerGone("frame status")
	}
	held := fc.frozen()
	unknown, isUnknown := fc.clockUnknown()
	out := newObject().set("ok", true)
	if isUnknown {
		out.set("frozen", "unknown")
	} else {
		out.set("frozen", held != nil)
	}
	out.set("available", !off)
	if off {
		out.set("why", why)
		if why == frameCoreUnsupported {
			out.set("code", "core-lacks-d251")
		}
		out.set("next", next)
	}
	if isUnknown {
		out.set("clock", "unknown").set("clock_why", unknown)
	}
	if held != nil {
		out.set("id", held.get("id")).set("index", held.get("step")).set("state", held.get("state"))
	}
	return out, nil
}

func (fc *frameCall) freeze(ctx context.Context, a *schema.FrameArgs) (*object, *failure) {
	if why, next, off := fc.unavailable(ctx); off {
		if why == frameCoreUnsupported {
			return nil, fail("unsupported", why).with("code", "core-lacks-d251").with("next", "frostline update")
		}
		return nil, fail("unsupported", "frame stepping is not available here: "+why).with("next", next)
	}
	if fc.dev.Alive() == ports.AliveNo {
		return nil, fc.runnerGone("frame freeze")
	}
	if held := fc.hold(); held != nil {
		if truthy(held.get("interactive")) && held.str("state") == "frozen" {
			return newObject().set("ok", true).set("frozen", true).set("already", true).set("id", held.get("id")).
				set("index", held.get("step")).set("b0_ns", held.get("b0_ns")).set("next", "frostline frame step"), nil
		}
		return nil, fail("busy", "a frame-step take or command holds this device clock").with("code", "busy").with("next", "wait for it to end")
	}
	if why, unknown := fc.clockUnknown(); unknown {
		return nil, fail("device-failed", "the device clock state is unknown: "+pyText(why)).with("code", "clock-unknown").with("next", frameRelaunch)
	}
	hz, idle := intOr(a.Hz, 60), intOr(a.IdleTimeout, 300)
	if hz < 1 || hz > 240 {
		return nil, fail("usage", "--hz is 1..240")
	}
	if idle < 1 || idle > 3600 {
		return nil, fail("usage", "--idle-timeout is 1..3600 seconds")
	}
	rid := frameID("frz")
	body, _ := json.Marshal(map[string]any{"id": rid, "frame_step": map[string]any{"interactive": true, "hz": hz, "idle_timeout_s": idle, "save": "none"}})
	tmp, req := ".frostline-time-scale-"+rid+".tmp", "frostline-time-scale-"+rid+".req"
	if err := fc.dev.Create(tmp, body); err != nil {
		return nil, fail("device-failed", "could not ask the runner to freeze: "+err.Error())
	}
	if err := fc.dev.Rename(tmp, req); err != nil {
		_ = fc.dev.Remove(tmp)
		return nil, fail("device-failed", "could not ask the runner to freeze: "+err.Error())
	}
	status, f := fc.awaitFrozen(ctx, rid)
	if f != nil {
		if f.kind == "timeout" || f.kind == "gone" {
			if err := fc.dev.Remove(req); err != nil && f.kind == "timeout" && errors.Is(err, fs.ErrNotExist) {
				_ = fc.dev.Create("frostline-frame-step-"+rid+".cancel", []byte(fmt.Sprintf("no freeze within %d s", int(frameFreezeWait.Seconds()))))
			}
		}
		return nil, f
	}
	return newObject().set("ok", true).set("frozen", true).set("id", rid).set("hz", hz).set("index", -1).set("b0_ns", status.get("b0_ns")).
		set("idle_timeout_s", idle).set("note", fmt.Sprintf(frameFreezeNote, idle)).set("next", "frostline frame step"), nil
}

// awaitFrozen waits for the runner's status to say the freeze holds the clock, or for it to refuse.
func (fc *frameCall) awaitFrozen(ctx context.Context, rid string) (doc, *failure) {
	end := fc.now().Add(frameFreezeWait)
	watch := &aliveWatch{fc: fc, what: "the freeze did not start"}
	for fc.now().Before(end) {
		status := fc.statusDoc(rid)
		if status.str("state") == "frozen" {
			return status, nil
		}
		if reply := fc.reply(rid); reply != nil {
			return nil, refused(reply, "the freeze did not start")
		}
		if f := watch.check(); f != nil {
			return nil, f
		}
		if f := fc.pause(ctx, 20*time.Millisecond); f != nil {
			return nil, f
		}
	}
	return nil, fail("timeout", fmt.Sprintf("the device did not freeze within %d s (warm-up and an idle device first); nothing is held now", int(frameFreezeWait.Seconds()))).
		with("next", "frostline logs")
}

// command sends one command to the freeze and waits for its answer, or for the freeze's end (final). One owner at a time (the
// slot lock), published exclusively, withdrawn only if it is still the caller's own; the wait ends at once when the runner is
// gone, and when no frame has been made for frameStallAfter.
func (fc *frameCall) command(ctx context.Context, held doc, body map[string]any, wait time.Duration) (got, final doc, f *failure) {
	rid := held.str("id")
	var salt [3]byte
	_, _ = rand.Read(salt[:])
	seq := fmt.Sprintf("c%d%s", time.Now().UnixMicro(), hex.EncodeToString(salt[:]))
	path, statusName := "frostline-frame-step-"+rid+".cmd", "frostline-frame-step-"+rid+".status"
	release, busy, err := fc.dev.Lock("frostline-frame-step-" + rid + ".slot")
	if err != nil {
		return nil, nil, fail("device-failed", "could not take the frame command slot: "+err.Error())
	}
	if busy {
		return nil, nil, fail("busy", "another frame command to this device is running").with("code", "busy").
			with("next", "repeat when it has been answered (frostline frame status)")
	}
	defer release()
	if st := fc.statusDoc(rid); st.str("state") == "stepping" {
		seen := pyText(st.get("seq"))
		if seen == "None" {
			seen = "?"
		}
		return nil, nil, fail("busy", fmt.Sprintf("a frame command (%s) is still running on this device", seen)).with("code", "busy").
			with("next", "repeat when it has ended (frostline frame status)")
	}
	body["seq"] = seq
	raw, _ := json.Marshal(body) // a map: its keys sorted, which the runner reads as any order
	tmp := ".frostline-frame-step-" + rid + ".cmd." + seq
	if createErr := fc.dev.Create(tmp, raw); createErr != nil {
		return nil, nil, fail("device-failed", "could not send the frame command: "+createErr.Error())
	}
	err = fc.dev.Link(tmp, path) // exclusive: never replaces a command that is there
	_ = fc.dev.Remove(tmp)
	if errors.Is(err, fs.ErrExist) {
		return nil, nil, fail("busy", "another frame command to this device is waiting").with("code", "busy").with("next", "repeat when it has been answered")
	}
	if err != nil {
		return nil, nil, fail("device-failed", "could not send the frame command: "+err.Error())
	}
	answer := "frostline-frame-step-" + rid + ".step-" + seq + ".json"
	end := fc.now().Add(wait)
	watch := &aliveWatch{fc: fc, what: "the frame command got no answer"}
	last, lastAt := int64(-1), fc.now() // -1: no status yet
	for fc.now().Before(end) {
		if data, rerr := fc.dev.Read(answer, frameReplyLimit); rerr == nil {
			if parsed := parseDoc(data); parsed != nil {
				_ = fc.dev.Remove(answer)
				return parsed, nil, nil
			}
		}
		if reply := fc.reply(rid); reply != nil {
			return nil, reply, nil
		}
		mark := int64(-1)
		if at, have := fc.dev.ModTime(statusName); have {
			mark = at
		}
		switch {
		case mark != last:
			last, lastAt = mark, fc.now()
		case fc.now().Sub(lastAt) > frameStallAfter:
			return nil, nil, fc.timedOut(path, seq, wait)
		}
		if f := watch.check(); f != nil {
			fc.withdraw(path, seq)
			return nil, nil, f
		}
		if f := fc.pause(ctx, 5*time.Millisecond); f != nil {
			return nil, nil, f
		}
	}
	return nil, nil, fc.timedOut(path, seq, wait)
}

func (fc *frameCall) timedOut(path, seq string, wait time.Duration) *failure {
	taken := !fc.withdraw(path, seq)
	tail := "; the command was withdrawn"
	if taken {
		tail = " (the command was taken and may still be running)"
	}
	return fail("timeout", fmt.Sprintf("the frozen device made no frame for %d s%s", int(min(wait, frameStallAfter).Seconds()), tail)).with("next", "frostline frame resume")
}

// withdraw takes back a command the runner has not taken yet, and only the caller's own (seq).
func (fc *frameCall) withdraw(path, seq string) bool {
	gone := path + ".withdrawn-" + seq
	if fc.dev.Rename(path, gone) != nil {
		return false
	}
	data, _ := fc.dev.Read(gone, frameDocLimit)
	mine := parseDoc(data).str("seq") == seq
	if !mine { // not ours (cannot happen while the slot is held): put it back for the runner
		_ = fc.dev.Link(gone, path)
	}
	_ = fc.dev.Remove(gone)
	return mine
}

// logRows are the frames first..last the step log has no row for, read before answering.
func (fc *frameCall) logRows(name string, first, last int) []int {
	seen := map[int]bool{}
	if data, err := fc.dev.Read(name, frameLogLimit); err == nil {
		for _, line := range bytes.Split(data, []byte("\n")) {
			var row struct {
				K json.RawMessage `json:"k"`
			}
			if json.Unmarshal(line, &row) != nil {
				continue
			}
			if k, ok := integer(row.K); ok && k >= first && k <= last {
				seen[k] = true
			}
		}
	}
	missing := []int{}
	for k := first; k <= last; k++ {
		if !seen[k] {
			missing = append(missing, k)
		}
	}
	return missing
}

func joinInts(values []int, limit int) string {
	if values == nil {
		return ""
	}
	parts := make([]string, 0, min(len(values), limit))
	for _, v := range values[:min(len(values), limit)] {
		parts = append(parts, strconv.Itoa(v))
	}
	return strings.Join(parts, ", ")
}

func (fc *frameCall) step(ctx context.Context, a *schema.FrameArgs) (*object, *failure, *service.Reply) {
	n := int(intOr(a.N, 1))
	if n < 1 || n > 600 {
		return nil, fail("usage", "N is 1..600 frames per step command"), nil
	}
	held := fc.frozen()
	var froze *object
	if held == nil {
		var f *failure
		if froze, f = fc.freeze(ctx, a); f != nil {
			return nil, f, nil
		}
		if held = fc.frozen(); held == nil {
			return nil, fail("device-failed", "the device froze but its freeze is no longer there").with("next", "frostline frame status"), nil
		}
	}
	noSave := flag(a.NoSave)
	got, final, f := fc.command(ctx, held, map[string]any{"op": "step", "n": n, "save": !noSave}, 60*time.Second+time.Duration(n)*35*time.Second)
	if f != nil {
		return nil, f, nil
	}
	if final != nil {
		why := final.str("error")
		switch {
		case truthy(final.get("resumed")):
			why = "it was resumed"
		case truthy(final.get("idle_timeout")):
			why = "no command for its idle timeout"
		case why == "":
			why = "unknown"
		}
		return nil, fail("device-failed", fmt.Sprintf("the freeze ended before this step ran (%s); nothing was stepped", why)).with("code", "ended").
			with("take", final.raw).with("next", "frostline frame step (it freezes again first)"), nil
	}
	if !truthy(got.get("ok")) {
		text := got.str("error")
		if got.str("code") == "ended" {
			if text == "" {
				text = "the freeze ended"
			}
			return nil, fail("device-failed", text).with("code", "ended").with("next", "frostline frame step (it freezes again first)"), nil
		}
		if text == "" {
			text = "refused"
		}
		return nil, fail("usage", text).with("next", "frostline frame step 1"), nil
	}
	return fc.stepAnswer(held, got, froze, n, noSave, deref(a.Out))
}

func (fc *frameCall) stepAnswer(held doc, got doc, froze *object, n int, noSave bool, out string) (*object, *failure, *service.Reply) {
	id := held.str("id")
	var frames []*object
	var rawFrames []json.RawMessage
	_ = json.Unmarshal(got.get("frames"), &rawFrames)
	pngs := tarFiles{}
	defer pngs.close()
	for _, raw := range rawFrames {
		frame := orderedDoc(raw)
		if frame == nil {
			continue
		}
		frame.drop("png")
		index, saved := frame.values["index"], truthy(frame.values["saved"])
		frame.drop("index")
		frame.drop("saved")
		if index == nil {
			index = json.RawMessage("null")
		}
		frame.set("index", index)
		frames = append(frames, frame)
		k, isInt := integer(index)
		if !saved || !isInt || k < 0 || k >= 100000 || noSave {
			continue
		}
		name := fmt.Sprintf("%06d.png", k)
		if out != "" {
			if data := fc.dev.PNG(id, k); data != nil {
				if file, err := temp(data); err == nil {
					pngs[name] = file
					frame.set("png", filepath.Join(out, name))
				}
			}
		} else if fc.dev.PNG(id, k) != nil {
			frame.set("png", fmt.Sprintf("frame-step-%s/f%05d.png", id, k))
		}
	}
	log := "frostline-frame-step-" + id + ".jsonl"
	result := newObject()
	for _, key := range []string{"index", "changed", "expected", "presented", "exact", "dropped", "inexact", "inexact_why", "frame_exact", "clock", "wall_s"} {
		result.set(key, got.get(key))
	}
	result.set("frame_exact", string(got.get("frame_exact")) == "true")
	if froze != nil {
		result.set("froze_first", true).set("b0_ns", froze.values["b0_ns"]).set("idle_timeout_s", froze.values["idle_timeout_s"])
	}
	var walls []float64
	for _, frame := range frames {
		var wall float64
		if json.Unmarshal(frame.values["wall_ms"], &wall) == nil {
			walls = append(walls, wall)
		}
	}
	result.set("ok", true).set("frozen", true).set("id", id)
	if len(walls) > 0 {
		var sum float64
		for _, w := range walls {
			sum += w
		}
		result.set("wall_ms_per_frame", py(observe.Round(sum/float64(len(walls)), 2)))
	} else {
		result.set("wall_ms_per_frame", nil)
	}
	listed := []*object{}
	if len(frames) > 0 {
		listed = frames[max(0, len(frames)-frameStepList):]
	}
	result.set("frames", listed).set("steps_log", log)
	if len(frames) > frameStepList {
		result.set("frames_listed", fmt.Sprintf("the last %d of %d; every frame is in steps_log", frameStepList, len(frames)))
	}
	var flags []string
	var indexes []int
	for _, frame := range frames {
		if k, ok := integer(frame.values["index"]); ok {
			indexes = append(indexes, k)
		}
	}
	var missing []int
	if len(indexes) > 0 {
		missing = fc.logRows(log, slices.Min(indexes), slices.Max(indexes))
	}
	if len(missing) > 0 || len(indexes) != n {
		result.set("steps_log_complete", false)
		flags = append(flags, fmt.Sprintf("steps_log is missing %d of %d rows of this step (frames %s)", len(missing), n, joinInts(missing, 20)))
	}
	var dropped []int
	var droppedRaw []json.RawMessage
	if json.Unmarshal(got.get("dropped"), &droppedRaw) == nil {
		for _, raw := range droppedRaw {
			k, _ := integer(raw)
			dropped = append(dropped, k)
		}
	}
	if len(dropped) > 0 {
		flags = append(flags, fmt.Sprintf("NOT frame-exact: %d of %s frames were not presented whole (frames %s)", len(dropped), pyText(got.get("expected")), joinInts(dropped, 20)))
	}
	if string(result.values["frame_exact"]) != "true" {
		var inexact []json.RawMessage
		_ = json.Unmarshal(got.get("inexact"), &inexact)
		total := fmt.Sprint(n)
		if truthy(got.get("expected")) {
			total = pyText(got.get("expected"))
		}
		var reasons []string
		if why := orderedDoc(got.get("inexact_why")); why != nil {
			for _, key := range why.keys[:min(len(why.keys), 4)] {
				reasons = append(reasons, fmt.Sprintf("%s x%s", key, pyText(why.values[key])))
			}
		}
		text := strings.Join(reasons, "; ")
		if text == "" {
			text = "see frames"
		}
		flags = append(flags, fmt.Sprintf("NOT frame-exact: %d of %s frames were not exact (%s)", len(inexact), total, text))
	}
	if len(flags) > 0 {
		result.set("flags", flags)
	}
	if out != "" {
		if sent := fc.m.sendFolderAs("out", pngs); sent != nil {
			return nil, nil, sent
		}
	}
	return result, nil, nil
}

func (fc *frameCall) resume(ctx context.Context) (*object, *failure) {
	if _, _, off := fc.unavailable(ctx); !off && fc.dev.Alive() == ports.AliveNo {
		return nil, fc.runnerGone("frame resume")
	}
	held := fc.frozen()
	if held == nil { // declarative: already live; a fixed take's hold is not this verb's to end
		if fc.hold() != nil {
			return nil, fail("busy", "a frame-step take holds this device clock; it gives it back when it ends").with("code", "busy").with("next", "wait for the take to end")
		}
		if why, unknown := fc.clockUnknown(); unknown {
			return nil, fail("device-failed", "the device clock state is unknown: "+pyText(why)).with("code", "clock-unknown").with("next", frameRelaunch)
		}
		return newObject().set("ok", true).set("frozen", false).set("already", true), nil
	}
	_, final, f := fc.command(ctx, held, map[string]any{"op": "resume"}, 30*time.Second)
	if f != nil {
		return nil, f
	}
	rid := held.str("id")
	end := fc.now().Add(30 * time.Second)
	watch := &aliveWatch{fc: fc, what: "the freeze did not confirm its end"}
	for final == nil && fc.now().Before(end) { // the take's own end: the parked link handed back, the clock flowing
		if final = fc.reply(rid); final == nil {
			if f := watch.check(); f != nil {
				return nil, f
			}
			if f := fc.pause(ctx, 20*time.Millisecond); f != nil {
				return nil, f
			}
		}
	}
	if final == nil {
		return nil, fail("timeout", "the freeze did not confirm its end within 30 s").with("next", "frostline logs")
	}
	steps, _ := integer(final.get("steps"))
	missed, _ := integer(final.get("missed"))
	inexactSteps, _ := integer(final.get("inexact_steps"))
	okay := truthy(final.get("ok"))
	if final.str("clock") == "unknown" {
		okay = false
	}
	result := newObject().set("ok", okay).set("frozen", false).set("id", rid).set("frames", steps).set("presented", steps-missed).set("expected", steps).
		set("exact", steps-inexactSteps).set("frame_exact", string(final.get("frame_exact")) == "true").set("released", final.get("released")).
		set("n_after", final.get("n_after")).set("clock", final.get("clock")).set("wall_s", final.get("wall_s"))
	for _, key := range []string{"inexact", "release_error", "clock_release_error", "cleanup_error", "stalled_k", "error"} {
		if truthy(final.get(key)) {
			result.set(key, final.get(key))
		}
	}
	if !okay {
		text := final.str("error")
		if text == "" {
			var inexact []string
			_ = json.Unmarshal(final.get("inexact"), &inexact)
			text = strings.Join(inexact, "; ")
		}
		result.set("error", "device-failed").set("message", "the device was not given back cleanly: "+text)
	}
	return result, nil
}

// sendFolderAs gives the caller the files as the folder its slot names. A nil result means it was sent.
func (m *mediaCall) sendFolderAs(slot string, files tarFiles) *service.Reply {
	return m.sendTar(wire.SlotName(slot), files)
}
