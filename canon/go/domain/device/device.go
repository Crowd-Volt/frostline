// Package device is the decision core of the device actor (ENGINE-DESIGN, "one event loop per device"): which call on one
// device runs now, which waits and which is refused; what an input's settle watch leaves for the next call; and when the device
// is wedged. It is pure: no I/O, no clock and no goroutines. The time arrives with every event and what must happen leaves as
// effects, which the actor (service/actor.go) carries out. The actor holds one State per device and is its only writer.
//
// Two machines run here, both tables: the device's (lifecycle.DeviceTransition: reachable or wedged) and each call's
// (CallTable: waiting, running, watching). The rules they decide, each once:
//
//   - An Exclusive call (a Go mutation) runs alone on its device, in arrival order, and holds the device until its settle watch
//     ends. A Shared call (a read, a Python verb, a launch) runs beside others.
//   - A call that reads or changes the screen (Call.Screen) does not start while a settle watch runs: nobody reads or taps a
//     moving screen. A watch belongs to the call that began it; a newer watch ends the older one. An input that waits only for
//     its own target and answers to its own conditions (Call.Overtakes) ends its sender's running watch when it arrives instead.
//   - A call that stops or starts the device over (Call.Stops) ends the watch, the one running when it arrives and one that
//     begins while it waits, and drops what an older watch found.
//   - What a watch found is kept for Limits.Keep, for the next call of the same sender that can carry it (Call.Carries), once.
//   - A device holds at most Limits.Queue calls and one uid at most Limits.PerUID of them; beyond, the call is refused busy
//     before anything is sent.
//   - A running call past its deadline plus Limits.Grace wedges the device (CallOverdue): every new call is refused busy until
//     the wedging call ends (StuckCallEnded), and then the next overdue call, if any, wedges it again.
//   - A screen read sees no half-applied input that arrived before it: it waits for every earlier input (an Exclusive call that
//     carries a result) until that input has answered and its settle watch ended, `--expect-*` waits included. An input that
//     arrives after a read does not wait for it: arrival order decides.
//   - A lifecycle call (Call.Stops) is a barrier: no input or screen read starts while one runs, or while one waits that arrived
//     before it, so nothing races a launch, a relaunch or a teardown. A lifecycle call waits for the Exclusive call that runs (an
//     input is never cut in half) and for a running lifecycle call, except a teardown (Call.Ends: down), which stops a launch.
//     It does not wait for queued calls, but passes a waiting call at most once: a call it passed goes before any later
//     lifecycle call, so a stream of relaunches cannot starve an input. Running reads (look, flow, test, record) are not waited
//     for. A wedged device refuses every call, down included, until the wedging call ends.
package device

import (
	"encoding/json"
	"fmt"
	"slices"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/machine"
)

// Class is how a call shares its device.
type Class uint8

// The classes.
const (
	// Shared calls run beside each other and beside the Exclusive one.
	Shared Class = iota + 1
	// Exclusive calls run one at a time, in arrival order.
	Exclusive
)

// Sender is who a call was made for: the kernel's uid and the account it acts for. A call the service account makes for a member
// keeps the service's uid and carries the member's account, so the uid alone would hand one member's result to another.
type Sender struct {
	Account string
	UID     uint32
}

// Tail is what a settle watch found, for the next call on the device to carry.
type Tail struct {
	// Line is the line a human reads in its place.
	Line string
	// JSON is the `previous_input` object a JSON reply carries.
	JSON json.RawMessage
}

