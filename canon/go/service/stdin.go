package service

import (
	"errors"
	"io"
	"sync"
)

// MaxStdinBacklog bounds what a call's stdin may hold that its handler has not read yet. The connection's frame reader
// never waits on the handler: stdin frames are queued here, and a caller that outruns its handler past this bound has its
// call cancelled, so cancel, disconnect and sender checks are always read.
const MaxStdinBacklog = 16 << 20

var errStdinBacklog = errors.New("stdin backlog exceeded")

// stdinQueue is a call's stdin: the frame reader pushes without blocking, the handler reads.
type stdinQueue struct {
	cond   *sync.Cond
	chunks [][]byte
	held   int
	mu     sync.Mutex
	eof    bool
	closed bool
}

func newStdinQueue() *stdinQueue {
	q := &stdinQueue{}
	q.cond = sync.NewCond(&q.mu)
	return q
}

// push queues b. It never blocks. It refuses data after stdin_eof (a protocol misuse) and past MaxStdinBacklog.
func (q *stdinQueue) push(b []byte) error {
	q.mu.Lock()
	defer q.mu.Unlock()
	switch {
	case q.closed:
		return io.ErrClosedPipe
	case q.eof:
		return errors.New("stdin after stdin_eof")
	case q.held+len(b) > MaxStdinBacklog:
		return errStdinBacklog
	}
	if len(b) > 0 {
		q.chunks = append(q.chunks, append([]byte(nil), b...))
		q.held += len(b)
		q.cond.Broadcast()
	}
	return nil
}

// closeWrite is stdin_eof.
func (q *stdinQueue) closeWrite() {
	q.mu.Lock()
	q.eof = true
	q.cond.Broadcast()
	q.mu.Unlock()
}

// close ends the queue for both sides (the call ended).
func (q *stdinQueue) close() {
	q.mu.Lock()
	q.closed = true
	q.chunks, q.held = nil, 0
	q.cond.Broadcast()
	q.mu.Unlock()
}

// Read is the handler's side: it waits for data, stdin_eof or the end of the call.
func (q *stdinQueue) Read(p []byte) (int, error) {
	q.mu.Lock()
	defer q.mu.Unlock()
	for len(q.chunks) == 0 && !q.eof && !q.closed {
		q.cond.Wait()
	}
	if len(q.chunks) == 0 {
		return 0, io.EOF
	}
	n := copy(p, q.chunks[0])
	if n == len(q.chunks[0]) {
		q.chunks = q.chunks[1:]
	} else {
		q.chunks[0] = q.chunks[0][n:]
	}
	q.held -= n
	return n, nil
}
