package device

import (
	"encoding/json"
	"fmt"
	"maps"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/domain/lifecycle"
)

var (
	t0     = time.Date(2026, 12, 1, 0, 0, 0, 0, time.UTC)
	limits = Limits{Queue: 16, PerUID: 6, Keep: 2 * time.Minute, Grace: 5 * time.Second}
	alice  = Sender{UID: 1000, Account: "alice"}
	bob    = Sender{UID: 1001, Account: "bob"}
)

func tap(id string, by Sender) Call {
	return Call{ID: id, Sender: by, Class: Exclusive, Screen: true, Carries: true}
}

func look(id string, by Sender) Call {
	return Call{ID: id, Sender: by, Class: Shared, Screen: true, Carries: true}
}

func host(id string, by Sender) Call { return Call{ID: id, Sender: by, Class: Shared} }

func started(effects []Effect, id string) *Started {
	for _, e := range effects {
		if s, ok := e.(Started); ok && s.ID == id {
			return &s
		}
	}
	return nil
}

// previous is what the call started with; it fails the test when the call did not start.
func previous(t *testing.T, effects []Effect, id string) *Tail {
	t.Helper()
	p := started(effects, id)
	if p == nil {
		t.Fatalf("%s did not start: %v", id, effects)
		return nil
	}
	return p.Previous
}

func has[E Effect](effects []Effect, want E) bool {
	for _, e := range effects {
		if got, ok := e.(E); ok && fmt.Sprint(got) == fmt.Sprint(want) {
			return true
		}
	}
	return false
}

func TestExclusiveCallsRunOneAtATimeInArrivalOrder(t *testing.T) {
	s := New(limits)
	if started(s.On(t0, Admit{tap("a", alice)}), "a") == nil {
		t.Fatal("the first call did not start")
	}
	if started(s.On(t0, Admit{tap("b", alice)}), "b") != nil {
		t.Fatal("a second exclusive call ran beside the first")
	}
	if started(s.On(t0, Admit{tap("c", bob)}), "c") != nil {
		t.Fatal("a third ran")
	}
	if started(s.On(t0, Admit{host("h", bob)}), "h") == nil {
		t.Fatal("a shared call that does not touch the screen waited for the turn")
	}
	effects := s.On(t0, Finish{ID: "a"})
	if started(effects, "b") == nil || started(effects, "c") != nil {
		t.Fatalf("the turn did not pass to the next in line: %v", effects)
	}
}

func TestAWaiterThatLeavesFreesItsPlaceAndSaysWhatItWaitedFor(t *testing.T) {
	s := New(Limits{Queue: 3, PerUID: 6, Keep: time.Minute})
	s.On(t0, Admit{tap("a", alice)})
	s.On(t0, Admit{tap("b", alice)})
	if !has(s.On(t0, Leave{ID: "b"}), Left{ID: "b", For: ForTurn}) {
		t.Fatal("a caller that waited for its turn is not told so")
	}
	s.On(t0, TailBegin{ID: "a"})
	s.On(t0, Admit{look("l", alice)})
	if !has(s.On(t0, Leave{ID: "l"}), Left{ID: "l", For: ForSettle}) {
		t.Fatal("a caller that waited for the settle is not told so")
	}
	for _, id := range []string{"x", "y"} {
		if has(s.On(t0, Admit{host(id, alice)}), Refused{ID: id, Reason: QueueFull}) {
			t.Fatalf("%s: the places the leavers held were not freed", id)
		}
	}
	if !has(s.On(t0, Admit{host("z", alice)}), Refused{ID: "z", Reason: QueueFull}) {
		t.Fatal("a full device admitted a call")
	}
	if s.On(t0, Leave{ID: "x"}) != nil {
		t.Fatal("a running call was told it left")
	}
}

func TestQueueAndShareBounds(t *testing.T) {
	s := New(Limits{Queue: 4, PerUID: 2, Keep: time.Minute})
	s.On(t0, Admit{host("a1", alice)})
	s.On(t0, Admit{host("a2", alice)})
	if !has(s.On(t0, Admit{host("a3", alice)}), Refused{ID: "a3", Reason: QueueFull}) {
		t.Fatal("one account held more than its share")
	}
	s.On(t0, Admit{host("b1", bob)})
	s.On(t0, Admit{host("b2", bob)})
	if !has(s.On(t0, Admit{host("c1", Sender{UID: 7})}), Refused{ID: "c1", Reason: QueueFull}) {
		t.Fatal("the device held more than its queue")
	}
	if !has(s.On(t0, Admit{host("b1", bob)}), Refused{ID: "b1", Reason: QueueFull}) {
		t.Fatal("a call id was admitted twice")
	}
}