// Call is one call admitted to a device.
type Call struct {
	// Deadline arms the watchdog when the call starts; zero arms none.
	Deadline time.Time
	ID       string
	Sender   Sender
	Class    Class
	// Screen: the call waits for a running settle watch before it starts.
	Screen bool
	// Carries: the call takes what the last watch found, when it was its sender's.
	Carries bool
	// Overtakes: the call is an input that waits for its own target to be still and is judged by its own conditions (a tap by
	// label with --expect-visible or --expect-gone): it ends the running watch of its sender's earlier input when it arrives,
	// rather than wait for the rest of the screen to settle. Another sender's watch it waits for, as any screen call does.
	Overtakes bool
	// Stops: the call stops or starts the device over (down, up, relaunch, snapshot restore, data clear): a watch means nothing
	// after it, and the inputs and screen reads behind it wait for it.
	Stops bool
	// Ends: the call tears the device down (down): it does not wait for a running launch.
	Ends bool
	// Alone: no call that reaches into the device runs beside it (device pause stops every process of it, so a read beside it
	// would run out its deadline against a stopped app). The device's loop refuses it busy while a Shared call that reaches the
	// device runs or waits there (it waits for a running input and ends its watch as any Stops call does), and refuses busy
	// every call that reaches the device and arrives while it runs.
	Alone bool
	// Reaches: the call reaches into the device's processes (a paused device refuses it): what an Alone call does not run beside.
	Reaches bool
}

// Limits bound one device.
type Limits struct {
	// Queue is how many calls a device holds at once, running or waiting.
	Queue int
	// PerUID is one uid's share of Queue.
	PerUID int
	// Keep is how long a watch's result waits for a call that can carry it.
	Keep time.Duration
	// Grace is how long past its deadline a call runs before it wedges its device.
	Grace time.Duration
}

// Busy is why a call was refused before anything was sent.
type Busy string

// The reasons. InboxFull is the actor's own: the device's loop did not take the call at all.
const (
	QueueFull Busy = "queue-full"
	Wedged    Busy = "wedged"
	InboxFull Busy = "inbox-full"
	// Occupied: an Alone call met another call on the device, or a call met a running Alone one.
	Occupied Busy = "occupied"
)

// CallPhase is one call's phase on its device.
type CallPhase uint8

// The call phases. A call leaves the device from Waiting (it left, or was refused) or from any phase when it finishes.
const (
	// Waiting for its turn or for a settle watch.
	Waiting CallPhase = iota + 1
	// Running: its handler runs, or ran and answered.
	Running
	// Watching: it answered and its settle watch runs. At most one call on a device watches.
	Watching
)

func (p CallPhase) String() string {
	switch p {
	case Waiting:
		return "waiting"
	case Running:
		return "running"
	case Watching:
		return "watching"
	}
	return fmt.Sprintf("device.CallPhase(%d)", uint8(p))
}

// CallEvent moves a call's phase.
type CallEvent uint8

// The call events.
const (
	// CallStart: the call may run now.
	CallStart CallEvent = iota + 1
	// CallWatch: the call answered and began its settle watch.
	CallWatch
	// CallUnwatch: its watch ended, or a newer one replaced it.
	CallUnwatch
)

func (e CallEvent) String() string {
	switch e {
	case CallStart:
		return "start"
	case CallWatch:
		return "watch"
	case CallUnwatch:
		return "unwatch"
	}
	return fmt.Sprintf("device.CallEvent(%d)", uint8(e))
}

var callTable = machine.New(
	machine.R(Waiting, CallStart, Running),
	machine.R(Running, CallWatch, Watching),
	machine.R(Watching, CallWatch, Watching), // a watch begun again by the same call
	machine.R(Watching, CallUnwatch, Running),
)

// CallTable is the call phase table.
func CallTable() machine.Table[CallPhase, CallEvent] { return callTable }

// Event is what reaches a device's loop.
//
//sumtype:decl
type Event interface{ isEvent() }

