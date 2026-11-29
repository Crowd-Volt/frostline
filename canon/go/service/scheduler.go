package service

import (
	"context"
	"sync"
	"time"

	"frostline/api/wire"
)

// Class is how a call shares its device.
type Class int

// The classes.
const (
	// Shared calls run concurrently on a device (reads; and every legacy verb, which keeps its own Python locks).
	Shared Class = iota
	// Exclusive calls run one at a time per device, in arrival order (Go mutations).
	Exclusive
	// Reset is `down --force`: it bypasses the queue and a wedge, and bumps the device's generation.
	Reset
	// Store is a call to an internal store verb (`_session`, `_owner`): short reads and writes of the core's own database,
	// made by the CLI's tools while a call of the same account runs. They never queue behind a device: they run on their
	// own lane (StoreBound calls at once, MaxStorePerUID per account), outside the box-wide MaxAdmitted, and no wedge
	// marks it, so a full or wedged device never keeps a call from reading who owns it.
	Store
)

// Scheduler admits calls per device: a bounded queue (QueueBound calls admitted at once, running or waiting), FIFO
// exclusivity for Exclusive calls, a Wedged mark set by the watchdog, and a generation per device that Reset bumps.
//
// Memory is bounded by the calls admitted, not the names ever seen: an entry lives while it has calls or a wedge, and
// a bumped generation outlives its entry in a bounded store (MaxGenerations, oldest dropped first).
type Scheduler struct {
	devices map[wire.DeviceID]*deviceQ
	gens    map[wire.DeviceID]uint64
	storeBy map[uint32]int  // store calls admitted, by account
	order   []wire.DeviceID // generation store, oldest first
	bound   int
	total   int // calls admitted box-wide
	stores  int // store calls admitted
	mu      sync.Mutex
}

// Box-wide limits.
const (
	MaxAdmitted    = 256  // calls admitted at once across all devices
	StoreBound     = 128  // store calls admitted at once, box-wide
	MaxStorePerUID = 32   // store calls one account holds at once
	MaxGenerations = 4096 // devices whose bumped generation is remembered after they go idle
)

type deviceQ struct {
	turn      chan struct{}
	perUID    map[uint32]int
	wedged    wire.CallID
	gen       uint64
	present   int
	resetting bool
}

// MaxPerUIDPerDevice bounds one account's share of a device queue (two accounts never fill it).
const MaxPerUIDPerDevice = 6

// NewScheduler builds a scheduler whose per-device queue admits bound calls.
func NewScheduler(bound int) *Scheduler {
	return &Scheduler{devices: map[wire.DeviceID]*deviceQ{}, gens: map[wire.DeviceID]uint64{}, bound: bound,
		storeBy: map[uint32]int{}}
}

func (s *Scheduler) device(name wire.DeviceID) *deviceQ {
	d := s.devices[name]
	if d == nil {
		d = &deviceQ{turn: make(chan struct{}, 1), gen: s.gens[name], perUID: map[uint32]int{}}
		d.turn <- struct{}{}
		s.devices[name] = d
	}
	return d
}

// Ticket is an admitted call's place on its device.
type Ticket struct {
	s        *Scheduler
	d        *deviceQ
	device   wire.DeviceID
	wedgedBy wire.CallID
	Gen      uint64
	once     sync.Once
	uid      uint32
	holding  bool
	reset    bool
	store    bool
	released bool
}

func busy(reason, message string) *wire.Error {
	data := []byte(`{"reason":"` + reason + `"}`)
	return &wire.Error{Code: wire.CodeBusy, Message: message, Effect: wire.EffectNone, Data: data}
}

