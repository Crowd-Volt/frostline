//go:build linux

package run

import (
	"context"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"time"
)

// warmFor is how long a warm worker is kept before it is replaced: with RunMS left of its life it can still take any run.
const warmFor = time.Duration(LifeMS-RunMS) * time.Millisecond

// The pool's depth follows the session's demand and the box. A warm worker waits blocked (no CPU) and holds about 17 MB;
// workers start one after another, so a burst of runs back to back finds only the workers already warm. A session keeps the
// box's least (3, or fewer on a box that keeps fewer); one that took more runs in the last warmWindow keeps as many as it took,
// up to the box's most (boxWarm). A sparse session does not start workers it would only kill unused when they age out (warmFor).
const warmWindow = 10 * time.Minute

const (
	// warmWorkerBytes is a warm worker's memory: 16.4 to 16.8 MB on a lab (MEASURED 12-16).
	warmWorkerBytes = 17 << 20
	// warmShare is the share of the box's memory one session's warm workers may hold: 1/200, about 80 MB on a 16 GB box.
	warmShare = 200
)

// boxWarm is the most warm workers a session keeps on a box of cpus CPUs and memory bytes: one per CPU and warmShare of its
// memory, at least 2 and at most 12. A 4 CPU, 16 GB box keeps 4.
func boxWarm(cpus int, memory uint64) int {
	byMemory := int(min(memory/warmShare/warmWorkerBytes, 12)) // #nosec G115 -- at most 12
	return min(12, max(2, min(cpus, byMemory)))
}

// boxMemory is the memory this process may use: the box's, or less when a cgroup it is in holds less.
func boxMemory() uint64 {
	memory := uint64(0)
	if raw, err := os.ReadFile("/proc/meminfo"); err == nil {
		for _, line := range strings.Split(string(raw), "\n") {
			if fields := strings.Fields(line); len(fields) >= 2 && fields[0] == "MemTotal:" {
				if kb, err := strconv.ParseUint(fields[1], 10, 64); err == nil {
					memory = kb << 10
				}
			}
		}
	}
	raw, err := os.ReadFile("/proc/self/cgroup")
	if err != nil {
		return memory
	}
	path, found := strings.CutPrefix(strings.TrimSpace(string(raw)), "0::")
	for found && path != "" && path != "/" && !strings.Contains(path, "\n") {
		limit, err := os.ReadFile("/sys/fs/cgroup" + filepath.Join(path, "memory.max")) // #nosec G304 -- this process's own cgroups
		if err == nil {
			if bytes, err := strconv.ParseUint(strings.TrimSpace(string(limit)), 10, 64); err == nil && (memory == 0 || bytes < memory) {
				memory = bytes
			}
		}
		path = filepath.Dir(path)
	}
	return memory
}

// Pool keeps warm workers for a session (frostline mcp): started, contained, compiled and with the prelude evaluated ahead of
// the next execute, and started again in the background after each run takes one. A one-shot `frostline run` uses no pool.
type Pool struct {
	start   func(goru, prelude string) (*Worker, error)
	filling chan struct{} // closed when the fill in flight is done; nil when none is
	goru    string
	prelude string      // the prelude the next workers are started with: the last one a run asked for
	ready   []*Worker   // oldest first
	takes   []time.Time // the last most takes
	least   int         // the depth of a quiet session
	most    int         // the depth of a busy one (boxWarm)
	mu      sync.Mutex
	closed  bool // the session ended: a fill that lands now is killed, and none starts
}

// depth is how many warm workers the session keeps now: its takes in the last warmWindow, between least and most. p.mu is held.
func (p *Pool) depth(now time.Time) int {
	recent := 0
	for _, at := range p.takes {
		if now.Sub(at) < warmWindow {
			recent++
		}
	}
	return min(p.most, max(p.least, recent))
}

// NewPool keeps warm workers of the kit's frostline-goru at path goru.
func NewPool(goru string) *Pool {
	most := boxWarm(min(runtime.NumCPU(), runtime.GOMAXPROCS(0)), boxMemory())
	return &Pool{goru: goru, start: Start, least: min(3, most), most: most}
}

// Fill starts warm workers with prelude in the background, one after another, until the session's depth are ready, unless a
// fill is in flight.
func (p *Pool) Fill(prelude string) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.prelude = prelude
	if len(p.ready) >= p.depth(time.Now()) || p.filling != nil || p.closed {
		return
	}
	done := make(chan struct{})
	p.filling = done
	go p.fill(done)
}

func (p *Pool) fill(done chan struct{}) {
	defer close(done)
	for {
		p.mu.Lock()
		prelude := p.prelude
		p.mu.Unlock()
		w, err := p.start(p.goru, prelude)
		p.mu.Lock()
		closed, stale := p.closed, prelude != p.prelude // a run asked for another prelude while this one started
		if !closed && !stale && err == nil && w != nil {
			p.ready = append(p.ready, w)
		}
		more := !closed && err == nil && len(p.ready) < p.depth(time.Now())
		if !more {
			p.filling = nil
		}
		p.mu.Unlock()
		if (closed || stale) && w != nil {
			w.Kill() // no warm worker outlives Close, and none of a prelude no run asks for is kept
		}
		if !more {
			return
		}
	}
}

// Take hands the oldest warm worker started with prelude to one run and starts the next. A worker that ended, that is too old
// to hold a whole run, or that holds another prelude (the kit changed) is killed and replaced; with none ready, it waits for the
// fill in flight or starts one itself.
func (p *Pool) Take(ctx context.Context, prelude string) (*Worker, error) {
	p.mu.Lock()
	p.takes = append(p.takes, time.Now())
	if len(p.takes) > p.most {
		p.takes = p.takes[len(p.takes)-p.most:]
	}
	p.mu.Unlock()
	for range 2 {
		w, filling := p.pop(prelude)
		if w != nil {
			p.Fill(prelude)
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
	w, err := p.start(p.goru, prelude)
	p.Fill(prelude)
	return w, err
}

// pop takes the oldest ready worker that can still hold a run of prelude, killing the ones that ended, aged out or hold another
// prelude, and returns the fill in flight.
func (p *Pool) pop(prelude string) (*Worker, chan struct{}) {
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
		if w.Age() > warmFor || w.Prelude() != prelude {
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
