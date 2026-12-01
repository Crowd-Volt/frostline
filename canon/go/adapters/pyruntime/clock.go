package pyruntime

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"strconv"
	"time"

	"frostline/domain/model"
	"frostline/internal/sampler"
	"frostline/ports"
)

// This file is the frame-step protocol of the runtime's device clock: a request to freeze, one command at a time to step or resume,
// the statuses and replies the runner writes back, all in the launch's host-owned control folder (Folder). Only here are the names of
// those files known; the frame verb asks for a freeze, a step and a resume and is told what they came to.

const (
	frameRelaunch        = "frostline down; frostline up APP"
	frameForceRelaunch   = "frostline down; frostline up APP --variant framestep"
	frameCoreUnsupported = "the pinned core does not declare live-time-page (D251)"
	frameOffName         = "frostline-frame-step.off.json"
	frameOnName          = "frostline-frame-step.on.json"
	frameFreezeWait      = 120 * time.Second // warm-up, the pre-roll and an idle device (up to 30 s) before the freeze
	frameAliveEvery      = 500 * time.Millisecond
	// frameLook is the longest a wait goes without looking again: the folder's changes and the runner's end wake it sooner. It is
	// the bound of a lost wake and the grain of the wait's own deadlines, not a polling period.
	frameLook       = 250 * time.Millisecond
	frameStallAfter = 90 * time.Second // one frame's own bounds: five quiet budgets (2 s) and the 30 s ack timeout, with room
	frameDocLimit   = 4096
	frameReplyLimit = 1 << 20
	frameLogLimit   = 64 << 20
)

// frameOffNext is what to do about a reason the runner gives for starting a device without frame stepping.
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

type clockControl struct {
	dev   Folder
	w     ports.Waiter
	wake  <-chan struct{} // the folder says it changed (nil: waits are by time alone); set by arm
	stop  func()
	armed bool
	look  time.Duration // the longest a wait goes without looking (frameLook; a test sets it long to see the wakes alone)
}

var _ ports.ClockControl = (*clockControl)(nil)

// NewClock is ports.ClockControl over a launch's control folder, its waits on w.
func NewClock(dev Folder, w ports.Waiter) ports.ClockControl {
	return &clockControl{dev: dev, w: w, stop: func() {}, look: frameLook}
}

// arm starts watching the folder, before a request that is waited for is published: whatever the runner then writes is not
// missed. A clock that only reads (status) never arms.
func (c *clockControl) arm() {
	if !c.armed {
		c.armed = true
		c.wake, c.stop = c.dev.Changes()
	}
}

func raw(v any) json.RawMessage {
	b, err := json.Marshal(v)
	if err != nil {
		return json.RawMessage("null")
	}
	return b
}

func fault(kind, message string, fields ...ports.ClockField) *ports.ClockFault {
	return &ports.ClockFault{Kind: kind, Message: message, Fields: fields}
}

func with(key string, v any) ports.ClockField {
	if r, ok := v.(json.RawMessage); ok {
		return ports.ClockField{Key: key, Value: r}
	}
	return ports.ClockField{Key: key, Value: raw(v)}
}

