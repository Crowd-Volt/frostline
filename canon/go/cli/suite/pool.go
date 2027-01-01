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
// device is healthy; the last healthy device keeps running, so every flow still gets a real try. While more devices are still coming
// up, such a last device waits for the next one instead (that join quarantines it), and runs on only when no more will join.
const (
	quarantineAfter = 2
	fastInfra       = 60 * time.Second
)

// work is one flow waiting for a device: its tries so far, and the device its last try ended infra on.
type work struct {
	avoid string
	tries []Attempt
	i     int
	asks  int // how often a device was asked to run it, refusals among them
}

// pool hands the suite's flows to its devices. A device joins it as soon as its own up is done, so the first device runs flows while
// the next ones come up; allJoined says that no more will.
type pool struct {
	cond    *sync.Cond
	streak  map[string]int // fast infra first tries in a row, per device
	taken   chan struct{}  // closed when no flow waits for a device: an up still refused as full then is not asked again
	noun    string         // what the work is called in what is said of it
	queue   []*work        // flows any device may run
	pins    []*work        // flows that share fixture state: one at a time, in order, on the first healthy device to join
	healthy []string       // in the order they joined (their ups end in any order)
	mu      sync.Mutex
	busy    int     // flows being run
	ran     int     // flows a device ran to an answer (passed or failed at a step)
	ranS    float64 // and their seconds, for the pace a device waiting for room is told
	first   int     // ups whose first answer is not in yet
	pinBusy bool
	joining bool // more devices may still join
}

// newPool is a pool with no device yet, waiting for its devices to join.
func newPool() *pool {
	p := &pool{streak: map[string]int{}, taken: make(chan struct{}), joining: true, noun: "flows"}
	p.cond = sync.NewCond(&p.mu)
	return p
}

// expect says n devices are coming up.
func (p *pool) expect(n int) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.first = n
}

// answered says the first answer of one device's up is in.
func (p *pool) answered() {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.first--
}

// whileFlowsWait is ctx until no flow waits for a device.
func (p *pool) whileFlowsWait(ctx context.Context) (context.Context, context.CancelFunc) {
	ctx, cancel := context.WithCancel(ctx)
	p.mu.Lock()
	taken := p.taken
	p.mu.Unlock()
	go func() {
		select {
		case <-taken:
			cancel()
		case <-ctx.Done():
		}
	}()
	return ctx, cancel
}

// somePeer is whether another device of the suite runs flows or may still come up: with none, waiting for room is waiting for
// someone else's devices.
func (p *pool) somePeer() bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	return len(p.healthy) != 0 || p.first != 0
}

// allTaken ends every wait for room: no flow waits for a device (p.mu is held). A flow that comes back for its retry does not
// start the waits again.
func (p *pool) allTaken() {
	select {
	case <-p.taken:
	default:
		close(p.taken)
	}
}

// join adds a device whose up is done. It quarantines a device that was left running alone on a run of fast infra tries.
func (p *pool) join(env Env, device string) {
	p.mu.Lock()
	defer p.mu.Unlock()
	defer p.cond.Broadcast()
	p.healthy = append(p.healthy, device)
	for _, d := range slices.Clone(p.healthy) {
		p.quarantine(env, d)
	}
}

// allJoined says that no more devices will join: every up is done, failed or interrupted.
func (p *pool) allJoined() {
	p.mu.Lock()
	defer p.mu.Unlock()
	defer p.cond.Broadcast()
	p.joining = false
}

// wake makes every waiting device look again (the call was interrupted).
func (p *pool) wake() {
	p.mu.Lock()
	p.cond.Broadcast()
	p.mu.Unlock()
}

// next is the next flow for device, and whether it is a pinned one; nil when the suite is done, interrupted, or the device is
// quarantined. A flow is not given back to the device its last try ended infra on while another device is healthy or may still
// join: a device is alone only when it is the last healthy one and every up is done. A retry so waits for a device still coming up,
// and runs on the device it failed on when that up fails. The suite is done when no flow is left waiting or running, however many
// devices have joined: a device that joins after that gets nothing.
func (p *pool) next(ctx context.Context, device string) (*work, bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	for {
		if ctx.Err() != nil || !slices.Contains(p.healthy, device) {
			return nil, false
		}
		alone := len(p.healthy) == 1 && !p.joining
		held := p.joining && p.streak[device] >= quarantineAfter // the last healthy device on a bad run: the next join quarantines it
		for k, w := range p.queue {
			if held {
				break
			}
			if w.avoid != device || alone {
				p.queue = slices.Delete(p.queue, k, k+1)
				p.busy++
				if len(p.queue) == 0 { // pins run one at a time: a device that joined for them would get none
					p.allTaken()
				}
				return w, false
			}
		}
		if !held && len(p.pins) != 0 && !p.pinBusy && p.pinDevice(p.pins[0].avoid) == device {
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

// pinDevice is the device that runs the next pinned flow: the first healthy one other than avoid; else, once every device has
// joined, the first healthy one, and none while another may still join.
func (p *pool) pinDevice(avoid string) string {
	for _, d := range p.healthy {
		if d != avoid {
			return d
		}
	}
	if p.joining {
		return ""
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
		p.ran++
		p.ranS += a.Seconds
	case a.unbegun: // the host's refusal, not the device's
	case len(w.tries) == 1 && isInfra(a.Code) && time.Duration(a.Seconds*float64(time.Second)) < fastInfra:
		// Only a flow's first try counts: a flow that ended infra on another device already may be at fault itself.
		p.streak[device]++
		p.quarantine(env, device)
	}
}

// giveBack returns work that device never began, because the box had no room for it: any device may take it now, and this one takes no
// more until it joins again.
func (p *pool) giveBack(device string, w *work) {
	p.mu.Lock()
	defer p.mu.Unlock()
	defer p.cond.Broadcast()
	p.busy--
	p.queue = append([]*work{w}, p.queue...)
	select {
	case <-p.taken: // it was the last one waiting: something waits again
		p.taken = make(chan struct{})
	default:
	}
	p.healthy = slices.DeleteFunc(p.healthy, func(d string) bool { return d == device })
}

// quarantine takes device out of the pool after quarantineAfter fast infra first tries in a row, when another device is healthy.
func (p *pool) quarantine(env Env, device string) {
	if p.streak[device] < quarantineAfter || len(p.healthy) < 2 || !slices.Contains(p.healthy, device) {
		return
	}
	p.healthy = slices.DeleteFunc(p.healthy, func(d string) bool { return d == device })
	env.Say(fmt.Sprintf("device %s: %d %s in a row ended infra within %s on their first try; it takes no more %s, they run on %v",
		device, p.streak[device], p.noun, fastInfra, p.noun, p.healthy))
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

// eta says when the flows left should be done at the pace so far: what a device that waits for room is waiting out.
func (p *pool) eta() string {
	p.mu.Lock()
	defer p.mu.Unlock()
	left, n := len(p.queue)+len(p.pins), len(p.healthy)
	head := fmt.Sprintf("%d %s wait for a device and %d run on %d devices", left, p.noun, p.busy, n)
	if p.ran == 0 || n == 0 {
		return head + "; none has finished yet to time the rest"
	}
	mean := p.ranS / float64(p.ran)
	eta := time.Duration((float64(left) + float64(p.busy)/2) * mean / float64(n) * float64(time.Second)).Round(time.Second)
	return fmt.Sprintf("%s; at %.0f s each they are done in about %s, sooner if the pressure drops and it joins them", head, mean, eta)
}
