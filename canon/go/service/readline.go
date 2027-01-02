package service

import (
	"context"
	"fmt"
	"sync"
	"time"
)

// readLines bounds what the reads that are about no device cost the box: each account runs ReadsAtOnce of them, and the next
// ones wait for a place in the order they came. Such a read is short, so the wait is a moment; a refusal would be wrong for one
// of ten agents that ask who is up at the same time. How many may wait is bounded before this, by the call's own share.
type readLines struct {
	of map[uint32]*readLine
	mu sync.Mutex
}

// readLine is one account's: its places, and how many calls hold or wait for one (at none it is forgotten).
type readLine struct {
	places chan struct{}
	calls  int
}

func newReadLines() *readLines { return &readLines{of: map[uint32]*readLine{}} }

// enter waits for one of uid's places, for wait at most, and returns what gives it back (to be called once). A refusal is the
// call's answer: nothing was sent.
func (r *readLines) enter(ctx context.Context, stopped <-chan struct{}, uid uint32, wait time.Duration) (leave func(), refused *Failure) {
	r.mu.Lock()
	line := r.of[uid]
	if line == nil {
		line = &readLine{places: make(chan struct{}, ReadsAtOnce)}
		r.of[uid] = line
	}
	line.calls++
	r.mu.Unlock()
	gone := func() {
		r.mu.Lock()
		defer r.mu.Unlock()
		if line.calls--; line.calls == 0 {
			delete(r.of, uid)
		}
	}
	over := time.NewTimer(wait)
	defer over.Stop()
	select { // senders that wait on a channel are served in the order they came
	case line.places <- struct{}{}:
		return func() { <-line.places; gone() }, nil
	case <-ctx.Done():
		refused = Fail(ClassTimeout, "the call ended while it waited behind the account's other reads; nothing was sent")
	case <-stopped:
		refused = Fail(ClassServiceRestarting, "the Frostline service is restarting; nothing was sent")
	case <-over.C:
		refused = limitRefusal("queue-full", fmt.Sprintf("this account already runs %d reads like this one; waited %s for one to end; nothing was sent", ReadsAtOnce, wait.Round(100*time.Millisecond)),
			Limit{Name: "reads", Scope: "account", Value: ReadsAtOnce, Used: ReadsAtOnce, WaitedMS: int(wait.Milliseconds())}, whenOneEnds(), "")
	}
	gone()
	return nil, refused
}