type (
	// Admit asks for a place on the device.
	Admit struct{ Call Call }
	// Leave says the caller of a call that has not started went away (its deadline, a cancel, a closed connection).
	Leave struct{ ID string }
	// TailBegin says the running call answered and left its settle watch running.
	TailBegin struct{ ID string }
	// TailEnd says the call's watch ended. A nil Result is a watch that was cancelled or ran out of time: it found no end state.
	TailEnd struct {
		Result *Tail
		ID     string
	}
	// PutBack returns a result a call took and could not carry.
	PutBack struct {
		Result *Tail
		Sender Sender
	}
	// Aside says a running lifecycle call only waits now for something outside the device (an `up` in line for the machine). While it
	// stands aside the device's other calls run as if it were not there.
	Aside struct{ ID string }
	// Return says the call wants to go on: what comes from now on waits for it, and it hears Resumed when no input and no other
	// lifecycle call runs any more.
	Return struct{ ID string }
	// Finish says the call ended, its watch included. Its place is free.
	Finish struct{ ID string }
	// Overdue says the watchdog of the call fired.
	Overdue struct{ ID string }
	// Expire says the kept result's time may be up.
	Expire struct{}
)

func (Admit) isEvent()     {}
func (Leave) isEvent()     {}
func (TailBegin) isEvent() {}
func (TailEnd) isEvent()   {}
func (PutBack) isEvent()   {}
func (Aside) isEvent()     {}
func (Return) isEvent()    {}
func (Finish) isEvent()    {}
func (Overdue) isEvent()   {}
func (Expire) isEvent()    {}

// Effect is what the actor must do after an event.
//
//sumtype:decl
type Effect interface{ isEffect() }

type (
	// Started says the call runs now. Previous is the result it carries, nil for none.
	Started struct {
		Previous *Tail
		ID       string
	}
	// Resumed says a call that stood aside has its turn again.
	Resumed struct{ ID string }
	// Refused says the call was refused before anything was sent.
	Refused struct {
		ID     string
		Reason Busy
	}
	// Left acknowledges a Leave and says what the call was waiting for.
	Left struct {
		ID  string
		For Wait
	}
	// StopTail ends the settle watch the call began.
	StopTail struct{ ID string }
	// Watch arms the call's watchdog to fire at At.
	Watch struct {
		At time.Time
		ID string
	}
	// Unwatch disarms the call's watchdog.
	Unwatch struct{ ID string }
	// Keep arms the kept result's expiry at At.
	Keep struct{ At time.Time }
	// WedgedBy says the call is overdue and the device is wedged by it.
	WedgedBy struct{ ID string }
	// Unwedged says the wedging call ended.
	Unwedged struct{ ID string }
)

// Wait is what a waiting call waits for, the first of them in this order.
type Wait uint8

// The waits.
const (
	// ForTurn: an Exclusive call waits for the one that runs or waits ahead of it.
	ForTurn Wait = iota + 1
	// ForLifecycle: an input or a screen read waits for a launch, relaunch or teardown.
	ForLifecycle
	// ForSettle: a screen call waits for a settle watch.
	ForSettle
	// ForInput: a screen read waits for an input that arrived before it and has not answered.
	ForInput
)

func (Started) isEffect()  {}
func (Resumed) isEffect()  {}
func (Refused) isEffect()  {}
func (Left) isEffect()     {}
func (StopTail) isEffect() {}
func (Watch) isEffect()    {}
func (Unwatch) isEffect()  {}
func (Keep) isEffect()     {}
func (WedgedBy) isEffect() {}
func (Unwedged) isEffect() {}

type entry struct {
	call    Call
	seq     uint64 // arrival order on the device
	phase   CallPhase
	overdue bool // orthogonal to the phase: its watchdog fired
	passed  bool // a lifecycle call started while it waited: no later one passes it again
	aside   bool // it stands aside, without a turn (Aside), until it is Resumed
	returns bool // it asked for its turn again (Return)
}

type kept struct {
	at     time.Time
	result *Tail
	sender Sender
}

// State is one device. The zero value is not ready: use New or Recovered.
type State struct {
	calls    map[string]entry
	perUID   map[uint32]int
	kept     *kept
	holder   string   // the Exclusive call that runs (through its watch)
	watcher  string   // the call in phase Watching, "" for none
	wedgedBy string   // the overdue call that wedged the device
	waiting  []string // calls in phase Waiting, in arrival order
	limits   Limits
	seq      uint64 // the last arrival number
	faults   int    // transitions a table refused: a bug in this package, never a caller's doing
	phase    lifecycle.DeviceState
}

