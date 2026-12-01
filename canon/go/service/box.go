package service

import (
	"encoding/json"
	"sync"

	"frostline/domain/device"
)

// Share is how a call shares its device (domain/device).
type Share = device.Class

// The classes.
const (
	// Shared calls run concurrently on a device (reads; and every legacy verb, which keeps its own Python locks).
	Shared = device.Shared
	// Exclusive calls run one at a time per device, in arrival order (Go mutations).
	Exclusive = device.Exclusive
)

// Box-wide limits.
const (
	MaxAdmitted    = 256 // calls admitted at once across all devices
	StoreBound     = 128 // store calls admitted at once, box-wide
	MaxStorePerUID = 32  // store calls one account holds at once
)

// box is the pipeline's box-wide admission: how many calls the box holds at once, and the store lane. A device's own queue is
// its actor's (actor.go); nothing here is about one device.
type box struct {
	storeBy map[uint32]int
	total   int
	stores  int
	mu      sync.Mutex
}

func newBox() *box { return &box{storeBy: map[uint32]int{}} }

func busy(reason, message string) *Failure {
	f := Fail(ClassBusy, message)
	f.Data = json.RawMessage(`{"reason":"` + reason + `"}`)
	return f
}

// take holds a box place for uid's call, and returns what gives it back (idempotent). A store call (`_session`, `_owner`: short
// reads and writes of the core's own database, made by the CLI's tools while a call of the same account runs) takes a place on
// the store lane, outside MaxAdmitted, and never reaches a device, so a full or wedged device never keeps a call from reading who
// owns it. Any other call takes one of MaxAdmitted.
func (b *box) take(uid uint32, store bool) (release func(), refused *Failure) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if store {
		if b.stores >= StoreBound || b.storeBy[uid] >= MaxStorePerUID {
			return nil, busy("queue-full", "the store already has its limit of calls queued; nothing was sent")
		}
		b.stores++
		b.storeBy[uid]++
	} else {
		if b.total >= MaxAdmitted {
			return nil, busy("box-full", "the box already runs its limit of calls; nothing was sent")
		}
		b.total++
	}
	var once sync.Once
	return func() {
		once.Do(func() {
			b.mu.Lock()
			defer b.mu.Unlock()
			if !store {
				b.total--
				return
			}
			b.stores--
			if b.storeBy[uid]--; b.storeBy[uid] <= 0 {
				delete(b.storeBy, uid)
			}
		})
	}, nil
}
