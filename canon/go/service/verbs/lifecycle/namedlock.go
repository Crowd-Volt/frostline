package lifecycleverbs

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"sync"
	"time"

	"frostline/service"
)

// lockReserve is the part of a call's time that a wait for a named lock leaves for the answer: the wait ends that long before
// the call's deadline (a quarter of what is left, when less than four times it is), so the caller hears which call holds the
// lock. A wait that ran to the deadline itself would be answered by the pipeline's settle instead, which cannot tell that
// nothing was started (service/pipeline.go). down leaves its reserve the same way (down.go).
const lockReserve = time.Second

// namedLocks are locks by name, made on first use and forgotten when nobody holds or waits for them. A wait for one ends before
// the caller's deadline, or when its context ends, and then names the call that holds it: a second relaunch of a device used
// to wait on a plain mutex past its own deadline, up to the first one's 300 s.
type namedLocks struct {
	locks map[string]*namedLock
	mu    sync.Mutex
}

// namedLock is one name's lock, read and written under namedLocks.mu: whether it is held, by which call and since when, how
// many calls wait for it, and a channel closed when it is let go.
type namedLock struct {
	since   time.Time
	freed   chan struct{}
	holder  string
	waiters int
	held    bool
}

// HeldError is a wait for a named lock that ended while another call held it: What is the lock, as its message names it, and
// Holder had held it for Held when the wait ended. Cause is context.DeadlineExceeded when the call's deadline was near, else the
// error of the context that ended it (a cancel).
type HeldError struct {
	Cause        error
	What, Holder string
	Held         time.Duration
}

func (e *HeldError) Error() string {
	why := "this call's deadline was near, so it stopped waiting"
	if !errors.Is(e.Cause, context.DeadlineExceeded) {
		why = "this call was cancelled while it waited"
	}
	return fmt.Sprintf("%s is held by %s (for %.0f s); %s", e.What, cmp.Or(e.Holder, "another call"), e.Held.Seconds(), why)
}

func (e *HeldError) Unwrap() error { return e.Cause }

// lock takes key's lock for holder (a call, as holderOf names it), and answers what lets it go: letting it go twice panics, as
// a sync.Mutex does, since a second let-go would free the lock under a later holder. A wait ends lockReserve before ctx's
// deadline, or when ctx ends, with a *HeldError that names the lock as what.
func (n *namedLocks) lock(ctx context.Context, key, what, holder string) (func(), error) {
	var near <-chan time.Time
	if end, bounded := ctx.Deadline(); bounded {
		left := time.Until(end)
		t := time.NewTimer(max(0, left-min(lockReserve, left/4)))
		defer t.Stop()
		near = t.C
	}
	n.mu.Lock()
	defer n.mu.Unlock()
	if n.locks == nil {
		n.locks = map[string]*namedLock{}
	}
	l := n.locks[key]
	if l == nil {
		l = &namedLock{freed: make(chan struct{})}
		n.locks[key] = l
	}
	for l.held {
		freed := l.freed
		l.waiters++
		n.mu.Unlock()
		var ended error
		select {
		case <-freed:
		case <-near:
			ended = context.DeadlineExceeded
		case <-ctx.Done():
			ended = ctx.Err()
		}
		n.mu.Lock()
		l.waiters--
		if ended != nil && l.held {
			err := &HeldError{What: what, Holder: l.holder, Held: time.Since(l.since), Cause: ended}
			n.forget(key, l)
			return nil, err
		}
	}
	l.held, l.holder, l.since = true, holder, time.Now()
	let := false
	return func() {
		n.mu.Lock()
		defer n.mu.Unlock()
		if let {
			panic("named lock " + key + " let go twice") //nolint:forbidigo // a caller's bug, as sync.Mutex's unlock of an unlocked mutex; the pipeline recovers a handler's panic and logs it
		}
		let = true
		l.held, l.holder, l.since = false, "", time.Time{}
		close(l.freed)
		l.freed = make(chan struct{})
		n.forget(key, l)
	}, nil
}

// forget drops key's lock once nobody holds or waits for it (fork tries up to 64 names per call). Called under n.mu.
func (n *namedLocks) forget(key string, l *namedLock) {
	if !l.held && l.waiters == 0 && n.locks[key] == l {
		delete(n.locks, key)
	}
}

// holderOf names a call for the error of one that waits on its lock.
func holderOf(c *service.Request) string {
	if c.RequestID == "" {
		return fmt.Sprintf("another %s call", c.Verb)
	}
	return fmt.Sprintf("%s call %s", c.Verb, c.RequestID)
}
