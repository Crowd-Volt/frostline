package service

// The device actor (ENGINE-DESIGN, "one event loop per device"). Every device with calls on it is owned by one goroutine: the
// calls admitted to it, the ends of their settle watches, their watchdogs and the kept results arrive on its one inbox in order,
// and domain/device decides what happens. Nothing else holds a lock on a device: the registry below only says which actors
// exist. The loop never blocks on I/O: a handler runs in its call's own goroutine and its end comes back as a message.
//
// Box-wide and per-account concerns (MaxAdmitted, the store lane, connection and call slots, the drain) stay in the pipeline.

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"runtime/debug"
	"runtime/pprof"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"frostline/api/wire"
	"frostline/domain/device"
	"frostline/domain/nextstep"
)

// Clock is the actors' time: Now stamps the events, AfterFunc arms the watchdogs and the kept results' expiry.
type Clock interface {
	Now() time.Time
	AfterFunc(d time.Duration, f func()) (stop func() bool)
}

type wallClock struct{}

func (wallClock) Now() time.Time { return time.Now() }

func (wallClock) AfterFunc(d time.Duration, f func()) func() bool { return time.AfterFunc(d, f).Stop }

// Tail is what a settle left for the next call on the device.
type Tail = device.Tail

// Device limits.
const (
	// MaxPerUIDPerDevice bounds one account's share of a device queue (two accounts never fill it).
	MaxPerUIDPerDevice = 6
	// WatchdogGrace is how long past its deadline a call may run before the watchdog wedges its device (design §8).
	WatchdogGrace = 5 * time.Second
	// tailKeep is how long an unclaimed tail waits for a call that can carry it.
	tailKeep = 2 * time.Minute
	// inboxBound is how many new calls may wait to reach a device's loop before a call is answered busy.
	inboxBound = 2 * QueueBound
	// inboxSize holds inboxBound new calls and the messages of the calls already on the device (each sends a handful).
	inboxSize = inboxBound + 8*QueueBound
)

// errDeviceRestarted ends the calls that ran when their device's loop crashed and was rebuilt.
var errDeviceRestarted = errors.New("the device's event loop restarted")

// devices is the registry of device actors. Its mutex guards which actors exist and nothing about any device.
type devices struct {
	clock  Clock
	log    *slog.Logger
	live   map[wire.DeviceID]*actor
	limits device.Limits
	mu     sync.Mutex
}

func newDevices(clock Clock, log *slog.Logger) *devices {
	return &devices{clock: clock, log: log, live: map[wire.DeviceID]*actor{},
		limits: device.Limits{Queue: QueueBound, PerUID: MaxPerUIDPerDevice, Keep: tailKeep, Grace: WatchdogGrace}}
}

// Len is the number of live actors (tests: it must not grow with names merely seen).
func (d *devices) Len() int {
	d.mu.Lock()
	defer d.mu.Unlock()
	return len(d.live)
}

// acquire is the device's actor, started if none runs, held against retirement until release.
func (d *devices) acquire(id wire.DeviceID) *actor {
	d.mu.Lock()
	defer d.mu.Unlock()
	a := d.live[id]
	if a == nil {
		a = &actor{reg: d, id: id, inbox: make(chan message, inboxSize), done: make(chan struct{}), state: device.New(d.limits),
			waiting: map[string]*admission{}, running: map[string]*admission{}, tails: map[string]context.CancelFunc{},
			watchdogs: map[string]func() bool{}, resumed: map[string]chan struct{}{}}
		d.live[id] = a
		go a.run()
	}
	a.senders++
	return a
}

func (d *devices) release(a *actor) {
	d.mu.Lock()
	a.senders--
	d.mu.Unlock()
}

// retire ends an idle actor unless a message is on its way to it. Called from the actor's own loop.
func (d *devices) retire(a *actor) bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	if a.senders > 0 || len(a.inbox) > 0 {
		return false
	}
	delete(d.live, a.id)
	close(a.done)
	return true
}

// message is what a device's loop takes from its inbox, in the order it was sent.
type message interface{ deliver(a *actor) }

// admission is a call on its way to a device, and where it hears its verdict: exactly one of started, refused, left or
// restarted.
type admission struct {
	verdict chan verdict
	cancel  context.CancelCauseFunc
	call    device.Call
}

type verdict struct {
	started   *device.Started
	left      *device.Left
	refused   device.Busy
	restarted bool
}

type (
	event     struct{ device.Event }
	tailBegin struct {
		cancel context.CancelFunc
		id     string
	}
	comeBack struct {
		resumed chan struct{} // closed when the call has its turn again
		id      string
	}
)