func TestAScreenCallWaitsForTheSettleAndCarriesItsResultOnce(t *testing.T) {
	s := New(limits)
	s.On(t0, Admit{tap("a", alice)})
	s.On(t0, TailBegin{ID: "a"})
	if started(s.On(t0, Admit{look("l", alice)}), "l") != nil {
		t.Fatal("a look ran on a moving screen")
	}
	if started(s.On(t0, Admit{host("h", alice)}), "h") == nil {
		t.Fatal("a call that never touches the screen waited for the settle")
	}
	result := &Tail{JSON: json.RawMessage(`{"settled":true}`)}
	at := t0.Add(time.Second)
	if effects := s.On(at, TailEnd{ID: "a", Result: result}); started(effects, "l") != nil || !has(effects, Keep{At: at.Add(limits.Keep)}) {
		t.Fatalf("the look ran before the tap ended: %v", effects)
	}
	effects := s.On(at, Finish{ID: "a"})
	got := started(effects, "l")
	if got == nil || got.Previous != result {
		t.Fatalf("the look did not start with the result: %v", effects)
	}
	if p := started(s.On(at, Admit{look("l2", alice)}), "l2"); p == nil || p.Previous != nil {
		t.Fatal("a result was carried twice")
	}
}

func TestAResultGoesOnlyToItsSenderAndExpires(t *testing.T) {
	s := New(limits)
	s.On(t0, Admit{tap("a", alice)})
	s.On(t0, TailBegin{ID: "a"})
	s.On(t0, TailEnd{ID: "a", Result: &Tail{}})
	s.On(t0, Finish{ID: "a"})
	if previous(t, s.On(t0, Admit{look("b", bob)}), "b") != nil {
		t.Fatal("bob carried alice's result")
	}
	delegated := Sender{UID: alice.UID, Account: "someone-else"}
	if previous(t, s.On(t0, Admit{look("d", delegated)}), "d") != nil {
		t.Fatal("a call for another account with the same uid carried the result")
	}
	if previous(t, s.On(t0.Add(limits.Keep+time.Second), Admit{look("late", alice)}), "late") != nil {
		t.Fatal("a stale result was carried")
	}
	if s.kept != nil {
		t.Fatal("a stale result was kept")
	}
	s.On(t0, PutBack{Sender: alice, Result: &Tail{}})
	s.On(t0.Add(time.Minute), Expire{})
	if s.kept == nil {
		t.Fatal("expired early")
	}
	s.On(t0.Add(limits.Keep), Expire{})
	if s.kept != nil {
		t.Fatal("did not expire")
	}
}

func TestANewWatchEndsTheOldOneAndTheOldResultIsDropped(t *testing.T) {
	s := New(limits)
	s.On(t0, Admit{host("a", alice)}) // two calls may leave watches only if they run together: shared input verbs
	s.On(t0, Admit{host("b", alice)})
	s.On(t0, TailBegin{ID: "a"})
	if !has(s.On(t0, TailBegin{ID: "b"}), StopTail{ID: "a"}) {
		t.Fatal("the old watch still runs")
	}
	if s.On(t0, TailEnd{ID: "a", Result: &Tail{Line: "old"}}) != nil || s.kept != nil || s.watcher == "" {
		t.Fatal("the old watch's result was kept over the new input")
	}
}

// A tap by label that answers to its own conditions does not wait for the rest of its sender's last input to settle: it ends
// that watch when it arrives, and starts once the watch has ended.
func TestAnOvertakingInputEndsItsSendersWatch(t *testing.T) {
	s := New(limits)
	s.On(t0, Admit{tap("a", alice)})
	s.On(t0, TailBegin{ID: "a"})
	next := tap("b", alice)
	next.Overtakes = true
	effects := s.On(t0, Admit{next})
	if !has(effects, StopTail{ID: "a"}) || started(effects, "b") != nil {
		t.Fatalf("the watch was not ended, or b ran beside it: %v", effects)
	}
	s.On(t0, TailEnd{ID: "a"})
	if started(s.On(t0, Finish{ID: "a"}), "b") == nil {
		t.Fatal("b did not start once the watch ended")
	}
}

// Another sender's watch is not this input's to end: it waits, as any screen call does.
func TestAnOvertakingInputWaitsForAnotherSendersWatch(t *testing.T) {
	s := New(limits)
	s.On(t0, Admit{tap("a", bob)})
	s.On(t0, TailBegin{ID: "a"})
	next := tap("b", alice)
	next.Overtakes = true
	if effects := s.On(t0, Admit{next}); has(effects, StopTail{ID: "a"}) || started(effects, "b") != nil {
		t.Fatalf("alice's input ended bob's watch or ran beside it: %v", effects)
	}
	s.On(t0, TailEnd{ID: "a", Result: &Tail{Line: "bob's"}})
	if started(s.On(t0, Finish{ID: "a"}), "b") == nil {
		t.Fatal("b did not start after bob's watch")
	}
}

func TestACallThatStopsTheDeviceEndsTheWatchAndDropsTheResult(t *testing.T) {
	s := New(limits)
	s.On(t0, Admit{tap("a", alice)})
	s.On(t0, TailBegin{ID: "a"})
	down := Call{ID: "down", Sender: alice, Class: Exclusive, Screen: true, Stops: true, Ends: true}
	effects := s.On(t0, Admit{down})
	if !has(effects, StopTail{ID: "a"}) || started(effects, "down") != nil {
		t.Fatalf("%v", effects)
	}
	s.On(t0, TailEnd{ID: "a"})
	if started(s.On(t0, Finish{ID: "a"}), "down") == nil {
		t.Fatal("down never ran")
	}
	s.On(t0, Finish{ID: "down"})
	s.On(t0, PutBack{Sender: alice, Result: &Tail{}})
	refused := Call{ID: "r", Sender: alice, Class: Shared, Stops: true}
	s.On(t0, Admit{refused})
	if s.kept != nil {
		t.Fatal("a stopping call left the result")
	}
}

