package lifecycleverbs

import (
	"context"
	"slices"
	"sync"
	"time"

	"frostline/domain/lifecycle"
)

// launches are the ups the core has taken whose launch step has not returned. Until it has, the device's record may not exist
// yet or name no supervisor, and a down that only read the record answered `no-session` while the launch went on and booted the
// device (lab 10, 4.38.12: a down 1.5 s into up). A down cancels the ones it covers and waits for them. The zero value is ready;
// a nil one (a handler built alone) tracks nothing.
type launches struct {
	pending []*launch
	mu      sync.Mutex
}

type launch struct {
	began     time.Time
	done      chan struct{}
	device    string
	end       sync.Once
	cancelled bool // under launches.mu
	started   bool // the launch step started a session; written before done is closed
}

func (l *launches) begin(device string, now time.Time) *launch {
	p := &launch{device: device, began: now, done: make(chan struct{})}
	if l != nil {
		l.mu.Lock()
		defer l.mu.Unlock()
		l.pending = append(l.pending, p)
	}
	return p
}

// finish says the launch step is over: the record names what was started, or nothing was.
func (l *launches) finish(p *launch, started bool) {
	p.end.Do(func() {
		if l != nil {
			l.mu.Lock()
			defer l.mu.Unlock()
			l.pending = slices.DeleteFunc(l.pending, func(o *launch) bool { return o == p })
		}
		p.started = started
		close(p.done)
	})
}

func (l *launches) wasCancelled(p *launch) bool {
	if l == nil {
		return false
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	return p.cancelled
}

// cancel marks and returns the pending launches that covers picks.
func (l *launches) cancel(covers func(*launch) bool) []*launch {
	if l == nil {
		return nil
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	var out []*launch
	for _, p := range l.pending {
		if covers(p) {
			p.cancelled = true
			out = append(out, p)
		}
	}
	return out
}

// coveredBy is the pick of one device's down: one that names a session or only an unclaimed standby means a launch that has a
// record already (an `up` itself ends sessions that way, so waiting for it would wait for itself), and --started-before means
// the launches that began before that time.
func coveredBy(device string, ask lifecycle.DownAsk) func(*launch) bool {
	return func(p *launch) bool {
		return p.device == device && ask.Session == "" && !ask.Unclaimed &&
			(ask.StartedBefore == nil || unixSeconds(p.began) <= *ask.StartedBefore)
	}
}

// settled waits until each launch step is over, for at most within, and reports whether any of them started a session.
func settled(ctx context.Context, pending []*launch, within time.Duration) (started, over bool) {
	timer := time.NewTimer(within)
	defer timer.Stop()
	for _, p := range pending {
		select {
		case <-p.done:
			started = started || p.started
		case <-timer.C:
			return started, false
		case <-ctx.Done():
			return started, false
		}
	}
	return started, true
}