// New is an idle device.
func New(limits Limits) *State {
	return &State{calls: map[string]entry{}, perUID: map[uint32]int{}, limits: limits, phase: lifecycle.DeviceReachable}
}

// Recovered rebuilds, at time at, a device whose loop crashed (the actor's supervisor): the calls still running hold their places
// (the actor has cancelled them; their Finish frees them), the one whose watch still runs keeps the screen blocked until it ends,
// and a call already past its watchdog wedges the device again. Nothing that waited is kept: the actor has answered those. The
// effects re-arm the watchdogs of the others.
func Recovered(at time.Time, limits Limits, running []Call, watcher string) (*State, []Effect) {
	s := New(limits)
	var out []Effect
	for _, c := range running {
		if _, dup := s.calls[c.ID]; dup {
			continue
		}
		s.seq++
		e := entry{call: c, phase: Running, seq: s.seq}
		s.perUID[c.Sender.UID]++
		if c.Class == Exclusive && s.holder == "" {
			s.holder = c.ID
		}
		if c.ID == watcher {
			e.phase = s.move(e.phase, CallWatch)
			s.watcher = c.ID
		}
		switch due := c.Deadline.Add(limits.Grace); {
		case c.Deadline.IsZero():
		case !at.Before(due):
			e.overdue = true
		default:
			out = append(out, Watch{ID: c.ID, At: due})
		}
		s.calls[c.ID] = e
	}
	for _, id := range s.order() {
		if s.calls[id].overdue {
			return s, append(out, s.wedge(id)...)
		}
	}
	return s, out
}

// On applies one event at time at and returns the effects, in the order the actor carries them out.
func (s *State) On(at time.Time, ev Event) []Effect {
	switch ev := ev.(type) {
	case Admit:
		return s.admit(at, &ev.Call)
	case Leave:
		return s.leave(at, ev.ID)
	case TailBegin:
		return s.tailBegin(ev.ID)
	case TailEnd:
		return s.tailEnd(at, ev.ID, ev.Result)
	case PutBack:
		return s.putBack(at, ev.Sender, ev.Result)
	case Aside:
		return s.standAside(at, ev.ID)
	case Return:
		return s.goOn(at, ev.ID)
	case Finish:
		return s.finish(at, ev.ID)
	case Overdue:
		return s.overdue(ev.ID)
	case Expire:
		if s.kept != nil && !s.fresh(at) {
			s.kept = nil
		}
		return nil
	}
	return nil
}

// move steps a call's machine. The device sends only events the call's phase accepts; a pair the table refuses leaves the
// phase as it is and is counted in faults, which the simulation tests require to stay zero.
func (s *State) move(phase CallPhase, ev CallEvent) CallPhase {
	to, err := callTable.Next(phase, ev)
	if err != nil {
		s.faults++
		return phase
	}
	return to
}

// fresh reports whether the kept result may still be carried at time at.
func (s *State) fresh(at time.Time) bool { return at.Sub(s.kept.at) < s.limits.Keep }

func (s *State) admit(at time.Time, c *Call) []Effect {
	var out []Effect
	if c.Stops {
		if s.watcher != "" {
			out = append(out, StopTail{ID: s.watcher})
		}
		s.kept = nil
	}
	if watching, ok := s.calls[s.watcher]; ok && c.Overtakes && !c.Stops && watching.call.Sender == c.Sender {
		out = append(out, StopTail{ID: s.watcher})
	}
	_, dup := s.calls[c.ID]
	switch {
	case s.phase == lifecycle.DeviceWedged:
		return append(out, Refused{ID: c.ID, Reason: Wedged})
	case dup || len(s.calls) >= s.limits.Queue || s.perUID[c.Sender.UID] >= s.limits.PerUID:
		return append(out, Refused{ID: c.ID, Reason: QueueFull})
	}
	s.seq++
	s.calls[c.ID] = entry{call: *c, phase: Waiting, seq: s.seq}
	s.perUID[c.Sender.UID]++
	s.waiting = append(s.waiting, c.ID)
	return append(out, s.pump(at)...)
}

