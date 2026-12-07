package suite

import (
	"context"
	"fmt"
	"slices"
	"sync"
	"time"
)

// A device whose first tries of flows end infra fast, again and again, is broken (its app crashes at launch, its supervisor was
// killed, someone downed it), not the flows: left in the pool it would take a flow every few milliseconds and mark the whole suite
// infra while the healthy devices sit idle. After quarantineAfter such tries in a row it takes no more flows, as long as another
// device is healthy; the last healthy device keeps running, so every flow still gets a real try.
const (
	quarantineAfter = 2
	fastInfra       = 60 * time.Second
)

// work is one flow waiting for a device: its tries so far, and the device its last try ended infra on.
type work struct {
	avoid string
	tries []Attempt
	i     int
}

// pool hands the suite's flows to its devices.
type pool struct {
	cond    *sync.Cond
	streak  map[string]int // fast infra first tries in a row, per device
	queue   []*work        // flows any device may run
	pins    []*work        // flows that share fixture state: one at a time, in order, on the first healthy device
	healthy []string       // in the devices' order
	mu      sync.Mutex
	busy    int // flows being run
	pinBusy bool
}

func newPool(devices []string) *pool {
	p := &pool{healthy: slices.Clone(devices), streak: map[string]int{}}
	p.cond = sync.NewCond(&p.mu)
	return p
}

// wake makes every waiting device look again (the call was interrupted).
func (p *pool) wake() {
	p.mu.Lock()
	p.cond.Broadcast()
	p.mu.Unlock()
}

// next is the next flow for device, and whether it is a pinned one; nil when the suite is done, interrupted, or the device is
// quarantined. A flow is not given back to the device its last try ended infra on while another device is healthy.
func (p *pool) next(ctx context.Context, device string) (*work, bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	for {
		if ctx.Err() != nil || !slices.Contains(p.healthy, device) {
			return nil, false
		}
		alone := len(p.healthy) == 1
		for k, w := range p.queue {
			if w.avoid != device || alone {
				p.queue = slices.Delete(p.queue, k, k+1)
				p.busy++
				return w, false
			}
		}
		if len(p.pins) != 0 && !p.pinBusy && p.pinDevice(p.pins[0].avoid) == device {
			w := p.pins[0]
			p.pins = p.pins[1:]
			p.pinBusy = true
			p.busy++
			return w, true
		}
		if len(p.queue) == 0 && len(p.pins) == 0 && p.busy == 0 {
			return nil, false
		}
		p.cond.Wait()
	}
}

// pinDevice is the device that runs the next pinned flow: the first healthy one other than avoid, else the first healthy one.
func (p *pool) pinDevice(avoid string) string {
	for _, d := range p.healthy {
		if d != avoid {
			return d
		}
	}
	return p.healthy[0]
}

// settle takes back a flow device ran: a flow to retry goes to the front of its line, and the device's run of fast infra first
// tries decides whether it stays in the pool.
func (p *pool) settle(env Env, device string, w *work, pin, retry bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	defer p.cond.Broadcast()
	p.busy--
	if pin {
		p.pinBusy = false
	}
	if retry {
		w.avoid = device
		if pin {
			p.pins = append([]*work{w}, p.pins...)
		} else {
			p.queue = append([]*work{w}, p.queue...)
		}
	}
	a := w.tries[len(w.tries)-1]
	switch {
	case a.Code == exitPassed || a.Code == exitStepFailed: // the device ran the flow
		p.streak[device] = 0
	case len(w.tries) == 1 && isInfra(a.Code) && time.Duration(a.Seconds*float64(time.Second)) < fastInfra:
		// Only a flow's first try counts: a flow that ended infra on another device already may be at fault itself.
		p.streak[device]++
		if p.streak[device] >= quarantineAfter && len(p.healthy) > 1 {
			p.healthy = slices.DeleteFunc(p.healthy, func(d string) bool { return d == device })
			env.Say(fmt.Sprintf("device %s: %d flows in a row ended infra within %s on their first try; it takes no more flows, they run on %v",
				device, p.streak[device], fastInfra, p.healthy))
		}
	}
}

// left is the flows still waiting with a try behind them, when the run was interrupted.
func (p *pool) left() []*work {
	p.mu.Lock()
	defer p.mu.Unlock()
	var tried []*work
	for _, w := range append(slices.Clone(p.queue), p.pins...) {
		if len(w.tries) != 0 {
			tried = append(tried, w)
		}
	}
	return tried
}