func TestAnOverdueCallWedgesTheDeviceUntilItEnds(t *testing.T) {
	s := New(limits)
	c := tap("a", alice)
	c.Deadline = t0.Add(time.Minute)
	if !has(s.On(t0, Admit{c}), Watch{ID: "a", At: t0.Add(time.Minute + limits.Grace)}) {
		t.Fatal("no watchdog")
	}
	s.On(t0, Admit{Call{ID: "b", Sender: bob, Class: Shared, Deadline: t0.Add(time.Second)}})
	if !has(s.On(t0, Overdue{ID: "a"}), WedgedBy{ID: "a"}) || s.phase != lifecycle.DeviceWedged {
		t.Fatal("not wedged")
	}
	if !has(s.On(t0, Admit{host("x", bob)}), Refused{ID: "x", Reason: Wedged}) {
		t.Fatal("a wedged device admitted a call")
	}
	if s.On(t0, Overdue{ID: "b"}) != nil {
		t.Fatal("a second overdue call re-wedged")
	}
	effects := s.On(t0, Finish{ID: "a"})
	if !has(effects, Unwatch{ID: "a"}) || !has(effects, Unwedged{ID: "a"}) || !has(effects, WedgedBy{ID: "b"}) {
		t.Fatalf("the other overdue call did not take the wedge: %v", effects)
	}
	s.On(t0, Finish{ID: "b"})
	if s.phase != lifecycle.DeviceReachable || !s.Idle() {
		t.Fatalf("%+v", s.View())
	}
	if s.On(t0, Overdue{ID: "b"}) != nil {
		t.Fatal("a late watchdog wedged an idle device")
	}
}

func TestRecoveredKeepsTheRunningCallsPlacesAndTheScreenBlocked(t *testing.T) {
	c := tap("a", alice)
	c.Deadline = t0.Add(time.Minute)
	s, effects := Recovered(t0, limits, []Call{c, host("h", bob), c}, "a")
	if !has(effects, Watch{ID: "a", At: t0.Add(time.Minute + limits.Grace)}) || s.phase != lifecycle.DeviceReachable {
		t.Fatalf("%v", effects)
	}
	if started(s.On(t0, Admit{tap("b", alice)}), "b") != nil || started(s.On(t0, Admit{look("l", bob)}), "l") != nil {
		t.Fatal("a recovered device let a call past the running input or its watch")
	}
	s.On(t0, TailEnd{ID: "a"})
	if effects := s.On(t0, Finish{ID: "a"}); started(effects, "b") == nil {
		t.Fatalf("%v", effects)
	}
}

func TestViewSaysWhatRunsAndWaits(t *testing.T) {
	s := New(limits)
	s.On(t0, Admit{tap("a", alice)})
	s.On(t0, Admit{tap("b", alice)})
	s.On(t0, TailBegin{ID: "a"})
	v := s.View()
	if v.Phase != "reachable" || v.Holder != "a" || !slices.Equal(v.Running, []string{"a"}) || !slices.Equal(v.Waiting, []string{"b"}) ||
		v.Watcher != "a" || v.Kept {
		t.Fatalf("%+v", v)
	}
}

// --- deterministic simulation: every interleaving of a few calls ---

type script struct {
	call    Call
	tail    bool // leaves a settle watch that finds a result
	leaves  bool // its caller may give up while it waits
	overdue bool // its watchdog may fire while it runs
	putBack bool // it takes a result it cannot carry
	aside   bool // it stands aside once and comes back
}

type pos uint8

const (
	unadmitted pos = iota
	waiting
	running
	tailing
	ending
	aside
	returning
	done
)

type sim struct {
	s        *State
	pos      map[string]pos
	answered map[string]int
	carried  map[*Tail]string
	took     map[string]*Tail
	admitted []string // exclusive calls in admission order
	ran      []string // exclusive calls in start order
	fired    map[string]bool
	stopped  map[string]bool // watchers told to stop
	order    map[string]int  // arrival order, as the callers see it
	aside    map[string]bool // calls that stood aside once
	passes   map[string]int  // how often a lifecycle call started while the call waited behind it
	now      time.Time
	trace    []string
	crashed  bool
}

func (m *sim) clone() *sim {
	c := *m
	st := *m.s
	st.calls = maps.Clone(m.s.calls)
	st.perUID = maps.Clone(m.s.perUID)
	st.waiting = slices.Clone(m.s.waiting)
	if m.s.kept != nil {
		k := *m.s.kept
		st.kept = &k
	}
	c.s = &st
	c.pos = maps.Clone(m.pos)
	c.answered = maps.Clone(m.answered)
	c.carried = maps.Clone(m.carried)
	c.took = maps.Clone(m.took)
	c.admitted = slices.Clone(m.admitted)
	c.ran = slices.Clone(m.ran)
	c.fired = maps.Clone(m.fired)
	c.stopped = maps.Clone(m.stopped)
	c.order = maps.Clone(m.order)
	c.passes = maps.Clone(m.passes)
	c.aside = maps.Clone(m.aside)
	c.trace = slices.Clone(m.trace)
	return &c
}