// pump starts every waiting call that may run now: lifecycle calls first (they pass queued inputs), then the rest in arrival
// order. An Exclusive call never passes an earlier one.
func (s *State) pump(at time.Time) []Effect {
	out := s.resume()
	for _, lifecycleOnly := range []bool{true, false} {
		exclusiveAhead := false
		still := make([]string, 0, len(s.waiting))
		for _, id := range s.waiting {
			e := s.calls[id]
			if lifecycleOnly && !e.call.Stops || s.blocked(e, exclusiveAhead) {
				still = append(still, id)
				exclusiveAhead = exclusiveAhead || e.call.Class == Exclusive && !lifecycleOnly
				continue
			}
			var started []Effect
			e, started = s.start(at, e)
			s.calls[id] = e
			out = append(out, started...)
		}
		s.waiting = still
	}
	return out
}

// resume gives a call that stood aside its turn again, by the rules of a lifecycle call that starts.
func (s *State) resume() []Effect {
	var out []Effect
	for _, id := range s.order() {
		if e := s.calls[id]; e.returns && !s.blocked(e, false) {
			e.aside, e.returns = false, false
			s.calls[id] = e
			out = append(out, Resumed{ID: id})
		}
	}
	return out
}

// blocked reports whether the call must wait.
func (s *State) blocked(e entry, exclusiveAhead bool) bool { //nolint:gocritic // entries are values: a pointer into the map is what nilaway cannot follow
	return s.waitsFor(e, exclusiveAhead) != 0
}

// waitsFor is what the call waits for, 0 for nothing. exclusiveAhead says an Exclusive call waits ahead of it.
func (s *State) waitsFor(e entry, exclusiveAhead bool) Wait { //nolint:gocritic // as blocked
	switch {
	case e.call.Stops && s.holder != "":
		return ForTurn // a lifecycle call waits for the Exclusive call that runs
	case e.call.Stops && s.passedAhead(e):
		return ForTurn // and for a call a lifecycle call already passed
	case e.call.Stops && !e.call.Ends && s.lifecycleRuns():
		return ForLifecycle // and, unless it is a teardown, for a running launch, relaunch or clear
	case !e.call.Stops && e.call.Class == Exclusive && (s.holder != "" || exclusiveAhead):
		return ForTurn
	case !e.call.Stops && (e.call.Class == Exclusive || e.call.Screen) && s.lifecycleAhead(e):
		return ForLifecycle
	case e.call.Screen && s.watcher != "":
		return ForSettle
	case !e.call.Stops && e.call.Screen && s.inputAhead(e):
		return ForInput
	}
	return 0
}

// lifecycleAhead reports a lifecycle call that runs, or that waits and arrived before e.
func (s *State) lifecycleAhead(e entry) bool { //nolint:gocritic // as blocked
	for _, o := range s.calls {
		if o.call.Stops && (!o.aside || o.returns) && (o.phase != Waiting || o.seq < e.seq) {
			return true
		}
	}
	return false
}

// lifecycleRuns reports a lifecycle call that runs.
func (s *State) lifecycleRuns() bool {
	for _, o := range s.calls {
		if o.call.Stops && !o.aside && o.phase != Waiting {
			return true
		}
	}
	return false
}

// passedAhead reports a waiting call, arrived before e, that a lifecycle call already passed.
func (s *State) passedAhead(e entry) bool { //nolint:gocritic // as blocked
	for _, o := range s.calls {
		if o.passed && o.phase == Waiting && o.seq < e.seq {
			return true
		}
	}
	return false
}

// inputAhead reports an input (an Exclusive call that carries a result) still on the device that arrived before e.
func (s *State) inputAhead(e entry) bool { //nolint:gocritic // as blocked
	for _, o := range s.calls {
		if o.call.Class == Exclusive && o.call.Carries && o.seq < e.seq {
			return true
		}
	}
	return false
}

