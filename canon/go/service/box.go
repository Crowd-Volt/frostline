package service

import (
	"encoding/json"
	"fmt"
	"sync"

	"frostline/domain/device"
	"frostline/domain/nextstep"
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

// Limit is the cap a refusal hit, as its `limit` object says it: the cap's name, its value now, how many it holds, and what it
// counts (the account, a device, the box).
type Limit struct {
	Name  string `json:"name"`
	Scope string `json:"scope"`
	Value int    `json:"value"`
	Used  int    `json:"used,omitempty"` // 0 when the cap does not say (a device queue full for the device or for one account)
	// WaitedMS is how long the call waited for the limit to have room before it was refused (0: it was refused at once).
	WaitedMS int `json:"waited_ms,omitempty"`
}

// againHint is the way on of a refusal that goes away by itself: the same call is right, only later. The skill names these words: a
// busy without them (a locked phone, an app in the background, a phone that runs another app) stays busy however often it is asked.
const againHint = "ask the same again in a moment; nothing was sent"

// askAgain is the way on past a cap: the calls that hold it end by themselves, and no command makes room for one more.
func askAgain() nextstep.Step { return nextstep.Words(againHint) }

// limitRefusal is busy for a call one of the core's caps refused: besides the reason it names the limit, the next step and, when
// there is one, how the limit is raised (raise ""). The object carries reason too, so a JSON caller reads it beside the limit.
func limitRefusal(reason, message string, limit Limit, next nextstep.Step, raise string) *Failure {
	f := busy(reason, message).WithStep(next)
	f.SetText("reason", reason)
	raw, _ := json.Marshal(limit)
	f.Set("limit", raw)
	if raise != "" {
		f.SetText("raise", raise)
	}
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
			return nil, limitRefusal("queue-full", fmt.Sprintf("the store already has its limit of calls queued (%d on the box, %d for an account); nothing was sent", StoreBound, MaxStorePerUID),
				Limit{Name: "store-calls", Scope: "box", Value: StoreBound, Used: b.stores}, askAgain(), "")
		}
		b.stores++
		b.storeBy[uid]++
	} else {
		if b.total >= MaxAdmitted {
			return nil, limitRefusal("box-full", fmt.Sprintf("the box already runs its limit of %d calls; nothing was sent", MaxAdmitted),
				Limit{Name: "box-calls", Scope: "box", Value: MaxAdmitted, Used: b.total}, askAgain(), "")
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