type step struct {
	ev    Event
	label string
	skip  time.Duration
	crash bool // the loop crashes and the supervisor rebuilds the device (Recovered)
}

func (m *sim) enabled(scripts []script) []step {
	var out []step
	for _, sc := range scripts {
		id := sc.call.ID
		switch m.pos[id] {
		case unadmitted:
			out = append(out, step{ev: Admit{sc.call}, label: "admit " + id})
		case waiting:
			if sc.leaves {
				out = append(out, step{ev: Leave{ID: id}, label: "leave " + id})
			}
		case running:
			if sc.tail {
				out = append(out, step{ev: TailBegin{ID: id}, label: "tail " + id})
			} else {
				out = append(out, step{ev: Finish{ID: id}, label: "finish " + id})
			}
			if sc.aside && !m.aside[id] {
				out = append(out, step{ev: Aside{ID: id}, label: "aside " + id})
			}
		case aside:
			out = append(out, step{ev: Return{ID: id}, label: "return " + id}, step{ev: Finish{ID: id}, label: "give up " + id})
		case returning:
			out = append(out, step{ev: Finish{ID: id}, label: "give up " + id})
		case tailing:
			out = append(out, step{ev: TailEnd{ID: id, Result: &Tail{Line: id}}, label: "tail-end " + id})
		case ending:
			out = append(out, step{ev: Finish{ID: id}, label: "finish " + id})
		case done:
		}
		if sc.overdue && !m.fired[id] && (m.pos[id] == running || m.pos[id] == tailing || m.pos[id] == ending) {
			out = append(out, step{ev: Overdue{ID: id}, label: "overdue " + id})
		}
		if sc.putBack && m.took[id] != nil {
			out = append(out, step{ev: PutBack{Sender: sc.call.Sender, Result: m.took[id]}, label: "put-back " + id})
		}
	}
	if m.s.kept != nil {
		out = append(out, step{ev: Expire{}, label: "expire", skip: 3 * time.Minute})
	}
	if !m.crashed && len(m.s.calls) > 0 {
		out = append(out, step{crash: true, label: "crash"})
	}
	return out
}

// crash is the supervisor's rebuild: waiters hear "restarted" (done, nothing sent), running calls keep their places.
func (m *sim) crash() {
	m.crashed = true
	var running []Call
	for _, id := range m.s.order() {
		e := m.s.calls[id]
		if e.phase == Waiting {
			m.answered[id]++
			m.pos[id] = done
			m.admitted = slices.DeleteFunc(m.admitted, func(x string) bool { return x == id })
			continue
		}
		running = append(running, e.call)
		if m.pos[id] == aside || m.pos[id] == returning { // a rebuilt device has it running; it is cancelled
			m.pos[id] = ending
		}
	}
	m.s, _ = Recovered(m.now, m.s.limits, running, m.s.watcher)
}