func (m *admission) deliver(a *actor) {
	a.pending.Add(-1)
	if a.waiting[m.call.ID] != nil || a.running[m.call.ID] != nil {
		m.verdict <- verdict{refused: device.QueueFull} // the device refuses a second call with one id; so does its loop
		return
	}
	if a.occupied(m.call) {
		m.verdict <- verdict{refused: device.Occupied}
		return
	}
	a.waiting[m.call.ID] = m
	a.apply(device.Admit{Call: m.call})
}

// occupied says the call may not join the device's calls. An Alone call (device pause) may not when a Shared call that reaches
// the device runs or waits there, or when a call it would wait for (a running input or launch, as any Stops call waits) may run
// past the pause's own deadline: the pause would hold the device's other calls off and then give up. A call that reaches the
// device may not join while an Alone call is on it.
func (a *actor) occupied(call device.Call) bool {
	for _, calls := range []map[string]*admission{a.running, a.waiting} {
		for _, other := range calls {
			if call.Reaches && other.call.Alone {
				return true
			}
			if call.Alone && other.call.Reaches && other.call.Class == device.Shared && !other.call.Stops {
				return true
			}
		}
	}
	if !call.Alone || call.Deadline.IsZero() {
		return false
	}
	for id, other := range a.running {
		if a.tails[id] != nil {
			continue // an input whose settle watch runs: the pause ends the watch (a Stops call), it does not wait it out
		}
		waitsFor := other.call.Class == device.Exclusive || other.call.Stops
		if waitsFor && (other.call.Deadline.IsZero() || other.call.Deadline.After(call.Deadline)) {
			return true
		}
	}
	return false
}

func (m event) deliver(a *actor) {
	switch ev := m.Event.(type) {
	case device.Finish:
		delete(a.running, ev.ID)
		delete(a.tails, ev.ID)
		delete(a.resumed, ev.ID)
	case device.TailEnd:
		delete(a.tails, ev.ID)
	case device.Admit, device.Leave, device.TailBegin, device.PutBack, device.Aside, device.Return, device.Overdue, device.Expire:
	}
	a.apply(m.Event)
}

func (m comeBack) deliver(a *actor) {
	a.resumed[m.id] = m.resumed
	a.apply(device.Return{ID: m.id})
}

func (m tailBegin) deliver(a *actor) {
	if a.running[m.id] == nil {
		m.cancel() // the call is gone: its watch means nothing
		return
	}
	if old := a.tails[m.id]; old != nil {
		old() // the call began its watch again: the first one ends
	}
	a.tails[m.id] = m.cancel
	a.apply(device.TailBegin{ID: m.id})
}

// actor owns one device. Everything below the registry fields is the loop's own.
type actor struct {
	reg       *devices
	inbox     chan message
	done      chan struct{} // closed when the actor retires
	state     *device.State
	waiting   map[string]*admission
	running   map[string]*admission
	tails     map[string]context.CancelFunc
	resumed   map[string]chan struct{} // who waits for the turn of a call that stood aside
	watchdogs map[string]func() bool
	keep      func() bool
	id        wire.DeviceID
	pending   atomic.Int32 // admissions sent and not yet taken: beyond inboxBound a call is answered busy
	senders   int          // messages on their way to the inbox; guarded by reg.mu
}

// run is the supervisor: it serves the loop and rebuilds the device whenever the loop panics.
func (a *actor) run() {
	for !a.serve() {
		a.rebuild()
	}
}

// serve is the loop. It returns true when the actor retired and false when it panicked.
func (a *actor) serve() (retired bool) {
	defer func() {
		if r := recover(); r != nil {
			a.reg.log.Error("device loop panicked; rebuilding the device", "device", a.id, "panic", r, "stack", string(debug.Stack()))
			retired = false
		}
	}()
	for m := range a.inbox {
		m.deliver(a)
		if a.state.Idle() && len(a.waiting) == 0 && len(a.running) == 0 && a.reg.retire(a) {
			return true
		}
	}
	return true // never: the inbox is not closed
}

// apply runs one event through the device and carries out its effects. None of them blocks: a verdict channel holds its one
// answer, a timer is armed, a cancel is a call, and logging goes to its own goroutine.
func (a *actor) apply(ev device.Event) {
	now := a.reg.clock.Now()
	a.carry(now, a.state.On(now, ev))
}

