package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"sync"
	"sync/atomic"
	"time"

	"frostline/cli/arbiter"
	"frostline/internal/procfacts"
	"frostline/internal/sampler"
)

// hiddenPeerTimeout bounds one admission's question to the namespace service, a reconnect included.
const hiddenPeerTimeout = 5 * time.Second

// FactsLink is the core's one facts connection to the namespace service (frostline_nsd op_facts; root ruling 12-07, option a):
// the core admission's reading of a caller hidepid=invisible hides from the core (api/local.Hidden). The service reads every
// answer afresh on that connection and the link keeps none, so a caller that set NoNewPrivs since an earlier answer is seen with
// it on its next call.
//
// The connection is dialed at the first question and kept. When it is gone (the service restarted, ended it as idle, or it
// broke mid-question), the question is asked once more on a new connection; when that fails too, or the service refuses, the
// answer is the error and the admission refuses the caller (fail closed). "busy" is no answer about the caller: the question is asked
// again until its time is up, and only then is the caller refused. Questions are asked one at a time, but for those of View.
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
	return l.one(pid, ino, false)
}

// viewHelpers is how many connections View opens beside the link's own when it has more than one question. The service reads each
// distinct mount table (three a device, and every one of them grows with each device of the account), on one processor a connection.
const viewHelpers = 3

// View is workspace.HiddenThreads: the device threads hidepid hides from the core, with what the core's check reads of each, asked
// many at a time (arbiter.Conn.Views) and, when that is more than one question, on a few connections side by side that end with it.
// Those only help: a question one of them has no answer to is asked on the link's own connection, and what that says stands.
func (l *FactsLink) View(tasks []procfacts.Task, over []string) ([]procfacts.Seen, error) {
	questions := slices.Collect(slices.Chunk(tasks, arbiter.MaxTasks))
	answers := make([][]procfacts.Seen, len(questions))
	var next atomic.Int32
	var helpers sync.WaitGroup
	for range min(viewHelpers, len(questions)-1) {
		helpers.Go(func() { l.help(questions, answers, over, &next) })
	}
	var err error
	for i := int(next.Add(1)) - 1; i < len(questions) && err == nil; i = int(next.Add(1)) - 1 {
		answers[i], err = l.some(questions[i], over)
	}
	helpers.Wait()
	seen := make([]procfacts.Seen, 0, len(tasks))
	for i, question := range questions {
		if answers[i] == nil && err == nil {
			answers[i], err = l.some(question, over)
		}
		seen = append(seen, answers[i]...)
	}
	if err != nil {
		return nil, err
	}
	return seen, nil
}

// help answers questions nobody has taken yet on a connection of its own, until none is left or one has no answer.
func (l *FactsLink) help(questions [][]procfacts.Task, answers [][]procfacts.Seen, over []string, next *atomic.Int32) {
	ctx, cancel := context.WithTimeout(context.Background(), hiddenPeerTimeout)
	defer cancel()
	conn, err := l.dial(ctx)
	if err != nil {
		return
	}
	defer func() { _ = conn.Close() }()
	for i := int(next.Add(1)) - 1; i < len(questions); i = int(next.Add(1)) - 1 {
		got, err := conn.Views(ctx, questions[i], over)
		if err != nil {
			return
		}
		answers[i] = got
	}
}

// some is one question of View on the link's own connection. A task the service has none of the core's account for is Gone (it ended,
// or it is another account's): nothing to hold. A live task the service could not read ("unreadable") is an error for all of them, so
// the check refuses. An answer too large for one message is asked for again in halves; one task's that is too large is the error. A
// service of an older kit, which does not know the question, is asked about each task by itself, and answers its whole mount table or
// refuses.
func (l *FactsLink) some(tasks []procfacts.Task, over []string) (seen []procfacts.Seen, err error) {
	err = l.ask(func(ctx context.Context) (err error) {
		seen, err = l.conn.Views(ctx, tasks, over)
		return err //nolint:wrapcheck // the arbiter's error names the operation
	})
	switch {
	case arbiter.IsCode(err, "too-large") && len(tasks) > 1:
		var rest []procfacts.Seen
		if seen, err = l.some(tasks[:len(tasks)/2], over); err == nil {
			rest, err = l.some(tasks[len(tasks)/2:], over)
		}
		seen = append(seen, rest...)
	case arbiter.IsCode(err, "protocol"):
		seen, err = l.each(tasks)
	}
	if err != nil {
		return nil, err
	}
	return seen, nil
}

// each asks an older service about each task by itself.
func (l *FactsLink) each(tasks []procfacts.Task) ([]procfacts.Seen, error) {
	seen := make([]procfacts.Seen, len(tasks))
	for i, task := range tasks {
		facts, err := l.one(task.Pid, task.Ino, true)
		if err != nil && !arbiter.IsCode(err, "not-found") {
			return nil, err
		}
		seen[i] = procfacts.Seen{Facts: facts, Gone: err != nil}
	}
	return seen, nil
}

func (l *FactsLink) one(pid int32, ino uint64, view bool) (facts procfacts.Facts, err error) {
	err = l.ask(func(ctx context.Context) (err error) {
		facts, err = l.conn.Facts(ctx, pid, ino, view)
		return err //nolint:wrapcheck // the arbiter's error names the operation
	})
	return facts, err
}

// ask puts one question on the link's connection.
func (l *FactsLink) ask(question func(context.Context) error) error {
	ctx, cancel := context.WithTimeout(context.Background(), hiddenPeerTimeout)
	defer cancel()
	l.mu.Lock()
	defer l.mu.Unlock()
	var lastErr error
	busy := sampler.Doubling(sampler.Retry, 50*time.Millisecond, 500*time.Millisecond)
	for lost := 0; lost < 2; {
		if l.conn == nil {
			conn, err := l.dial(ctx)
			if err != nil {
				return fmt.Errorf("facts connection: %w", err)
			}
			l.conn = conn
		}
		err := question(ctx)
		if err == nil {
			return nil
		}
		if arbiter.IsCode(err, "not-found") || arbiter.IsCode(err, "unreadable") { // an answer: the connection stays
			return err
		}
		_ = l.conn.Close()
		l.conn = nil
		if arbiter.IsCode(err, "busy") {
			if busy.Wait(ctx) != nil {
				return err
			}
			continue
		}
		var refusal *arbiter.Refusal
		if errors.As(err, &refusal) || ctx.Err() != nil { // the service said no, or the time is up: no second ask
			return err
		}
		lost, lastErr = lost+1, err
	}
	return fmt.Errorf("facts connection lost twice: %w", lastErr)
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