// Admit places uid's call on its device. It returns Busy when the device's queue is full, uid already holds its share of
// it, the box is at MaxAdmitted, or the device is wedged; and waits (bounded by ctx) for an Exclusive call's turn. A caller
// that goes away while waiting leaves the queue at once.
//
// Reset (`down --force`) is the explicit exception: it passes a wedge and the queue and box limits, so a wedged or full
// device can always be reset, and is bounded on its own: one Reset per device at a time.
func (s *Scheduler) Admit(ctx context.Context, device wire.DeviceID, uid uint32, class Class) (*Ticket, *wire.Error) {
	s.mu.Lock()
	if class == Store {
		defer s.mu.Unlock()
		if s.stores >= StoreBound || s.storeBy[uid] >= MaxStorePerUID {
			return nil, busy("queue-full", "the store already has its limit of calls queued; nothing was sent")
		}
		s.stores++
		s.storeBy[uid]++
		return &Ticket{s: s, device: device, uid: uid, store: true}, nil
	}
	d := s.device(device)
	switch {
	case class == Reset && d.resetting:
		s.mu.Unlock()
		return nil, busy("resetting", "device "+string(device)+" is already being reset; nothing was sent")
	case class == Reset:
		d.wedged = ""
		d.gen++
		d.resetting = true
	case d.wedged != "":
		s.mu.Unlock()
		return nil, busy("wedged", "device "+string(device)+" is wedged by a call that did not end; `frostline down --force` resets it")
	case d.present >= s.bound || d.perUID[uid] >= MaxPerUIDPerDevice:
		s.evict(device, d)
		s.mu.Unlock()
		return nil, busy("queue-full", "device "+string(device)+" already has its limit of calls queued; nothing was sent")
	case s.total >= MaxAdmitted:
		s.evict(device, d)
		s.mu.Unlock()
		return nil, busy("box-full", "the box already runs its limit of calls; nothing was sent")
	}
	d.present++
	d.perUID[uid]++
	s.total++
	t := &Ticket{s: s, d: d, device: device, Gen: d.gen, uid: uid, reset: class == Reset}
	s.mu.Unlock()
	if class != Exclusive {
		return t, nil
	}
	select {
	case <-d.turn:
		t.holding = true
		return t, nil
	case <-ctx.Done():
		t.Release()
		return nil, &wire.Error{Code: wire.CodeDeadline, Message: "the call ended while it waited for its device; nothing was sent",
			Effect: wire.EffectNone}
	}
}

// Release frees the call's place (idempotent) and clears a wedge this ticket's call set; a watchdog that fires after the
// release no longer wedges anything (Wedge checks the ticket under the same lock).
func (t *Ticket) Release() {
	if t == nil {
		return
	}
	t.once.Do(func() {
		if t.store {
			t.s.mu.Lock()
			t.released = true
			t.s.stores--
			if t.s.storeBy[t.uid]--; t.s.storeBy[t.uid] <= 0 {
				delete(t.s.storeBy, t.uid)
			}
			t.s.mu.Unlock()
			return
		}
		if t.holding {
			t.d.turn <- struct{}{}
		}
		t.s.mu.Lock()
		t.released = true
		t.d.present--
		if t.d.perUID[t.uid]--; t.d.perUID[t.uid] <= 0 {
			delete(t.d.perUID, t.uid)
		}
		if t.reset {
			t.d.resetting = false
		}
		if t.wedgedBy != "" && t.d.wedged == t.wedgedBy {
			t.d.wedged = ""
		}
		t.s.total--
		t.s.evict(t.device, t.d)
		t.s.mu.Unlock()
	})
}

// Wedge marks the ticket's device wedged by call id: the watchdog's verdict. A released ticket wedges nothing, so a
// watchdog racing the call's end cannot recreate an evicted entry or leave a wedge nobody owns.
func (t *Ticket) Wedge(id wire.CallID) bool {
	if t == nil || t.d == nil || t.store {
		return false // a store call has no device to wedge
	}
	t.s.mu.Lock()
	defer t.s.mu.Unlock()
	if t.released || t.s.devices[t.device] != t.d {
		return false
	}
	t.d.wedged, t.wedgedBy = id, id
	return true
}

// evict drops an idle, unwedged entry, remembering a bumped generation. Called with mu held.
func (s *Scheduler) evict(name wire.DeviceID, d *deviceQ) {
	if d.present > 0 || d.wedged != "" || s.devices[name] != d {
		return
	}
	delete(s.devices, name)
	if d.gen == 0 {
		return
	}
	if _, known := s.gens[name]; !known {
		s.order = append(s.order, name)
		if len(s.order) > MaxGenerations {
			delete(s.gens, s.order[0])
			s.order = s.order[1:]
		}
	}
	s.gens[name] = d.gen
}

// Len is the number of device entries held (tests: it must not grow with names merely seen).
func (s *Scheduler) Len() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.devices)
}

// Wedge marks a device wedged outside any call (tests and tools); calls wedge through their Ticket.
func (s *Scheduler) Wedge(device wire.DeviceID, id wire.CallID) {
	s.mu.Lock()
	s.device(device).wedged = id
	s.mu.Unlock()
}

// Unwedge clears the mark if call id set it (the call finally ended).
func (s *Scheduler) Unwedge(device wire.DeviceID, id wire.CallID) {
	s.mu.Lock()
	if d := s.devices[device]; d != nil && d.wedged == id {
		d.wedged = ""
		s.evict(device, d)
	}
	s.mu.Unlock()
}

// Generation is the device's current generation.
func (s *Scheduler) Generation(device wire.DeviceID) uint64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	if d := s.devices[device]; d != nil {
		return d.gen
	}
	return s.gens[device]
}

// WatchdogGrace is how long past its deadline a call may run before the watchdog wedges its device (design §8).
const WatchdogGrace = 5 * time.Second
