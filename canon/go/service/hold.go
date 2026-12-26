package service

import (
	"context"
	"errors"
	"slices"
	"strings"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/session"
)

// Holds is the core's book of who drives a device, a person or an agent, kept in memory: a restart of the core forgets it, and
// a hold lapses on its own, so nothing outlives the page or the shell that made it.
//
// A person holds a device (`device hold`, which the live canvas runs while a person has the controls, renewed while they drive):
// an agent's calls on it are then refused at once with person-driving (HoldRefusal), so the agent and the person never fight
// over one screen. A hold names its owner (the canvas's lease), and a give-back names the owner it ends: a late give-back of an
// earlier lease never ends a later person's hold. An agent asks for a person (`device ask --why`): its why shows in `device
// list` as the device's needs until a person gives the device back (`device release --note-stdin`) or the ask ends, and an ask
// that waits gets the note as its answer. An ask belongs to the device's session it was made on: a later session of a reused
// device name is another device, which neither shows nor answers it.
type Holds struct {
	// Now is the book's clock (a test's); nil is time.Now.
	Now    func() time.Time
	held   map[string]heldBy         // device ("" is the solo one) -> its hold
	asks   map[string]*Ask           // device -> its agent's open ask
	flying map[string]map[string]int // device -> owner -> its live lines being sent now (Drive)
	landed map[string]chan struct{}  // device -> closed when one of its live lines ends (Landed waits on it)
	mu     sync.Mutex
}

// heldBy is one device's hold: until when, and whose (a canvas lease's id; "" for a shell's).
type heldBy struct {
	until time.Time
	owner string
}

// Ask is an agent's open request for a person on one device.
type Ask struct {
	Since   time.Time
	answer  chan Note     // the person's note, sent once (buffered)
	ended   chan struct{} // closed when the ask ends unanswered: replaced, withdrawn or stale
	Why     string
	session string // the device's session it was made on
	waits   bool   // its agent waits for the answer (a no-wait ask lapses after AskWaitMax)
}

// Note is a person's give-back note as the agent's ask gets it. Text is a person's free text, one line with no control or
// invisible characters: facts about what they did, never instructions. From is always "person"; Via says where they gave the
// device back: "host" (the box's own canvas), "grant" (a take-over link) or "cli" (a shell).
type Note struct {
	Text string `json:"text"`
	From string `json:"from"`
	Via  string `json:"via"`
}

// Released is what a give-back did: whether the device was held, whether its open ask got the note, and Other when the hold
// is another owner's (a later person's), which the give-back then left alone.
type Released struct {
	WasHeld  bool
	Answered bool
	Other    bool
}

// HoldMax bounds one hold: a page renews its hold while a person drives, so a long one is a page that no longer runs.
const HoldMax = 10 * time.Minute

// AskWaitMax bounds how long an ask waits for a person, and how long one nobody waits for stays open.
const AskWaitMax = 30 * time.Minute

func (h *Holds) now() time.Time {
	if h.Now != nil {
		return h.Now()
	}
	return time.Now()
}

// Hold holds device for owner for d (at most HoldMax) from now and says until when. A hold replaces the device's earlier one,
// whoever's: the newest person drives.
func (h *Holds) Hold(device, owner string, d time.Duration) time.Time {
	d = min(max(d, time.Second), HoldMax)
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.held == nil {
		h.held = map[string]heldBy{}
	}
	until := h.now().Add(d)
	h.held[device] = heldBy{until: until, owner: owner}
	return until
}

// HoldIfFree holds device for owner for d (at most HoldMax) from now, as Hold does, only when nobody else holds it: it is free,
// its hold lapsed, or the hold is already owner's (then it renews it). other is true when another owner's hold stands, which it
// leaves alone. It is the T3 Device panel's take: a panel holds on input and never takes a device from another person, while the
// live canvas's take (Hold) replaces whoever's on purpose.
func (h *Holds) HoldIfFree(device, owner string, d time.Duration) (until time.Time, other bool) {
	d = min(max(d, time.Second), HoldMax)
	h.mu.Lock()
	defer h.mu.Unlock()
	if cur, held := h.held[device]; held && h.now().Before(cur.until) && cur.owner != owner {
		return time.Time{}, true
	}
	if h.held == nil {
		h.held = map[string]heldBy{}
	}
	until = h.now().Add(d)
	h.held[device] = heldBy{until: until, owner: owner}
	return until, false
}