func (s *State) start(at time.Time, e entry) (entry, []Effect) { //nolint:gocritic // as blocked
	e.phase = s.move(e.phase, CallStart)
	if e.call.Stops {
		for _, id := range s.waiting {
			if o := s.calls[id]; o.seq < e.seq && !o.call.Stops {
				o.passed = true
				s.calls[id] = o
			}
		}
	}
	if e.call.Class == Exclusive {
		s.holder = e.call.ID
	}
	started := Started{ID: e.call.ID}
	if e.call.Carries && s.kept != nil {
		switch {
		case !s.fresh(at):
			s.kept = nil
		case s.kept.sender == e.call.Sender:
			started.Previous, s.kept = s.kept.result, nil
		}
	}
	out := []Effect{started}
	if !e.call.Deadline.IsZero() {
		out = append(out, Watch{ID: e.call.ID, At: e.call.Deadline.Add(s.limits.Grace)})
	}
	return e, out
}

func (s *State) leave(at time.Time, id string) []Effect {
	e, ok := s.calls[id]
	if !ok || e.phase != Waiting {
		return nil // it started meanwhile (its caller hears Started) or it is gone
	}
	i := slices.Index(s.waiting, id)
	ahead := slices.ContainsFunc(s.waiting[:max(i, 0)], func(other string) bool { return s.calls[other].call.Class == Exclusive })
	waited := s.waitsFor(e, ahead)
	s.drop(id)
	return append([]Effect{Left{ID: id, For: waited}}, s.pump(at)...)
}

func (s *State) tailBegin(id string) []Effect {
	e, ok := s.calls[id]
	if !ok || e.phase == Waiting {
		return nil
	}
	var out []Effect
	if old, watching := s.calls[s.watcher]; watching && s.watcher != id {
		out = append(out, StopTail{ID: s.watcher})
		old.phase = s.move(old.phase, CallUnwatch)
		s.calls[s.watcher] = old
	}
	s.kept = nil
	e.phase = s.move(e.phase, CallWatch)
	s.calls[id] = e
	s.watcher = id
	// A call that stops the device and already waits makes this watch moot.
	if slices.ContainsFunc(s.waiting, func(w string) bool { return s.calls[w].call.Stops }) {
		out = append(out, StopTail{ID: id})
	}
	return out
}

func (s *State) tailEnd(at time.Time, id string, result *Tail) []Effect {
	if id == "" || s.watcher != id {
		return nil // a watch a newer one replaced: what it found is not the screen now
	}
	e := s.calls[id]
	e.phase = s.move(e.phase, CallUnwatch)
	s.calls[id] = e
	s.watcher = ""
	var out []Effect
	if result != nil {
		s.kept = &kept{at: at, result: result, sender: e.call.Sender}
		out = append(out, Keep{At: at.Add(s.limits.Keep)})
	}
	return append(out, s.pump(at)...)
}

func (s *State) putBack(at time.Time, sender Sender, result *Tail) []Effect {
	if result == nil || s.watcher != "" || s.kept != nil {
		return nil
	}
	s.kept = &kept{at: at, result: result, sender: sender}
	return []Effect{Keep{At: at.Add(s.limits.Keep)}}
}

// standAside takes a running lifecycle call out of the others' way.
func (s *State) standAside(at time.Time, id string) []Effect {
	e, ok := s.calls[id]
	if !ok || e.phase == Waiting || !e.call.Stops {
		return nil
	}
	e.aside, e.returns = true, false
	s.calls[id] = e
	return s.pump(at)
}

// goOn asks for the turn of a call that stands aside. The screen it finds is not the one a running watch looks at.
func (s *State) goOn(at time.Time, id string) []Effect {
	e, ok := s.calls[id]
	if !ok || !e.aside {
		return nil
	}
	e.returns = true
	s.calls[id] = e
	var out []Effect
	if s.watcher != "" {
		out = append(out, StopTail{ID: s.watcher})
	}
	s.kept = nil
	return append(out, s.pump(at)...)
}