func (m *sim) apply(t *testing.T, scripts map[string]script, st step) {
	m.now = m.now.Add(time.Second + st.skip)
	m.trace = append(m.trace, st.label)
	if st.crash {
		m.crash()
		m.check(t, scripts)
		return
	}
	switch ev := st.ev.(type) {
	case Admit:
		m.pos[ev.Call.ID] = waiting
		m.order[ev.Call.ID] = len(m.order) + 1
		if ev.Call.Class == Exclusive && !ev.Call.Stops { // a lifecycle call may pass queued inputs
			m.admitted = append(m.admitted, ev.Call.ID)
		}
	case TailBegin:
		m.pos[ev.ID] = tailing
	case TailEnd:
		m.pos[ev.ID] = ending
	case Finish:
		m.pos[ev.ID] = done
	case Overdue:
		m.fired[ev.ID] = true
	case PutBack:
		for id, r := range m.took {
			if r == ev.Result {
				delete(m.took, id) // put back once
			}
		}
	case Aside:
		m.pos[ev.ID], m.aside[ev.ID] = aside, true
	case Return:
		m.pos[ev.ID] = returning
	case Leave, Expire:
	}
	ran := map[string]bool{} // what ran before this event, and what started earlier in it
	for id, e := range m.s.calls {
		ran[id] = e.phase != Waiting && !e.aside
	}
	for _, eff := range m.s.On(m.now, st.ev) {
		switch eff := eff.(type) {
		case Started:
			ran[eff.ID] = true
			sc := scripts[eff.ID]
			m.answered[eff.ID]++
			m.pos[eff.ID] = running
			if sc.call.Screen && m.s.watcher != "" {
				m.fail(t, "screen call %s started while a watch ran", eff.ID)
			}
			// Observable properties, whatever the arrival order: no input or screen read starts beside a running lifecycle
			// call; no lifecycle call starts beside a running input; a read starts after every input admitted before it ended.
			for id, o := range m.s.calls {
				if o.aside && !o.returns {
					continue // it is in nobody's way
				}
				if id != eff.ID && !ran[id] { // o waits
					if !sc.call.Stops && (sc.call.Class == Exclusive || sc.call.Screen) && o.call.Stops && m.order[id] < m.order[eff.ID] {
						m.fail(t, "%s started ahead of the lifecycle call %s that arrived first", eff.ID, id)
					}
					if sc.call.Stops && !o.call.Stops && m.order[id] < m.order[eff.ID] {
						if m.passes[id]++; m.passes[id] > 1 {
							m.fail(t, "the lifecycle call %s passed %s, which one had passed already", eff.ID, id)
						}
					}
				}
				if id != eff.ID && ran[id] && sc.call.Stops && !sc.call.Ends && o.call.Stops {
					m.fail(t, "the lifecycle call %s started beside the running lifecycle call %s", eff.ID, id)
				}
				if id == eff.ID || !ran[id] {
					if id != eff.ID && !sc.call.Stops && sc.call.Screen && o.call.Class == Exclusive && o.call.Carries && m.order[id] < m.order[eff.ID] {
						m.fail(t, "the read %s started before the input %s admitted ahead of it", eff.ID, id)
					}
					continue
				}
				if !sc.call.Stops && (sc.call.Class == Exclusive || sc.call.Screen) && o.call.Stops {
					m.fail(t, "%s started beside the running lifecycle call %s", eff.ID, id)
				}
				if sc.call.Stops && o.call.Class == Exclusive && o.call.Carries {
					m.fail(t, "the lifecycle call %s started beside the running input %s", eff.ID, id)
				}
				if !sc.call.Stops && sc.call.Screen && o.call.Class == Exclusive && o.call.Carries && m.order[id] < m.order[eff.ID] {
					m.fail(t, "the read %s started beside the input %s admitted ahead of it", eff.ID, id)
				}
			}
			if sc.call.Class == Exclusive && !sc.call.Stops {
				m.ran = append(m.ran, eff.ID)
			}
			if eff.Previous != nil {
				if owner := m.carried[eff.Previous]; owner != "" {
					m.fail(t, "%s carried a result %s already carried", eff.ID, owner)
				}
				if scripts[eff.Previous.Line].call.Sender != sc.call.Sender {
					m.fail(t, "%s carried %s's result", eff.ID, eff.Previous.Line)
				}
				m.carried[eff.Previous] = eff.ID
				if sc.putBack {
					m.took[eff.ID] = eff.Previous
					delete(m.carried, eff.Previous)
				}
			}
		case Resumed:
			ran[eff.ID] = true
			m.pos[eff.ID] = running
			for id, o := range m.s.calls {
				if id != eff.ID && ran[id] && !o.aside && (o.call.Stops || o.call.Class == Exclusive && o.call.Carries) {
					m.fail(t, "%s went on beside %s", eff.ID, id)
				}
			}
		case Refused:
			m.answered[eff.ID]++
			m.pos[eff.ID] = done
			m.admitted = slices.DeleteFunc(m.admitted, func(id string) bool { return id == eff.ID })
		case Left:
			m.answered[eff.ID]++
			m.pos[eff.ID] = done
			m.admitted = slices.DeleteFunc(m.admitted, func(id string) bool { return id == eff.ID })
		case StopTail:
			m.stopped[eff.ID] = true
		case Watch, Unwatch, Keep, WedgedBy, Unwedged:
		}
	}
	m.check(t, scripts)
}

func (m *sim) fail(t *testing.T, format string, args ...any) {
	t.Helper()
	t.Fatalf("%s\n  trace: %s", fmt.Sprintf(format, args...), strings.Join(m.trace, " → "))
}

// check holds the invariants the old scheduler lock and tails mutex kept, after every event.
func (m *sim) check(t *testing.T, scripts map[string]script) {
	t.Helper()
	s := m.s
	if s.faults != 0 {
		m.fail(t, "a table refused %d transitions", s.faults)
	}
	for id, e := range s.calls {
		want := map[pos]CallPhase{unadmitted: 0, waiting: Waiting, running: Running, tailing: Watching, ending: Running, aside: Running, returning: Running, done: 0}[m.pos[id]]
		if e.phase != want {
			m.fail(t, "%s is %s on the device and at %d in its script", id, e.phase, m.pos[id])
		}
	}
	for _, id := range s.waiting {
		if scripts[id].call.Stops && s.watcher != "" && !m.stopped[s.watcher] {
			m.fail(t, "%s waits to stop the device while %s's watch runs on", id, s.watcher)
		}
	}
	exclusive := 0
	perUID := map[uint32]int{}
	for id, e := range s.calls {
		perUID[e.call.Sender.UID]++
		if e.phase != Waiting && e.call.Class == Exclusive {
			exclusive++
			if s.holder != id {
				m.fail(t, "running exclusive %s is not the holder %q", id, s.holder)
			}
		}
		if (e.phase == Waiting) != slices.Contains(s.waiting, id) {
			m.fail(t, "%s neither runs nor waits", id)
		}
	}
	if exclusive > 1 || exclusive == 0 && s.holder != "" {
		m.fail(t, "%d exclusive calls run, holder %q", exclusive, s.holder)
	}
	if !maps.Equal(perUID, s.perUID) || len(s.calls) > s.limits.Queue {
		m.fail(t, "counts %v vs %v", perUID, s.perUID)
	}
	if s.kept != nil && s.watcher != "" {
		m.fail(t, "a result is kept while a watch runs")
	}
	if (s.phase == lifecycle.DeviceWedged) != (s.wedgedBy != "") {
		m.fail(t, "phase %s wedged by %q", s.phase, s.wedgedBy)
	}
	if s.wedgedBy != "" && (!s.calls[s.wedgedBy].overdue) {
		m.fail(t, "wedged by %s, which is not an overdue call", s.wedgedBy)
	}
	if !slices.Equal(m.ran, m.admitted[:min(len(m.ran), len(m.admitted))]) {
		m.fail(t, "exclusive calls ran %v, out of arrival order %v", m.ran, m.admitted)
	}
	// Nothing that can start waits: the decision is a fixed point.
	for id, e := range s.calls {
		if (e.returns && !s.blocked(e, false)) || e.returns != (m.pos[id] == returning) || e.aside != (m.pos[id] == aside || m.pos[id] == returning) {
			m.fail(t, "%s at %d stands aside %v, returns %v", id, m.pos[id], e.aside, e.returns)
		}
	}
	ahead := false
	for _, id := range s.waiting {
		e := s.calls[id]
		if !s.blocked(e, ahead) {
			m.fail(t, "%s waits for nothing", id)
		}
		ahead = ahead || e.call.Class == Exclusive
	}
}