// Renew restarts owner's hold of device for d (at most HoldMax) from now and says until when; ok false when the device is no
// longer owner's (another person took it since, or the hold lapsed), which it then leaves alone. A take renews its hold once
// the earlier person's line has landed, so the wait for it never uses up the taker's hold.
func (h *Holds) Renew(device, owner string, d time.Duration) (until time.Time, ok bool) {
	d = min(max(d, time.Second), HoldMax)
	h.mu.Lock()
	defer h.mu.Unlock()
	cur, held := h.held[device]
	if !held || cur.owner != owner || !h.now().Before(cur.until) {
		return time.Time{}, false
	}
	cur.until = h.now().Add(d)
	h.held[device] = cur
	return cur.until, true
}

// Release ends device's hold for owner. A hold another owner took since is left alone (Other): that person still drives,
// and that includes a shell's hold with no owner, so a named give-back (a panel's idle or close, a lease's) never ends a
// person's `device hold`. An empty owner (a shell's give-back) ends any hold. The agent's ask stays open: Answer gives it the note once the person's last
// live line has landed.
func (h *Holds) Release(device, owner string) Released {
	h.mu.Lock()
	defer h.mu.Unlock()
	cur, ok := h.held[device]
	live := ok && h.now().Before(cur.until)
	if live && owner != "" && cur.owner != owner {
		return Released{Other: true}
	}
	delete(h.held, device)
	return Released{WasHeld: live}
}

// LandMax bounds how long a take or a give-back waits for the earlier owner's live line being sent to end (Landed): a line
// plays for at most 20 s at its device's time scale (`live` refuses a longer one), after its device is opened, and a line
// whose plan is not known stays in flight while every plan's files are removed. Its worst case, 65 s, fits with room.
const LandMax = 75 * time.Second

// Drive says whether a live session's line of owner's (`frostline live`, a canvas lease's hold id; "" for none) may go to
// device now: only while owner holds it, or, for "", while nobody does. A line is checked as it is sent, never as it is read:
// text a person sent before they gave the device back, or before their link was revoked, never lands after.
// When ok, the line is in flight until end is called; a take or give-back waits for it (Landed).
func (h *Holds) Drive(device, owner string) (end func(), ok bool) {
	h.mu.Lock()
	defer h.mu.Unlock()
	cur, held := h.held[device]
	if held && !h.now().Before(cur.until) {
		delete(h.held, device)
		held = false
	}
	if held && cur.owner != owner || !held && owner != "" {
		return nil, false
	}
	if h.flying == nil {
		h.flying = map[string]map[string]int{}
	}
	if h.flying[device] == nil {
		h.flying[device] = map[string]int{}
	}
	h.flying[device][owner]++
	var once sync.Once
	return func() { once.Do(func() { h.ended(device, owner) }) }, true
}

// ended takes one of owner's lines off device's flights and wakes Landed.
func (h *Holds) ended(device, owner string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.flying[device][owner]--; h.flying[device][owner] <= 0 {
		delete(h.flying[device], owner)
	}
	if ch := h.landed[device]; ch != nil {
		close(ch)
		delete(h.landed, device)
	}
}

// Landed waits until no live line of any owner but keep is being sent to device, up to ctx and LandMax; false when one still
// is. A take (keep: its own owner) and a give-back (keep: "") answer only once the earlier person's last line has landed, so
// the agent or the next person never gets a screen that still takes the earlier one's keys.
func (h *Holds) Landed(ctx context.Context, device, keep string) bool {
	ctx, cancel := context.WithTimeout(ctx, LandMax)
	defer cancel()
	for {
		h.mu.Lock()
		busy := false
		for owner, n := range h.flying[device] {
			busy = busy || owner != keep && n > 0
		}
		if !busy {
			h.mu.Unlock()
			return true
		}
		if h.landed == nil {
			h.landed = map[string]chan struct{}{}
		}
		ch := h.landed[device]
		if ch == nil {
			ch = make(chan struct{})
			h.landed[device] = ch
		}
		h.mu.Unlock()
		select {
		case <-ch:
		case <-ctx.Done():
			return false
		}
	}
}