func (a *actor) carry(now time.Time, effects []device.Effect) {
	for _, effect := range effects {
		switch e := effect.(type) {
		case device.Started:
			if m := a.waiting[e.ID]; m != nil {
				delete(a.waiting, e.ID)
				a.running[e.ID] = m
				m.verdict <- verdict{started: &e}
			}
		case device.Resumed:
			if back := a.resumed[e.ID]; back != nil {
				delete(a.resumed, e.ID)
				close(back)
			}
		case device.Refused:
			if m := a.waiting[e.ID]; m != nil {
				delete(a.waiting, e.ID)
				m.verdict <- verdict{refused: e.Reason}
			}
		case device.Left:
			if m := a.waiting[e.ID]; m != nil {
				delete(a.waiting, e.ID)
				m.verdict <- verdict{left: &e}
			}
		case device.StopTail:
			if cancel := a.tails[e.ID]; cancel != nil {
				cancel()
			}
		case device.Watch:
			id := e.ID
			a.watchdogs[id] = a.reg.clock.AfterFunc(e.At.Sub(now), func() { a.post(event{device.Overdue{ID: id}}) })
		case device.Unwatch:
			if stop := a.watchdogs[e.ID]; stop != nil {
				stop()
				delete(a.watchdogs, e.ID)
			}
		case device.Keep:
			if a.keep != nil {
				a.keep()
			}
			a.keep = a.reg.clock.AfterFunc(e.At.Sub(now), func() { a.post(event{device.Expire{}}) })
		case device.WedgedBy:
			go a.reg.logStuck(a.id, e.ID)
		case device.Unwedged:
			go a.reg.log.Info("stuck call ended", "call", e.ID, "device", a.id)
		}
	}
}

// post delivers a message from outside a call (a timer), unless the actor retired meanwhile: its timers then mean nothing.
func (a *actor) post(m message) {
	select {
	case a.inbox <- m:
	case <-a.done:
	}
}

// rebuild is the supervisor's recovery after the loop panicked. A call that waited hears that nothing was sent; a call that ran
// is cancelled (the pipeline answers OutcomeUnknown for a mutation that may have taken effect, and the journal settles it the
// same way); and the device is rebuilt around the calls still running, so nothing starts beside them until they end.
func (a *actor) rebuild() {
	watcher := a.watcherOf()
	for id, m := range a.waiting {
		m.verdict <- verdict{restarted: true}
		delete(a.waiting, id)
	}
	running := make([]device.Call, 0, len(a.running))
	for _, m := range a.running {
		m.cancel(errDeviceRestarted)
		running = append(running, m.call)
	}
	for _, cancel := range a.tails {
		cancel()
	}
	for id, stop := range a.watchdogs {
		stop()
		delete(a.watchdogs, id)
	}
	if a.keep != nil {
		a.keep()
		a.keep = nil
	}
	now := a.reg.clock.Now()
	state, effects := a.recovered(now, running, watcher)
	a.state = state
	a.carry(now, effects)
}

// recovered is device.Recovered; if even that fails, the device starts empty: the calls that ran are cancelled already, and
// a loop that cannot rebuild must not take the whole core down with it.
func (a *actor) recovered(now time.Time, running []device.Call, watcher string) (state *device.State, effects []device.Effect) {
	defer func() {
		if r := recover(); r != nil {
			a.reg.log.Error("device rebuild failed; the device starts empty", "device", a.id, "panic", r)
			state, effects = device.New(a.reg.limits), nil
		}
	}()
	return device.Recovered(now, a.reg.limits, running, watcher)
}

// watcherOf is the call whose watch ran when the loop crashed, read from a state that may be broken: "" when it cannot be read.
func (a *actor) watcherOf() (watcher string) {
	defer func() {
		if recover() != nil {
			watcher = ""
		}
	}()
	return a.state.Watcher()
}

// logStuck writes the wedge with every goroutine's stack.
func (d *devices) logStuck(device wire.DeviceID, call string) {
	var dump strings.Builder
	_ = pprof.Lookup("goroutine").WriteTo(&dump, 2)
	d.log.Error("stuck call", "call", call, "device", device, "past_deadline", WatchdogGrace, "goroutines", dump.String())
}