// key is the simulation's state without its history or clock: two paths that reach the same key behave the same from there on.
func (m *sim) key() string {
	s := m.s
	var b strings.Builder
	fmt.Fprintf(&b, "%+v|%v|%v|%s|%s|%v|%v|%v|%v", s.View(), m.pos, m.answered, s.holder, s.wedgedBy, m.ran, m.admitted, m.fired, len(m.took))
	for _, id := range s.order() {
		fmt.Fprintf(&b, "|%s:%v:%v:%v", id, s.calls[id].phase, s.calls[id].overdue, m.aside[id])
	}
	fmt.Fprintf(&b, "|watcher:%s|stopped:%v|crashed:%v", s.watcher, m.stopped, m.crashed)
	if s.kept != nil {
		fmt.Fprintf(&b, "|kept:%s:%s", s.kept.result.Line, s.kept.sender.Account)
	}
	for r, by := range m.carried {
		fmt.Fprintf(&b, "|carried:%s:%s", r.Line, by)
	}
	return b.String()
}

func explore(t *testing.T, scripts []script) int {
	t.Helper()
	byID := map[string]script{}
	for _, sc := range scripts {
		byID[sc.call.ID] = sc
	}
	seen := map[string]bool{}
	var walk func(m *sim)
	walk = func(m *sim) {
		key := m.key()
		if seen[key] {
			return // the same device and callers by another order: every edge out of it is checked once
		}
		seen[key] = true
		next := m.enabled(scripts)
		if len(next) == 0 {
			for _, sc := range scripts {
				if m.pos[sc.call.ID] != done || m.answered[sc.call.ID] != 1 {
					m.fail(t, "%s stuck at %d with %d answers", sc.call.ID, m.pos[sc.call.ID], m.answered[sc.call.ID])
				}
			}
			if len(m.s.calls) != 0 || m.s.watcher != "" || m.s.phase != lifecycle.DeviceReachable {
				m.fail(t, "the device did not come back idle: %+v", m.s.View())
			}
			return
		}
		for _, st := range next {
			branch := m.clone()
			branch.apply(t, byID, st)
			walk(branch)
		}
	}
	walk(&sim{s: New(limits), pos: map[string]pos{}, answered: map[string]int{}, carried: map[*Tail]string{}, took: map[string]*Tail{},
		fired: map[string]bool{}, stopped: map[string]bool{}, order: map[string]int{}, passes: map[string]int{}, aside: map[string]bool{}, now: t0})
	return len(seen)
}

func TestEveryInterleavingOfTwoInputsAndALook(t *testing.T) {
	n := explore(t, []script{
		{call: tap("tap1", alice), tail: true, overdue: true},
		{call: tap("tap2", alice), tail: true, leaves: true},
		{call: look("look", alice), leaves: true, putBack: true},
	})
	t.Logf("%d states", n)
}

func TestEveryInterleavingOfTwoAccountsAndAStop(t *testing.T) {
	down := Call{ID: "down", Sender: bob, Class: Exclusive, Screen: true, Stops: true, Ends: true}
	n := explore(t, []script{
		{call: tap("tap", alice), tail: true, overdue: true},
		{call: look("look", bob), leaves: true},
		{call: down, leaves: true},
		{call: host("host", bob), overdue: true},
	})
	t.Logf("%d states", n)
}

func TestEveryInterleavingOfThreeInputs(t *testing.T) {
	n := explore(t, []script{
		{call: tap("a", alice), tail: true},
		{call: tap("b", bob), tail: true, leaves: true},
		{call: tap("c", alice), tail: true, overdue: true},
	})
	t.Logf("%d states", n)
}

// A watch the holder does not own (a shared call's) blocks a screen input while a later input that never reads the screen
// waits: the later one still does not pass the earlier one.
func TestEveryInterleavingOfASharedWatchAndTwoInputs(t *testing.T) {
	blind := Call{ID: "blind", Sender: bob, Class: Exclusive}
	n := explore(t, []script{
		{call: Call{ID: "shared", Sender: alice, Class: Shared}, tail: true},
		{call: tap("screen", alice), leaves: true},
		{call: blind},
	})
	t.Logf("%d states", n)
}