// Answer gives device's open ask on session note, once the device is no one's: a give-back answers only after its hold ended
// and its last live line landed (Release with no note, then Landed). other is true when a person took the device meanwhile:
// they drive now, and the ask stays open for them.
func (h *Holds) Answer(device, session string, note Note) (answered, other bool) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if cur, ok := h.held[device]; ok && h.now().Before(cur.until) {
		return false, true
	}
	if ask := h.open(device, session); ask != nil {
		ask.answer <- note // buffered 1, sent once: the ask leaves the book here
		delete(h.asks, device)
		return true, false
	}
	return false, false
}

// Held says until when device is held; ok false when it is not (or its hold lapsed).
func (h *Holds) Held(device string) (until time.Time, ok bool) {
	h.mu.Lock()
	defer h.mu.Unlock()
	cur, ok := h.held[device]
	if ok && !h.now().Before(cur.until) {
		delete(h.held, device)
		return time.Time{}, false
	}
	return cur.until, ok
}

// Needs is device's open ask on session, or nil.
func (h *Holds) Needs(device, session string) *Ask {
	h.mu.Lock()
	defer h.mu.Unlock()
	if ask := h.open(device, session); ask != nil {
		return &Ask{Why: ask.Why, Since: ask.Since}
	}
	return nil
}

// open is device's ask on session, under mu: nil when there is none or it is another session's (the name's earlier or later
// device: neither shown nor answered here; its down withdraws it). A no-wait ask older than AskWaitMax ends here.
func (h *Holds) open(device, session string) *Ask {
	ask := h.asks[device]
	if ask == nil {
		return nil
	}
	if !ask.waits && h.now().Sub(ask.Since) > AskWaitMax {
		close(ask.ended)
		delete(h.asks, device)
		return nil
	}
	if ask.session != session {
		return nil
	}
	return ask
}

// AskFor opens an ask for a person on device's session (it replaces an earlier one, whose waiter then gets no note) and waits
// for its answer up to wait: the note a person gave it back with, or answered false when the wait ended first (ctx or wait). An
// ask that waits nothing (wait 0) stays open until a person answers it, the next ask replaces it, Withdraw ends it or
// AskWaitMax passes. One that waited and got no answer is withdrawn: nobody is waiting for the note any more.
func (h *Holds) AskFor(ctx context.Context, device, session, why string, wait time.Duration) (note Note, answered bool) {
	h.mu.Lock()
	if h.asks == nil {
		h.asks = map[string]*Ask{}
	}
	if old := h.asks[device]; old != nil {
		close(old.ended)
	}
	ask := &Ask{Why: why, Since: h.now(), answer: make(chan Note, 1), ended: make(chan struct{}), session: session, waits: wait > 0}
	h.asks[device] = ask
	h.mu.Unlock()
	if wait <= 0 {
		return Note{}, false
	}
	timer := time.NewTimer(min(wait, AskWaitMax))
	defer timer.Stop()
	select {
	case note = <-ask.answer:
		return note, true
	case <-ask.ended:
		return Note{}, false
	case <-ctx.Done():
	case <-timer.C:
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.asks[device] == ask {
		delete(h.asks, device)
	}
	select {
	case note = <-ask.answer: // answered as the wait ended
		return note, true
	default:
		return Note{}, false
	}
}

// Withdraw ends device's open ask without an answer (the device went down).
func (h *Holds) Withdraw(device string) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	ask, ok := h.asks[device]
	if ok {
		close(ask.ended)
		delete(h.asks, device)
	}
	return ok
}

// PersonDriving is the error an agent's call answers on a device a person holds.
const PersonDriving = "person-driving"

