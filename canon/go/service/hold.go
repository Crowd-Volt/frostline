package service

import (
	"context"
	"slices"
	"strings"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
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
	Now  func() time.Time
	held map[string]heldBy // device ("" is the solo one) -> its hold
	asks map[string]*Ask   // device -> its agent's open ask
	mu   sync.Mutex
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

// Release ends device's hold for owner and answers its open ask on session with note (nil: none). A hold another owner took
// since is left alone, and its ask is not answered: that person still drives. An empty owner (a shell's give-back) ends any
// hold. A release with no note ends the hold only; the ask stays open for the next person.
func (h *Holds) Release(device, owner, session string, note *Note) Released {
	h.mu.Lock()
	defer h.mu.Unlock()
	cur, ok := h.held[device]
	live := ok && h.now().Before(cur.until)
	if live && owner != "" && cur.owner != "" && cur.owner != owner {
		return Released{Other: true}
	}
	delete(h.held, device)
	r := Released{WasHeld: live}
	if ask := h.open(device, session); ask != nil && note != nil {
		ask.answer <- *note // buffered 1, sent once: the ask leaves the book here
		delete(h.asks, device)
		r.Answered = true
	}
	return r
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
	f.Next = "d.device.ask(why, {wait: 120}) waits for them to give it back and answers with their note; d.look() still works"
	return f.WithText("reason", PersonDriving)
}

// heldRow tells the device's watchers (`frostline live`, the canvas rail) that an agent's call was held: a live feed row only
// (calllog.Log.Held), never the run's record of the calls that ran.
func (s *Server) heldRow(w *wire.Call) {
	if s.cfg.CallLog != nil {
		s.cfg.CallLog.Held(model.DeviceID(w.Device), string(w.Verb), PersonDriving, time.Now())
	}
}

// agentClient is the MCP client of the agent session that owns device, nil for none (or a server with no agent book).
func (s *Server) agentClient(device string) *session.Client {
	if s.cfg.AgentSessions == nil {
		return nil
	}
	return s.cfg.AgentSessions.Client(device)
}