// A call already past its watchdog when the loop is rebuilt wedges the rebuilt device at once: nothing is admitted beside it.
func TestARecoveredDeviceKeepsItsWedge(t *testing.T) {
	c := tap("stuck", alice)
	c.Deadline = t0.Add(-time.Minute)
	s, effects := Recovered(t0, limits, []Call{c}, "")
	if !has(effects, WedgedBy{ID: "stuck"}) || has(effects, Watch{ID: "stuck", At: c.Deadline.Add(limits.Grace)}) {
		t.Fatalf("%v", effects)
	}
	if !has(s.On(t0, Admit{host("h", bob)}), Refused{ID: "h", Reason: Wedged}) {
		t.Fatal("a rebuilt device admitted a call beside an overdue one")
	}
	s.On(t0, Finish{ID: "stuck"})
	if !s.Idle() {
		t.Fatalf("%+v", s.View())
	}
}

func TestAnInputWaitsForALaunchThatArrivedBeforeIt(t *testing.T) {
	s := New(limits)
	up := Call{ID: "up", Sender: alice, Class: Shared, Screen: true, Stops: true}
	s.On(t0, Admit{up})
	if started(s.On(t0, Admit{tap("tap", alice)}), "tap") != nil || started(s.On(t0, Admit{look("look", alice)}), "look") != nil {
		t.Fatal("an input or a read raced the launch")
	}
	if started(s.On(t0, Admit{host("status", alice)}), "status") == nil {
		t.Fatal("a read that never touches the screen waited for the launch")
	}
	down := Call{ID: "down", Sender: alice, Class: Exclusive, Screen: true, Stops: true, Ends: true}
	if started(s.On(t0, Admit{down}), "down") == nil {
		t.Fatal("down waited for the launch or for the tap queued behind it")
	}
	if effects := s.On(t0, Finish{ID: "up"}); started(effects, "tap") != nil || started(effects, "look") != nil {
		t.Fatalf("an input ran beside the teardown: %v", effects)
	}
	effects := s.On(t0, Finish{ID: "down"})
	if started(effects, "tap") == nil || started(effects, "look") != nil {
		t.Fatalf("the teardown's end did not let the tap run, or let the look read beside it: %v", effects)
	}
	if effects := s.On(t0, Finish{ID: "tap"}); started(effects, "look") == nil {
		t.Fatalf("%v", effects)
	}
}

// A relaunch waits for the input that runs (a tap is never cut in half), but not for the inputs queued behind it; they wait for
// the relaunch.
func TestARelaunchWaitsForTheRunningInputOnly(t *testing.T) {
	s := New(limits)
	s.On(t0, Admit{tap("t0", alice)})
	s.On(t0, Admit{tap("t1", alice)})
	relaunch := Call{ID: "relaunch", Sender: alice, Class: Shared, Screen: true, Stops: true}
	if started(s.On(t0, Admit{relaunch}), "relaunch") != nil {
		t.Fatal("the relaunch cut a running tap in half")
	}
	effects := s.On(t0, Finish{ID: "t0"})
	if started(effects, "relaunch") == nil || started(effects, "t1") != nil {
		t.Fatalf("%v", effects)
	}
	if effects := s.On(t0, Finish{ID: "relaunch"}); started(effects, "t1") == nil {
		t.Fatalf("%v", effects)
	}
}

func TestEveryInterleavingOfInputsAroundARelaunchAndADown(t *testing.T) {
	relaunch := Call{ID: "relaunch", Sender: alice, Class: Shared, Screen: true, Stops: true}
	down := Call{ID: "down", Sender: bob, Class: Exclusive, Screen: true, Stops: true, Ends: true}
	n := explore(t, []script{
		{call: tap("tap", alice), tail: true, overdue: true},
		{call: relaunch},
		{call: look("look", alice), leaves: true},
		{call: down, leaves: true},
		{call: tap("tap2", bob), leaves: true},
	})
	t.Logf("%d states", n)
}

// A launch that stands aside and comes back never goes on beside an input or another lifecycle call, whatever the order.
func TestEveryInterleavingOfALaunchThatStandsAside(t *testing.T) {
	up := Call{ID: "up", Sender: alice, Class: Shared, Screen: true, Stops: true}
	relaunch := Call{ID: "relaunch", Sender: bob, Class: Shared, Screen: true, Stops: true}
	second := Call{ID: "second", Sender: bob, Class: Shared, Screen: true, Stops: true}
	down := Call{ID: "down", Sender: alice, Class: Exclusive, Screen: true, Stops: true, Ends: true}
	n := explore(t, []script{
		{call: up, aside: true, overdue: true},
		{call: relaunch, leaves: true},
		{call: tap("tap", bob), tail: true},
		{call: look("look", alice), leaves: true},
	})
	n += explore(t, []script{{call: up, aside: true}, {call: second, aside: true}, {call: down, leaves: true}, {call: tap("tap", bob)}})
	t.Logf("%d states", n)
}