// busyAnswer is the refusal of a call its device did not take: nothing was sent.
func busyAnswer(reason device.Busy, id wire.DeviceID) *Failure {
	switch reason {
	case device.Wedged:
		return busy(string(reason), "device "+string(id)+" is wedged by a call that did not end; it takes calls again when that call ends")
	case device.InboxFull:
		return busy(string(reason), "device "+string(id)+" is taking too many calls at once; nothing was sent")
	case device.Occupied:
		return busy(string(reason), "device "+string(id)+" is pausing, has calls running that a pause would stop under them, or "+
			"runs a call longer than a pause may wait; nothing was sent: retry when they end")
	case device.QueueFull:
	}
	return limitRefusal(string(device.QueueFull), fmt.Sprintf("device %s already has its limit of calls queued (%d, %d of them one account's); nothing was sent", id, QueueBound, MaxPerUIDPerDevice),
		Limit{Name: "device-queue", Scope: "device", Value: QueueBound}, nextstep.Words("repeat the call when the device's calls end"), "")
}

// leftAnswer is the answer of a call whose caller gave up while it waited (its deadline, a cancel): nothing was sent.
func leftAnswer(waited device.Wait) *Failure {
	switch waited {
	case device.ForSettle:
		f := Fail(ClassTimeout, "the call ran out of time waiting for the previous input's screen to settle; nothing was sent")
		f.Step = nextstep.Frostline("wait", "--still").Hint("then repeat the call: the watch of that input runs for at most 5 app seconds")
		return f
	case device.ForLifecycle:
		return Fail(ClassTimeout, "the call ran out of time waiting for the device's launch, relaunch or teardown to end; nothing was sent")
	case device.ForInput:
		return Fail(ClassTimeout, "the call ran out of time waiting for the input sent before it to end; nothing was sent")
	case device.ForTurn:
	}
	return Fail(ClassTimeout, "the call ended while it waited for its device; nothing was sent")
}

// turn is a started call's place on its device.
type turn struct {
	a        *actor
	Previous *Tail
	id       string
	once     sync.Once
}

// admit places the call on its device and waits for its turn: until it may run, or its ctx ends. A refusal is the call's
// answer (nothing was sent).
func (d *devices) admit(ctx context.Context, id wire.DeviceID, call device.Call, cancel context.CancelCauseFunc) (*turn, *Failure) {
	a := d.acquire(id)
	if a.pending.Add(1) > inboxBound {
		a.pending.Add(-1)
		d.release(a)
		return nil, busyAnswer(device.InboxFull, id)
	}
	m := &admission{call: call, cancel: cancel, verdict: make(chan verdict, 1)}
	a.inbox <- m
	d.release(a)
	var v verdict
	select {
	case v = <-m.verdict:
	case <-ctx.Done():
		// One inbox keeps the order: the loop takes the admission before this Leave, and answers it either way. It cannot
		// retire before: the admission is on it, or its verdict is already here.
		select {
		case a.inbox <- event{device.Leave{ID: call.ID}}:
		case v = <-m.verdict:
		}
		if v == (verdict{}) {
			v = <-m.verdict
		}
	}
	switch {
	case v.started != nil:
		return &turn{a: a, id: call.ID, Previous: v.started.Previous}, nil
	case v.restarted:
		return nil, Fail(ClassServiceRestarting, "the device's event loop restarted while the call waited; nothing was sent")
	case v.left != nil:
		return nil, leftAnswer(v.left.For)
	}
	return nil, busyAnswer(v.refused, id)
}

// send hands the loop a message of this started call. The loop cannot retire while the call is on it, so it is always taken.
func (t *turn) send(m message) { t.a.inbox <- m }

// tailBegan says the call answered and left a settle watch running, which cancel ends.
func (t *turn) tailBegan(cancel context.CancelFunc) { t.send(tailBegin{id: t.id, cancel: cancel}) }

// tailEnded says the watch ended with what it found (nil: nothing it can stand by).
func (t *turn) tailEnded(result *Tail) { t.send(event{device.TailEnd{ID: t.id, Result: result}}) }

// putBack returns a result the call took and could not carry.
func (t *turn) putBack(by device.Sender, result *Tail) {
	t.send(event{device.PutBack{Sender: by, Result: result}})
}

// standAside lets the device's other calls run while this one only waits for something outside the device. The function it returns asks
// for the turn again: its channel closes when the call has it, once no input and no other launch, relaunch or down runs on the device.
func (t *turn) standAside() (back func() <-chan struct{}) {
	t.send(event{device.Aside{ID: t.id}})
	return func() <-chan struct{} {
		resumed := make(chan struct{})
		t.send(comeBack{id: t.id, resumed: resumed})
		return resumed
	}
}

// finish frees the call's place (idempotent).
func (t *turn) finish() {
	if t == nil {
		return
	}
	t.once.Do(func() { t.send(event{device.Finish{ID: t.id}}) })
}
