package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"time"

	"frostline/cli/arbiter"
	"frostline/internal/procfacts"
)

// hiddenPeerTimeout bounds one admission's question to the namespace service, a reconnect included.
const hiddenPeerTimeout = 5 * time.Second

// busyPause is the wait before a question that the service was too busy to take is asked again.
const busyPause = 100 * time.Millisecond

// FactsLink is the core's one facts connection to the namespace service (frostline_nsd op_facts; root ruling 12-07, option a):
// the core admission's reading of a caller hidepid=invisible hides from the core (api/local.Hidden). The service reads every
// answer afresh on that connection and the link keeps none, so a caller that set NoNewPrivs since an earlier answer is seen with
// it on its next call.
//
// The connection is dialed at the first question and kept. When it is gone (the service restarted, ended it as idle, or it
// broke mid-question), the question is asked once more on a new connection; when that fails too, or the service refuses, the
// answer is the error and the admission refuses the caller (fail closed). "busy" is no answer about the caller: the question is asked
// again until its time is up, and only then is the caller refused. Questions are asked one at a time.
type FactsLink struct {
	dial func(context.Context) (*arbiter.Conn, error)
	conn *arbiter.Conn
	mu   sync.Mutex
}

// NewFactsLink is a link to the service at its default socket; it dials at the first question.
func NewFactsLink() *FactsLink {
	return &FactsLink{dial: func(ctx context.Context) (*arbiter.Conn, error) { return arbiter.Dial(ctx, "") }}
}

// Facts is api/local.Hidden: the facts of the core account's own process pid, named by its pidfs inode.
func (l *FactsLink) Facts(pid int32, ino uint64) (procfacts.Facts, error) {
	return l.ask(pid, ino, false)
}

// View is workspace.HiddenThreads: a device thread hidepid hides from the core, with what the core's check reads of it. found is
// false when the service has no such task of the core's account (it ended, or it is another account's): nothing to hold. A live
// task the service could not read ("unreadable") is an error, so the check refuses.
func (l *FactsLink) View(tid int32, ino uint64) (procfacts.Facts, bool, error) {
	facts, err := l.ask(tid, ino, true)
	if arbiter.IsCode(err, "not-found") {
		return procfacts.Facts{}, false, nil
	}
	return facts, err == nil, err
}

func (l *FactsLink) ask(pid int32, ino uint64, view bool) (procfacts.Facts, error) {
	ctx, cancel := context.WithTimeout(context.Background(), hiddenPeerTimeout)
	defer cancel()
	l.mu.Lock()
	defer l.mu.Unlock()
	var lastErr error
	for lost := 0; lost < 2; {
		if l.conn == nil {
			conn, err := l.dial(ctx)
			if err != nil {
				return procfacts.Facts{}, fmt.Errorf("facts connection: %w", err)
			}
			l.conn = conn
		}
		facts, err := l.conn.Facts(ctx, pid, ino, view)
		if err == nil {
			return facts, nil
		}
		if arbiter.IsCode(err, "not-found") || arbiter.IsCode(err, "unreadable") { // an answer: the connection stays
			return procfacts.Facts{}, err //nolint:wrapcheck // the arbiter's error names the operation
		}
		_ = l.conn.Close()
		l.conn = nil
		if arbiter.IsCode(err, "busy") {
			select {
			case <-ctx.Done():
				return procfacts.Facts{}, err //nolint:wrapcheck // the arbiter's error names the operation
			case <-time.After(busyPause):
				continue
			}
		}
		var refusal *arbiter.Refusal
		if errors.As(err, &refusal) || ctx.Err() != nil { // the service said no, or the time is up: no second ask
			return procfacts.Facts{}, err //nolint:wrapcheck // the arbiter's error names the operation
		}
		lost, lastErr = lost+1, err
	}
	return procfacts.Facts{}, fmt.Errorf("facts connection lost twice: %w", lastErr)
}

// Close ends the connection (the core's shutdown; tests).
func (l *FactsLink) Close() {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.conn != nil {
		_ = l.conn.Close()
		l.conn = nil
	}
}