// A down never waits for the launch it is there to stop.
func TestADownDoesNotWaitForALaunch(t *testing.T) {
	s := New(limits)
	s.On(t0, Admit{Call{ID: "up", Sender: alice, Class: Shared, Screen: true, Stops: true}})
	if started(s.On(t0, Admit{Call{ID: "down", Sender: alice, Class: Exclusive, Screen: true, Stops: true, Ends: true}}), "down") == nil {
		t.Fatal("down waited for the launch")
	}
}

// A launch that only waits in line for the machine (`up --queue`) keeps nobody from the phone that runs under the same name: MEASURED
// 12-30, a look there hung for as long as the launch waited, and so did the look of Frostline's own first start, which then never ended.
func TestALaunchThatStandsAsideHoldsNobodyUp(t *testing.T) {
	s := New(limits)
	up := Call{ID: "up", Sender: alice, Class: Shared, Screen: true, Stops: true}
	s.On(t0, Admit{up})
	if started(s.On(t0, Admit{look("before", alice)}), "before") != nil {
		t.Fatal("a look raced the launch")
	}
	if effects := s.On(t0, Aside{ID: "up"}); started(effects, "before") == nil {
		t.Fatalf("the look that waited still does: %v", effects)
	}
	relaunch := Call{ID: "relaunch", Sender: alice, Class: Shared, Screen: true, Stops: true}
	if started(s.On(t0, Admit{tap("tap", alice)}), "tap") == nil {
		t.Fatal("a tap waits for the launch in line")
	}
	s.On(t0, Finish{ID: "tap"})
	if started(s.On(t0, Admit{relaunch}), "relaunch") == nil {
		t.Fatal("a relaunch waits for the launch in line")
	}
	s.On(t0, Finish{ID: "before"})
	if effects := s.On(t0, Return{ID: "up"}); has(effects, Resumed{ID: "up"}) {
		t.Fatal("the launch goes on beside a relaunch that is half way")
	}
	if started(s.On(t0, Admit{look("after", alice)}), "after") != nil {
		t.Fatal("a look raced the launch that goes on")
	}
	if effects := s.On(t0, Finish{ID: "relaunch"}); !has(effects, Resumed{ID: "up"}) || started(effects, "after") != nil {
		t.Fatalf("the relaunch's end did not let the launch go on, alone: %v", effects)
	}
	if effects := s.On(t0, Finish{ID: "up"}); started(effects, "after") == nil || s.faults != 0 {
		t.Fatalf("%v, %d faults", effects, s.faults)
	}
}

// A look that arrives while a tap runs sees the tap's whole effect: it waits for the tap's answer and its settle.
func TestALookWaitsForTheInputBeforeIt(t *testing.T) {
	s := New(limits)
	s.On(t0, Admit{tap("tap", alice)})
	if started(s.On(t0, Admit{look("look", alice)}), "look") != nil {
		t.Fatal("the look read a half-applied input")
	}
	if started(s.On(t0, Admit{host("status", alice)}), "status") == nil {
		t.Fatal("a read that never touches the screen waited")
	}
	s.On(t0, TailBegin{ID: "tap"})
	s.On(t0, TailEnd{ID: "tap", Result: &Tail{}})
	if effects := s.On(t0, Finish{ID: "tap"}); started(effects, "look") == nil {
		t.Fatalf("%v", effects)
	}
	s.On(t0, Admit{look("first", alice)})
	if started(s.On(t0, Admit{tap("later", alice)}), "later") == nil {
		t.Fatal("an input waited for a read that arrived before it")
	}
}

// A read that arrives after a teardown that waits (behind an Exclusive call that is not an input) waits for the teardown too.
func TestAReadWaitsForATeardownQueuedBeforeIt(t *testing.T) {
	s := New(limits)
	s.On(t0, Admit{Call{ID: "motion", Sender: alice, Class: Exclusive, Screen: true}})
	s.On(t0, Admit{Call{ID: "down", Sender: alice, Class: Exclusive, Screen: true, Stops: true, Ends: true}})
	if started(s.On(t0, Admit{look("look", alice)}), "look") != nil {
		t.Fatal("a read passed the teardown queued before it")
	}
}

// A read behind a waiting input that itself waits behind an Exclusive call that is not an input (motion).
func TestEveryInterleavingOfAReadBehindAQueuedInput(t *testing.T) {
	n := explore(t, []script{
		{call: Call{ID: "motion", Sender: alice, Class: Exclusive, Screen: true}, overdue: true},
		{call: tap("tap", alice), tail: true, leaves: true},
		{call: look("look", bob), leaves: true},
	})
	t.Logf("%d states", n)
}

// Lifecycle calls one after another around a queued input: none overlaps another (but a teardown), and none passes the input
// twice.
func TestEveryInterleavingOfLifecycleCallsAroundAnInput(t *testing.T) {
	up := Call{ID: "up", Sender: alice, Class: Shared, Screen: true, Stops: true}
	clearData := Call{ID: "clear", Sender: alice, Class: Exclusive, Screen: true, Stops: true}
	relaunch := Call{ID: "relaunch", Sender: bob, Class: Shared, Screen: true, Stops: true}
	n := explore(t, []script{
		{call: tap("tap", alice), tail: true},
		{call: up},
		{call: clearData},
		{call: relaunch},
		{call: tap("tap2", bob), leaves: true},
	})
	t.Logf("%d states", n)
}
