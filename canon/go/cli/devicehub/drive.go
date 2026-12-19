package devicehub

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"sync"
	"time"
)

// A person driving a device from T3 Code's panel holds it in the core's book of who drives (service.Holds, through
// `device hold --if-free --owner panel-...`), so an agent's calls on it fail with person-driving, as they do while the live
// canvas holds it. The hold is taken on the panel's first input and renewed while input comes, and it is given back when
// the socket closes or after holdIdle without input. Every live line the panel sends names its owner, so it goes only while
// that hold stands. A panel never takes a device another person holds (another panel, or the live canvas): its input is
// dropped and traced instead, and it asks again at most every holdRenew.
const (
	holdSeconds = 90.0             // one hold or renewal: longer than holdIdle, so it never lapses while someone drives
	holdIdle    = 60 * time.Second // without input this long, the panel gives the device back
	holdRenew   = 5 * time.Second  // input asks the core again at most this often
)

// driver is one panel's hold.
type driver struct {
	checked time.Time   // when the core was last asked
	idle    *time.Timer // gives the device back after holdIdle without input
	owner   string      // panel-<16 hex>: this panel's hold id, on every line it sends
	held    bool
	// asked: the core was asked for the hold since the last give-back. A take that failed may still have been applied (its
	// answer lost, or the socket's close cut it short), so the give-back releases whenever one was asked.
	// A named release never ends another owner's hold, so that is safe.
	asked bool
	mu    sync.Mutex
}

func newOwner() string {
	b := make([]byte, 8)
	_, _ = rand.Read(b) // crypto/rand.Read never fails (Go 1.24+)
	return "panel-" + hex.EncodeToString(b)
}

// take holds the device for this panel, or renews its hold, and says whether the panel's input may go: false when another
// person holds the device or the core refused, and the input that asked is then dropped. A live line is checked again by live
// as it is sent (it names the owner), so within holdRenew the answer is taken from the last ask; fresh asks the core every
// time, for Home and rotation, which are verbs of their own that live never sees.
func (h *helper) take(ctx context.Context, fresh bool) bool {
	d := &h.drive
	d.mu.Lock()
	defer d.mu.Unlock()
	now := h.server.now()
	if !fresh && !d.checked.IsZero() && now.Sub(d.checked) < h.server.holdRenew {
		if d.held {
			d.idle.Reset(h.server.holdIdle)
		}
		return d.held
	}
	d.checked, d.asked = now, true
	callCtx, cancel := context.WithTimeout(ctx, callTimeout)
	defer cancel()
	args := map[string]any{"owner": d.owner, "seconds": holdSeconds, "if_free": true}
	out, code, err := h.server.call(callCtx, h.device.Name, "device hold", args)
	if err == nil && code != 0 {
		err = verbFailure(out)
	}
	if err != nil {
		d.held = false
		var reply struct {
			HeldByOther bool `json:"held_by_other"`
		}
		if json.Unmarshal(out, &reply) == nil && reply.HeldByOther {
			h.server.trace("a panel's input on %s was not sent: someone else is driving it (another panel or the browser view)", h.device.Name)
		} else {
			h.server.trace("a panel's input on %s was not sent: device hold failed: %v", h.device.Name, err)
		}
		return false
	}
	if !d.held {
		h.server.trace("a panel holds %s: an agent's calls on it fail with person-driving", h.device.Name)
	}
	d.held = true
	if d.idle == nil {
		idle := context.WithoutCancel(ctx) // the give-back outlives the input that started the timer
		d.idle = time.AfterFunc(h.server.holdIdle, func() { h.giveBack(idle, "no input for a while") })
	} else {
		d.idle.Reset(h.server.holdIdle)
	}
	return true
}

// giveBack ends this panel's hold, if it has or may have one: when its socket closes, or when it has sent nothing for
// holdIdle. ctx must not end with the socket: the give-back runs as it closes.
func (h *helper) giveBack(ctx context.Context, why string) {
	d := &h.drive
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.idle != nil {
		d.idle.Stop()
	}
	if !d.asked {
		return
	}
	d.held, d.asked, d.checked = false, false, time.Time{}
	ctx, cancel := context.WithTimeout(ctx, callTimeout)
	defer cancel()
	out, code, err := h.server.call(ctx, h.device.Name, "device release", map[string]any{"owner": d.owner})
	if err == nil && code != 0 {
		err = verbFailure(out)
	}
	if err != nil {
		h.server.trace("a panel's give-back of %s failed (%s): %v; its hold lapses on its own", h.device.Name, why, err)
		return
	}
	var reply struct {
		HeldByOther bool `json:"held_by_other"`
	}
	if json.Unmarshal(out, &reply) == nil && reply.HeldByOther {
		h.server.trace("a panel's give-back of %s left another person's hold (%s)", h.device.Name, why)
		return
	}
	h.server.trace("a panel gave %s back (%s)", h.device.Name, why)
}