func truthy(r json.RawMessage) bool {
	var v any
	if json.Unmarshal(r, &v) != nil {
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

func (c *clockControl) Owner() model.Owner     { return c.dev.Owner() }
func (c *clockControl) Alive() ports.Aliveness { return c.dev.Alive() }
func (c *clockControl) Close() {
	c.stop()
	c.dev.Close()
}

// await waits for d at most: a change in the control folder, or the runner's end, ends it at once. With no folder to watch (a
// test's), it is the waiter's time alone.
func (c *clockControl) await(ctx context.Context, d time.Duration) *ports.ClockFault {
	if c.wake != nil {
		select {
		case _, open := <-c.wake:
			if !open { // the watch has ended: waits are by time from here on, never a loop on a closed channel
				c.wake = nil
			} else {
				return nil
			}
		default:
		}
	}
	var err error
	if c.wake != nil {
		err = sampler.PauseOrWake(ctx, d, c.wake)
	} else {
		err = c.w.Wait(ctx, d)
	}
	if err != nil {
		return fault("timeout", "the call ended while the frame command was waiting", with("next", "frostline frame status"))
	}
	return nil
}

func (c *clockControl) readDoc(name string, limit int) *ports.ClockDoc {
	data, err := c.dev.Read(name, limit)
	if err != nil {
		return nil
	}
	return ports.ParseClockDoc(data)
}

// reply is the runner's final word on a freeze (frostline-time-scale-<id>.json), nil until it is written.
func (c *clockControl) reply(rid string) *ports.ClockDoc {
	return c.readDoc("frostline-time-scale-"+rid+".json", frameReplyLimit)
}

func (c *clockControl) statusDoc(rid string) *ports.ClockDoc {
	return c.readDoc("frostline-frame-step-"+rid+".status", frameDocLimit)
}

func (c *clockControl) Hold() (*ports.ClockDoc, bool) {
	data, held := c.dev.Hold()
	if !held {
		return nil, false
	}
	d := ports.ParseClockDoc(data)
	return d, d != nil
}

func (c *clockControl) Unknown() (json.RawMessage, bool) {
	d := c.readDoc("frostline-time-page.state.json", frameDocLimit)
	if d != nil && d.Str("clock") == "unknown" {
		return d.Get("why"), true
	}
	return nil, false
}

func (c *clockControl) Unavailable(ctx context.Context, member bool) *ports.ClockUnavailable {
	switch {
	case !c.dev.HasLaunch():
		return &ports.ClockUnavailable{Why: "this session's launch run is not known", Next: "frostline status"}
	case !c.dev.HasControl():
		return &ports.ClockUnavailable{Why: "this launch has no host-owned control folder (start it again with this kit's up)", Next: frameRelaunch}
	case c.dev.Exists("frostline-time-page.unsupported"):
		return &ports.ClockUnavailable{Why: frameCoreUnsupported, Next: "frostline update", CoreLacks: true}
	}
	step, err := c.dev.DisplayStep(ctx)
	if err != nil {
		return &ports.ClockUnavailable{Why: "the device has no frames directory", Next: frameRelaunch}
	}
	if !step {
		why, next := c.stepOff(member)
		return &ports.ClockUnavailable{Why: why, Next: next}
	}
	return nil
}

// stepOff is the reason a device started without the frame-step pieces: the runner's own, else DisplayHost's.
func (c *clockControl) stepOff(member bool) (why, next string) {
	if d := c.readDoc(frameOffName, frameDocLimit); d != nil {
		if reason := d.Str("why"); reason != "" {
			return "this device started without frame stepping: " + firstRunes(reason, 300), frameOffNext(d.Str("code"), member)
		}
	}
	if c.dev.Exists(frameOnName) {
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

func (c *clockControl) RunnerGone(what string) *ports.ClockFault {
	note := c.readDoc("frostline-time-page.warden.json", frameDocLimit)
	given := "no warden note (the clock may still be held)"
	if note.Str("clock") == "live" || truthy(note.Get("display")) {
		given = "the warden put the clock back to live time"
		if truthy(note.Get("display")) {
			given += " and released the display"
		}
	}
	warden := json.RawMessage("null")
	if note != nil && len(note.Fields) > 0 {
		warden = note.Raw
	}
	return fault("gone", what+": the device's runner is gone (its time-page lock is free); "+given,
		with("code", "runner-gone"), with("next", "frostline status; frostline down"), with("warden", warden))
}

// refused is the runner's refusal of a freeze or a command.
func refused(reply *ports.ClockDoc, what string) *ports.ClockFault {
	code := reply.Str("code")
	if code == "" {
		code = "refused"
	}
	text := reply.Str("error")
	if text == "" {
		text = "refused"
	}
	f := fault(frameKind(code), what+": "+text, with("code", code))
	switch code {
	case "core-lacks-d251":
		f.Fields = append(f.Fields, with("next", "frostline update (a kit with the 4.38 core), then frostline down; frostline up APP"))
	case "busy":
		f.Fields = append(f.Fields, with("next", "frostline frame status; repeat when the other command or take has ended"))
	}
	f.Fields = append(f.Fields, with("reply", reply.Raw))
	return f
}

// aliveWatch checks the runner's lock on its time page, at most every frameAliveEvery, for one wait.
type aliveWatch struct {
	next time.Time
	c    *clockControl
	what string
}

func (w *aliveWatch) check() *ports.ClockFault {
	if now := w.c.w.Now(); !now.Before(w.next) {
		w.next = now.Add(frameAliveEvery)
		if w.c.dev.Alive() == ports.AliveNo {
			return w.c.RunnerGone(w.what)
		}
	}
	return nil
}

func frameID(kind string) string {
	var salt [4]byte
	_, _ = rand.Read(salt[:])
	return fmt.Sprintf("%s%d%s", kind, time.Now().UnixMilli(), hex.EncodeToString(salt[:]))
}

func (c *clockControl) Freeze(ctx context.Context, hz, idle int) (string, *ports.ClockDoc, *ports.ClockFault) {
	c.arm()
	rid := frameID("frz")
	body, _ := json.Marshal(map[string]any{"id": rid, "frame_step": map[string]any{"interactive": true, "hz": hz, "idle_timeout_s": idle, "save": "none"}})
	tmp, req := ".frostline-time-scale-"+rid+".tmp", "frostline-time-scale-"+rid+".req"
	if err := c.dev.Create(tmp, body); err != nil {
		return "", nil, fault("device-failed", "could not ask the runner to freeze: "+err.Error())
	}
	if err := c.dev.Rename(tmp, req); err != nil {
		_ = c.dev.Remove(tmp)
		return "", nil, fault("device-failed", "could not ask the runner to freeze: "+err.Error())
	}
	status, f := c.awaitFrozen(ctx, rid)
	if f != nil {
		if f.Kind == "timeout" || f.Kind == "gone" {
			if err := c.dev.Remove(req); err != nil && f.Kind == "timeout" && errors.Is(err, fs.ErrNotExist) {
				_ = c.dev.Create("frostline-frame-step-"+rid+".cancel", []byte(fmt.Sprintf("no freeze within %d s", int(frameFreezeWait.Seconds()))))
			}
		}
		return "", nil, f
	}
	return rid, status, nil
}

// awaitFrozen waits for the runner's status to say the freeze holds the clock, or for it to refuse.
func (c *clockControl) awaitFrozen(ctx context.Context, rid string) (*ports.ClockDoc, *ports.ClockFault) {
	end := c.w.Now().Add(frameFreezeWait)
	watch := &aliveWatch{c: c, what: "the freeze did not start"}
	for c.w.Now().Before(end) {
		status := c.statusDoc(rid)
		if status.Str("state") == "frozen" {
			return status, nil
		}
		if reply := c.reply(rid); reply != nil {
			return nil, refused(reply, "the freeze did not start")
		}
		if f := watch.check(); f != nil {
			return nil, f
		}
		if f := c.await(ctx, c.look); f != nil {
			return nil, f
		}
	}
	return nil, fault("timeout", fmt.Sprintf("the device did not freeze within %d s (warm-up and an idle device first); nothing is held now", int(frameFreezeWait.Seconds())),
		with("next", "frostline logs"))
}

// command sends one command to the freeze and waits for its answer, or for the freeze's end (final). One owner at a time (the slot
// lock), published exclusively, withdrawn only if it is still the caller's own; the wait ends at once when the runner is gone, and
// when no frame has been made for frameStallAfter.
func (c *clockControl) command(ctx context.Context, held *ports.ClockDoc, body map[string]json.RawMessage, wait time.Duration) (got, final *ports.ClockDoc, f *ports.ClockFault) {
	c.arm()
	rid := held.Str("id")
	var salt [3]byte
	_, _ = rand.Read(salt[:])
	seq := fmt.Sprintf("c%d%s", time.Now().UnixMicro(), hex.EncodeToString(salt[:]))
	path, statusName := "frostline-frame-step-"+rid+".cmd", "frostline-frame-step-"+rid+".status"
	release, busy, err := c.dev.Lock("frostline-frame-step-" + rid + ".slot")
	if err != nil {
		return nil, nil, fault("device-failed", "could not take the frame command slot: "+err.Error())
	}
	if busy {
		return nil, nil, fault("busy", "another frame command to this device is running", with("code", "busy"),
			with("next", "repeat when it has been answered (frostline frame status)"))
	}
	defer release()
	if st := c.statusDoc(rid); st.Str("state") == "stepping" {
		seen := pyText(st.Get("seq"))
		if seen == "None" {
			seen = "?"
		}
		return nil, nil, fault("busy", fmt.Sprintf("a frame command (%s) is still running on this device", seen), with("code", "busy"),
			with("next", "repeat when it has ended (frostline frame status)"))
	}
	body["seq"] = raw(seq)
	payload, _ := json.Marshal(body) // a map: its keys sorted, which the runner reads as any order
	tmp := ".frostline-frame-step-" + rid + ".cmd." + seq
	if createErr := c.dev.Create(tmp, payload); createErr != nil {
		return nil, nil, fault("device-failed", "could not send the frame command: "+createErr.Error())
	}
	err = c.dev.Link(tmp, path) // exclusive: never replaces a command that is there
	_ = c.dev.Remove(tmp)
	if errors.Is(err, fs.ErrExist) {
		return nil, nil, fault("busy", "another frame command to this device is waiting", with("code", "busy"), with("next", "repeat when it has been answered"))
	}
	if err != nil {
		return nil, nil, fault("device-failed", "could not send the frame command: "+err.Error())
	}
	answer := "frostline-frame-step-" + rid + ".step-" + seq + ".json"
	end := c.w.Now().Add(wait)
	watch := &aliveWatch{c: c, what: "the frame command got no answer"}
	last, lastAt := int64(-1), c.w.Now() // -1: no status yet
	for c.w.Now().Before(end) {
		if data, rerr := c.dev.Read(answer, frameReplyLimit); rerr == nil {
			if parsed := ports.ParseClockDoc(data); parsed != nil {
				_ = c.dev.Remove(answer)
				return parsed, nil, nil
			}
		}
		if reply := c.reply(rid); reply != nil {
			return nil, reply, nil
		}
		mark := int64(-1)
		if at, have := c.dev.ModTime(statusName); have {
			mark = at
		}
		switch {
		case mark != last:
			last, lastAt = mark, c.w.Now()
		case c.w.Now().Sub(lastAt) > frameStallAfter:
			return nil, nil, c.timedOut(path, seq, wait)
		}
		if f := watch.check(); f != nil {
			c.withdraw(path, seq)
			return nil, nil, f
		}
		if f := c.await(ctx, c.look); f != nil {
			return nil, nil, f
		}
	}
	return nil, nil, c.timedOut(path, seq, wait)
}

func (c *clockControl) timedOut(path, seq string, wait time.Duration) *ports.ClockFault {
	taken := !c.withdraw(path, seq)
	tail := "; the command was withdrawn"
	if taken {
		tail = " (the command was taken and may still be running)"
	}
	return fault("timeout", fmt.Sprintf("the frozen device made no frame for %d s%s", int(min(wait, frameStallAfter).Seconds()), tail), with("next", "frostline frame resume"))
}

// withdraw takes back a command the runner has not taken yet, and only the caller's own (seq).
func (c *clockControl) withdraw(path, seq string) bool {
	gone := path + ".withdrawn-" + seq
	if c.dev.Rename(path, gone) != nil {
		return false
	}
	data, _ := c.dev.Read(gone, frameDocLimit)
	mine := ports.ParseClockDoc(data).Str("seq") == seq
	if !mine { // not ours (cannot happen while the slot is held): put it back for the runner
		_ = c.dev.Link(gone, path)
	}
	_ = c.dev.Remove(gone)
	return mine
}

func (c *clockControl) Step(ctx context.Context, held *ports.ClockDoc, n int, save bool) (got, final *ports.ClockDoc, f *ports.ClockFault) {
	body := map[string]json.RawMessage{"op": raw("step"), "n": raw(n), "save": raw(save)}
	return c.command(ctx, held, body, 60*time.Second+time.Duration(n)*35*time.Second)
}

func (c *clockControl) Resume(ctx context.Context, held *ports.ClockDoc) (*ports.ClockDoc, *ports.ClockFault) {
	_, final, f := c.command(ctx, held, map[string]json.RawMessage{"op": raw("resume")}, 30*time.Second)
	return final, f
}

func (c *clockControl) StepsLog(id string) string { return "frostline-frame-step-" + id + ".jsonl" }

func (c *clockControl) FramePath(id string, k int) string {
	return fmt.Sprintf("frame-step-%s/f%05d.png", id, k)
}

func (c *clockControl) Ended(ctx context.Context, rid string, wait time.Duration) (*ports.ClockDoc, *ports.ClockFault) {
	c.arm()
	end := c.w.Now().Add(wait)
	watch := &aliveWatch{c: c, what: "the freeze did not confirm its end"}
	for c.w.Now().Before(end) { // the take's own end: the parked link handed back, the clock flowing
		if final := c.reply(rid); final != nil {
			return final, nil
		}
		if f := watch.check(); f != nil {
			return nil, f
		}
		if f := c.await(ctx, c.look); f != nil {
			return nil, f
		}
	}
	return nil, fault("timeout", fmt.Sprintf("the freeze did not confirm its end within %d s", int(wait.Seconds())), with("next", "frostline logs"))
}

func (c *clockControl) MissingRows(id string, first, last int) []int {
	seen := map[int]bool{}
	if data, err := c.dev.Read(c.StepsLog(id), frameLogLimit); err == nil {
		for _, line := range bytes.Split(data, []byte("\n")) {
			var row struct {
				K json.RawMessage `json:"k"`
			}
			if json.Unmarshal(line, &row) != nil {
				continue
			}
			var n json.Number
			if json.Unmarshal(row.K, &n) != nil {
				continue
			}
			if k, err := strconv.ParseInt(n.String(), 10, 64); err == nil && k >= int64(first) && k <= int64(last) {
				seen[int(k)] = true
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

func (c *clockControl) PNG(id string, k int) []byte { return c.dev.PNG(id, k) }

// pyText is a JSON value as Python's str() writes it, for the one place a runner's value is quoted into a sentence.
func pyText(r json.RawMessage) string {
	var s string
	if json.Unmarshal(r, &s) == nil {
		return s
	}
	switch t := string(bytes.TrimSpace(r)); t {
	case "null":
		return "None"
	case "true":
		return "True"
	case "false":
		return "False"
	default:
		return t
	}
}
