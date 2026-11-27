package lforward

import (
	"net"
	"sync"
	"sync/atomic"
	"time"
)

// What one forward may hold on this machine at a time: a hostile app or box must not be able to make this machine open
// thousands of connections to the target or queue memory without bound.
const (
	QueueCap  = 64 << 20 // bytes waiting to be written, summed over every connection of one forward
	MaxOpen   = 128
	OpenRate  = 50 // new connections per second
	OpenBurst = 100
)

// Budget is one forward's share of memory and connection starts.
type Budget struct {
	at     time.Time
	cap    int64
	rate   float64
	tokens float64
	burst  float64
	queued int64
	mu     sync.Mutex
}

// NewBudget returns the limits a forward has.
func NewBudget(queueCap int64, rate, burst float64) *Budget {
	return &Budget{cap: queueCap, rate: rate, burst: burst, tokens: burst, at: time.Now()}
}

// Add counts n more (or fewer) queued bytes and reports whether the total is still within the cap.
func (b *Budget) Add(n int64) bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.queued += n
	return b.queued <= b.cap
}

// MayOpen takes one connection start from the rate, if there is one.
func (b *Budget) MayOpen() bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	now := time.Now()
	b.tokens = min(b.burst, b.tokens+now.Sub(b.at).Seconds()*b.rate)
	b.at = now
	if b.tokens < 1 {
		return false
	}
	b.tokens--
	return true
}

// Pipe is one carried connection: target socket to DATA frames, frames to the target socket. A pipe whose queue passes the
// budget is closed, and the box is told.
type Pipe struct {
	conn    net.Conn
	mux     *Mux
	budget  *Budget
	done    func(*Pipe)
	cond    *sync.Cond
	queue   [][]byte // a nil entry is the end of what the device sends
	mu      sync.Mutex
	qbytes  int64
	Sent    atomic.Int64 // bytes written to the target
	Got     atomic.Int64 // bytes read from the target
	ID      uint32
	rxDone  bool
	txDone  bool
	closed  bool
	started bool
	told    bool // the box has been sent CLOSE
}

// NewPipe wraps an open connection to the target; done runs once when the pipe has ended.
func NewPipe(mux *Mux, id uint32, conn net.Conn, budget *Budget, done func(*Pipe)) *Pipe {
	p := &Pipe{mux: mux, ID: id, conn: conn, budget: budget, done: done}
	p.cond = sync.NewCond(&p.mu)
	return p
}

// Start begins carrying bytes, after OPENED has been sent.
func (p *Pipe) Start() {
	p.mu.Lock()
	if p.started || p.closed {
		p.mu.Unlock()
		return
	}
	p.started = true
	p.mu.Unlock()
	go p.fromTarget()
	go p.toTarget()
}

// tellClose tells the box this connection is over, once however many paths end it.
func (p *Pipe) tellClose() {
	p.mu.Lock()
	again := p.told
	p.told = true
	p.mu.Unlock()
	if !again {
		_ = p.mux.Send(FrameClose, p.ID, nil)
	}
}

func (p *Pipe) fromTarget() {
	buf := make([]byte, chunkSize)
	for {
		n, err := p.conn.Read(buf)
		if n > 0 {
			p.Got.Add(int64(n))
			if sendErr := p.mux.Send(FrameData, p.ID, buf[:n]); sendErr != nil {
				p.Close()
				return
			}
		}
		if err != nil {
			break
		}
	}
	if err := p.mux.Send(FrameEOF, p.ID, nil); err != nil {
		p.Close()
		return
	}
	p.mu.Lock()
	p.rxDone = true
	both := p.txDone
	p.mu.Unlock()
	if both {
		p.Close()
	}
}

func (p *Pipe) toTarget() {
	for {
		p.mu.Lock()
		for len(p.queue) == 0 && !p.closed {
			p.cond.Wait()
		}
		if p.closed && len(p.queue) == 0 {
			p.mu.Unlock()
			break
		}
		data := p.queue[0]
		p.queue = p.queue[1:]
		p.qbytes -= int64(len(data))
		p.mu.Unlock()
		p.budget.Add(-int64(len(data)))
		if data == nil {
			if tcp, ok := p.conn.(interface{ CloseWrite() error }); ok {
				_ = tcp.CloseWrite()
			}
			break
		}
		if _, err := p.conn.Write(data); err != nil {
			p.tellClose()
			p.Close()
			return
		}
		p.Sent.Add(int64(len(data)))
	}
	p.mu.Lock()
	p.txDone = true
	both := p.rxDone
	p.mu.Unlock()
	if both {
		p.Close()
	}
}

// Feed queues what the device sent; a nil slice is its end of the stream. A queue past the budget closes the pipe.
func (p *Pipe) Feed(data []byte, end bool) {
	p.mu.Lock()
	if p.closed {
		p.mu.Unlock()
		return
	}
	if end {
		p.queue = append(p.queue, nil)
		p.cond.Signal()
		p.mu.Unlock()
		return
	}
	p.queue = append(p.queue, data)
	p.qbytes += int64(len(data))
	within := p.budget.Add(int64(len(data)))
	p.cond.Signal()
	p.mu.Unlock()
	if !within {
		p.tellClose()
		p.Close()
	}
}

// Close ends the pipe at once and gives its queue back to the budget.
func (p *Pipe) Close() {
	p.mu.Lock()
	if p.closed {
		p.mu.Unlock()
		return
	}
	p.closed = true
	if p.qbytes > 0 {
		p.budget.Add(-p.qbytes)
	}
	p.queue, p.qbytes = nil, 0
	p.cond.Broadcast()
	p.mu.Unlock()
	_ = p.conn.Close() // a goroutine blocked in Read ends with it
	p.done(p)
}
