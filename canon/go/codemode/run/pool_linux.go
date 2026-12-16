//go:build linux

package run

import (
	"context"
	"sync"
	"time"
)

// warmFor is how long a warm worker is kept before it is replaced: with RunMS left of its life it can still take any run.
const warmFor = time.Duration(LifeMS-RunMS) * time.Millisecond

// warmDepth is how many warm workers a session keeps. Start returns at the fork, and a worker boots (scope, containment,
// compile cache) in up to about 110 ms on a lab, longer than two empty runs (46 ms each). With one or two, a run sent as the
// last one ended waited for its worker's boot; with three, each run takes a worker started two runs earlier. An idle warm
// worker holds about 14 MB.
const warmDepth = 3

// Pool keeps warmDepth warm workers for a session (frostline mcp): started, contained and compiled ahead of the next execute,
// and started again in the background after each run takes one. A one-shot `frostline run` uses no pool.
type Pool struct {
	start   func(string) (*Worker, error)
	filling chan struct{} // closed when the fill in flight is done; nil when none is
	goru    string
	ready   []*Worker // oldest first
	mu      sync.Mutex
	closed  bool // the session ended: a fill that lands now is killed, and none starts
}

// NewPool keeps warm workers of the kit's frostline-goru at path goru.
func NewPool(goru string) *Pool { return &Pool{goru: goru, start: Start} }

// Fill starts warm workers in the background, one after another, until warmDepth are ready, unless a fill is in flight.
func (p *Pool) Fill() {
	p.mu.Lock()
	defer p.mu.Unlock()
	if len(p.ready) >= warmDepth || p.filling != nil || p.closed {
		return
	}
	done := make(chan struct{})
	p.filling = done
	go p.fill(done)
}

func (p *Pool) fill(done chan struct{}) {
	defer close(done)
	for {
		w, err := p.start(p.goru)
		p.mu.Lock()
		closed := p.closed
		if !closed && err == nil && w != nil {
			p.ready = append(p.ready, w)
		}
		more := !closed && err == nil && len(p.ready) < warmDepth
		if !more {
			p.filling = nil
		}
		p.mu.Unlock()
		if closed && w != nil {
			w.Kill() // no warm worker outlives Close
		}
		if !more {
			return
		}
	}
}

// Take hands the oldest warm worker to one run and starts the next. A worker that ended, or that is too old to hold a whole
// run, is killed and replaced; with none ready, it waits for the fill in flight or starts one itself.
func (p *Pool) Take(ctx context.Context) (*Worker, error) {
	for range 2 {
		w, filling := p.pop()
		if w != nil {
			p.Fill()
			return w, nil
		}
		if filling == nil {
			break
		}
		select {
		case <-filling:
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	}
	w, err := p.start(p.goru)
	p.Fill()
	return w, err
}

// pop takes the oldest ready worker that can still hold a run, killing the ones that ended or aged out, and returns the fill
// in flight.
func (p *Pool) pop() (*Worker, chan struct{}) {
	p.mu.Lock()
	defer p.mu.Unlock()
	for len(p.ready) > 0 {
		w := p.ready[0]
		p.ready = p.ready[1:]
		select {
		case <-w.Exited():
			continue
		default:
		}
		if w.Age() > warmFor {
			w.Kill()
			continue
		}
		return w, p.filling
	}
	return nil, p.filling
}

// Close kills the warm workers, and the one a fill in flight is starting once it lands. No fill starts after it.
func (p *Pool) Close() {
	p.mu.Lock()
	ready := p.ready
	p.ready, p.closed = nil, true
	p.mu.Unlock()
	for _, w := range ready {
		w.Kill()
	}
}
