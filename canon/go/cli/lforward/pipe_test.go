package lforward

import (
	"bytes"
	"net"
	"sync"
	"testing"
	"time"
)

// syncBuf collects the frames a pipe sends.
type syncBuf struct {
	buf bytes.Buffer
	mu  sync.Mutex
}

func (b *syncBuf) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *syncBuf) frames(t *testing.T) []Frame {
	t.Helper()
	b.mu.Lock()
	defer b.mu.Unlock()
	m := NewMux(bytes.NewReader(b.buf.Bytes()), nil)
	var out []Frame
	for {
		frame, err := m.Recv()
		if err != nil {
			return out
		}
		out = append(out, frame)
	}
}

// A target that stops reading cannot make the laptop queue without bound: the queue passes the budget, the pipe closes, the
// box is told with CLOSE, and the bytes go back to the budget.
func TestAQueuePastTheBudgetClosesThePipe(t *testing.T) {
	target, far := net.Pipe() // far never reads, so every write to target blocks
	defer func() { _ = far.Close() }()
	sink := &syncBuf{}
	budget := NewBudget(1000, 50, 100)
	ended := make(chan *Pipe, 1)
	p := NewPipe(NewMux(nil, sink), 5, target, budget, func(p *Pipe) { ended <- p })
	p.Start()
	p.Feed(bytes.Repeat([]byte("x"), 600), false) // the first chunk goes to the writer, which blocks on it
	time.Sleep(20 * time.Millisecond)
	p.Feed(bytes.Repeat([]byte("y"), 600), false)
	p.Feed(bytes.Repeat([]byte("z"), 600), false) // 1200 queued: over the cap of 1000
	select {
	case <-ended:
	case <-time.After(wait):
		t.Fatal("the pipe stayed open past the budget")
	}
	closes := 0
	for _, f := range sink.frames(t) {
		if f.Type == FrameClose && f.Conn == 5 {
			closes++
		}
	}
	if closes != 1 {
		t.Fatalf("the box was told %d times", closes)
	}
	if !budget.Add(1000) {
		t.Fatal("the closed pipe kept its bytes in the budget")
	}
}

// One slow connection's queue counts against the whole forward, not just itself.
func TestQueuesOfSeveralPipesShareOneBudget(t *testing.T) {
	budget := NewBudget(1000, 50, 100)
	sink := &syncBuf{}
	var closed int
	var mu sync.Mutex
	done := func(*Pipe) { mu.Lock(); closed++; mu.Unlock() }
	var pipes []*Pipe
	for id := uint32(1); id <= 3; id++ {
		target, far := net.Pipe()
		t.Cleanup(func() { _ = far.Close() })
		p := NewPipe(NewMux(nil, sink), id, target, budget, done)
		p.Start()
		pipes = append(pipes, p)
	}
	for _, p := range pipes {
		p.Feed(bytes.Repeat([]byte("x"), 100), false) // taken by the blocked writer at once
	}
	time.Sleep(20 * time.Millisecond)
	for _, p := range pipes {
		p.Feed(bytes.Repeat([]byte("x"), 400), false) // 3 x 400 = 1200 behind the writers
	}
	mu.Lock()
	defer mu.Unlock()
	if closed == 0 {
		t.Fatal("no pipe was closed when the forward's queue passed its cap")
	}
}

func TestBudgetCountsQueuedBytes(t *testing.T) {
	b := NewBudget(1000, 50, 100)
	if !b.Add(600) || b.Add(600) {
		t.Fatal("the cap did not hold")
	}
	b.Add(-1200)
	if !b.Add(1000) || b.Add(1) {
		t.Fatal("bytes given back were not counted")
	}
}

func TestBudgetLimitsNewConnections(t *testing.T) {
	b := NewBudget(1, 1000, 3)
	for i := range 3 {
		if !b.MayOpen() {
			t.Fatalf("start %d refused inside the burst", i)
		}
	}
	if b.MayOpen() {
		t.Fatal("a start past the burst")
	}
	time.Sleep(10 * time.Millisecond) // 1000 a second: ten more tokens
	if !b.MayOpen() {
		t.Fatal("the rate did not refill")
	}
}