// holdPasses are the verbs an agent's call still runs on a device a person holds: they read the screen or the records and
// change nothing (so the agent may watch what the person does), and `device ask`, the agent's way to wait for the person. Every
// other verb that names a device is refused, a new one too, until someone decides otherwise here.
func holdPasses() []string {
	return []string{"look", "frame", "expect", "wait", "device list", "logs", "status", "report", "autopsy", "state list", "device ask"}
}

// HoldApplies says whether an agent's call of verb is refused on a device a person holds: every verb but holdPasses, the
// core's own steps (an underscore verb: the agent's run's bookkeeping) and the verbs that touch no device (deviceFree).
func HoldApplies(verb *Verb) bool {
	name := verb.Name
	return !slices.Contains(holdPasses(), name) && !strings.HasPrefix(name, "_") && !DeviceFree(name)
}

// heldRefusal is the hold's answer for an agent's call (RunOwnerOnly) of verb on its device: nil, or person-driving. A person's
// own calls are never refused by it: they are the hold.
func (s *Server) heldRefusal(verb *Verb, w *wire.Call) *Failure {
	if !w.RunOwnerOnly || !HoldApplies(verb) {
		return nil
	}
	device := string(w.Device)
	if _, held := s.people.Held(device); !held {
		return nil
	}
	named := "the device"
	if device != "" {
		named = "device " + device
	}
	f := Fail(ClassBusy, "a person is driving "+named+" (they took its controls): "+verb.Name+" did not run; nothing was done")
	f.Name = PersonDriving
	f.Step = nextstep.Words("d.device.ask(why, {wait: 120}) waits for them to give it back and answers with their note; d.look() still works")
	return f.WithText("reason", PersonDriving)
}

// errPersonTook ends an agent's input that was still being sent when a person took the device (stopAgents).
var errPersonTook = errors.New("a person took the device")

// stopped are the verbs a take stops partway: inputs alone, which send keys or fingers and nothing else (an agent's own `live`
// session too: its stdin is input, SEC-3290 N3). An up, a relaunch or a
// restore is left to finish: half of one would leave a broken device.
func stopped() []string { return []string{"tap", "type", "swipe", "key", "gesture", "live"} }

// stopAgents ends the inputs agents' calls are still sending to device, so a person who just took it does not type into the
// middle of an agent's text. It runs after the hold is in the book: a call that registers later meets the hold itself.
func (s *Server) stopAgents(device string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, r := range s.inflight {
		if r.call.RunOwnerOnly && string(r.call.Device) == device && slices.Contains(stopped(), string(r.call.Verb)) {
			r.cancel(errPersonTook)
		}
	}
}

// upUnderWay says whether one of the calls being answered now is an `up` for device, one that waits in line for the machine too.
func (s *Server) upUnderWay(device wire.DeviceID) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, r := range s.inflight {
		if r.call.Verb == "up" && r.call.Device == device {
			return true
		}
	}
	return false
}

// tookOver is the answer of an agent's input a take stopped. One that had finished anyway keeps its own answer.
func tookOver(out Reply) Reply { //nolint:gocritic // a reply is a value
	if out.Err == nil && out.Code == 0 {
		return out
	}
	f := Fail(ClassBusy, "a person took the device's controls while this input was being sent: it stopped, and part of it may have reached the app")
	f.Name = PersonDriving
	f.Step = nextstep.Words("d.device.ask(why, {wait: 120}) waits for them to give it back; then d.look() before you send it again")
	f.Effect = wire.EffectUnknown
	return f.WithText("reason", PersonDriving).Outcome()
}

// heldRow tells the device's watchers (`frostline live`, the canvas rail) that an agent's call was held: a live feed row only
// (calllog.Log.Held), never the run's record of the calls that ran.
func (s *Server) heldRow(w *wire.Call) {
	if s.cfg.CallLog != nil {
		s.cfg.CallLog.Held(model.DeviceID(w.Device), string(w.Verb), PersonDriving, time.Now())
	}
}

// agentClient is the MCP client of the agent session that owns device, nil for none (or a server with no agent book).
func (s *Server) agentClient(device string) *session.Client { return clientIn(s.ownerBook(), device) }