func (s *State) finish(at time.Time, id string) []Effect {
	e, ok := s.calls[id]
	if !ok {
		return nil
	}
	var out []Effect
	if e.phase != Waiting && !e.call.Deadline.IsZero() {
		out = append(out, Unwatch{ID: id})
	}
	s.drop(id) // a call that ended without its watch's end: what the watch found is lost
	if s.wedgedBy == id {
		s.phase = s.next(lifecycle.StuckCallEnded)
		s.wedgedBy = ""
		out = append(out, Unwedged{ID: id})
		for _, other := range s.order() {
			if o := s.calls[other]; o.phase != Waiting && o.overdue {
				out = append(out, s.wedge(other)...)
				break
			}
		}
	}
	return append(out, s.pump(at)...)
}

func (s *State) overdue(id string) []Effect {
	e, ok := s.calls[id]
	if !ok || e.phase == Waiting || e.overdue {
		return nil
	}
	e.overdue = true
	s.calls[id] = e
	if s.phase != lifecycle.DeviceReachable {
		return nil // already wedged by another call: this one wedges it when that one ends
	}
	return s.wedge(id)
}

func (s *State) wedge(id string) []Effect {
	s.phase = s.next(lifecycle.CallOverdue)
	s.wedgedBy = id
	return []Effect{WedgedBy{ID: id}}
}

// next moves the device machine. The device sends only events its phase accepts (overdue wedges only a reachable device, and
// only the wedging call's end unwedges it); a pair the table refuses leaves the phase as it is and is counted in faults.
func (s *State) next(ev lifecycle.DeviceEvent) lifecycle.DeviceState {
	to, _, err := lifecycle.DeviceTransition(s.phase, ev)
	if err != nil {
		s.faults++
		return s.phase
	}
	return to
}

// drop removes a call, whatever its phase.
func (s *State) drop(id string) {
	e := s.calls[id]
	delete(s.calls, id)
	if s.perUID[e.call.Sender.UID]--; s.perUID[e.call.Sender.UID] <= 0 {
		delete(s.perUID, e.call.Sender.UID)
	}
	if s.holder == id {
		s.holder = ""
	}
	if s.watcher == id {
		s.watcher = ""
	}
	if i := slices.Index(s.waiting, id); i >= 0 {
		s.waiting = slices.Delete(s.waiting, i, i+1)
	}
}

// order is the calls' ids, sorted: the device decides the same way whatever order a map gives.
func (s *State) order() []string {
	ids := make([]string, 0, len(s.calls))
	for id := range s.calls {
		ids = append(ids, id)
	}
	slices.Sort(ids)
	return ids
}

// Idle reports a device with nothing to remember: no call, no kept result and not wedged. The actor retires it.
func (s *State) Idle() bool {
	return len(s.calls) == 0 && s.kept == nil && s.phase == lifecycle.DeviceReachable
}

// Watcher is the call whose settle watch runs, "" for none.
func (s *State) Watcher() string { return s.watcher }

// View is a device as a status read sees it.
type View struct {
	Phase    string   `json:"phase"`
	WedgedBy string   `json:"wedged_by,omitempty"`
	Holder   string   `json:"holder,omitempty"`
	Watcher  string   `json:"watcher,omitempty"`
	Running  []string `json:"running"`
	Waiting  []string `json:"waiting"`
	Kept     bool     `json:"kept"`
}

// View is the device now.
func (s *State) View() View {
	v := View{Phase: s.phase.String(), WedgedBy: s.wedgedBy, Holder: s.holder, Watcher: s.watcher, Kept: s.kept != nil,
		Waiting: slices.Clone(s.waiting), Running: []string{}}
	if v.Waiting == nil {
		v.Waiting = []string{}
	}
	for _, id := range s.order() {
		if s.calls[id].phase != Waiting {
			v.Running = append(v.Running, id)
		}
	}
	return v
}
