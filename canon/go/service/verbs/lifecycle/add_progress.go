package lifecycleverbs

import (
	"context"
	"fmt"
	"io"
	"strings"
	"sync"
	"time"

	"frostline/domain/status"
	"frostline/internal/sampler"
)

// What a person sees while `app add` works (the dogfood of 12-14: a first add said nothing for 28 s, 9 s of it the first
// launch). The add's steps run in this call and its answer comes at the end, so a heartbeat (sampler.Progress) looks at the
// step it is on: nothing
// for a quick add (addQuiet), then on a terminal one line, redrawn; off one, a line on stderr when the step changes and every
// progressEvery. The answer on stdout is untouched; stderr is no contract.
const (
	addQuiet = 2 * time.Second
	addTick  = 250 * time.Millisecond
)

const (
	stepCopy  = "Copying the app in"
	stepFile  = "Checking the app and filing it"
	stepWarm  = "First launch of this build (done once)"
	stepReady = "Preparing it for launch"
)

type addProgress struct {
	begun  time.Time
	last   time.Time
	w      io.Writer
	cancel context.CancelFunc
	now    func() time.Time
	gone   chan struct{}
	step   string
	said   string
	app    string
	frame  int
	mu     sync.Mutex
	tty    bool
	drawn  bool
}

// newAddProgress is the progress of one add; start runs its heartbeat. A nil writer has none, and a nil progress does nothing.
func newAddProgress(w io.Writer, tty bool, app string, now func() time.Time) *addProgress {
	if w == nil {
		return nil
	}
	return &addProgress{w: w, tty: tty, app: app, now: now, begun: now()}
}

func (p *addProgress) start(ctx context.Context) *addProgress {
	if p == nil {
		return nil
	}
	ctx, cancel := context.WithCancel(ctx)
	p.cancel, p.gone = cancel, make(chan struct{})
	go func() {
		defer close(p.gone)
		sampler.Heartbeat(ctx, sampler.Progress, addTick, func() { p.look(p.now()) })
	}()
	return p
}

// at says which step the add is on.
func (p *addProgress) at(step string) {
	if p == nil {
		return
	}
	p.mu.Lock()
	p.step = step
	p.mu.Unlock()
}

// look draws one look at the step taken at now.
func (p *addProgress) look(now time.Time) {
	if p == nil {
		return
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	elapsed := now.Sub(p.begun)
	if p.step == "" || elapsed < addQuiet {
		return
	}
	if p.tty {
		p.frame++
		p.drawn = true
		_, _ = fmt.Fprintf(p.w, "\r\x1b[K  %s Adding %s  %s · %s", spinner[p.frame%len(spinner)], p.app, p.step, status.HumanTime(elapsed.Seconds()))
		return
	}
	if p.step == p.said && now.Sub(p.last) < progressEvery {
		return
	}
	p.said, p.last = p.step, now
	_, _ = fmt.Fprintf(p.w, "frostline app add: %s, %s so far\n", strings.ToLower(p.step[:1])+p.step[1:], status.HumanTime(elapsed.Seconds()))
}

// done stops the ticker and clears the terminal line the answer is about to replace.
func (p *addProgress) done() {
	if p == nil {
		return
	}
	if p.cancel != nil {
		p.cancel()
		<-p.gone
		p.cancel = nil
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.drawn {
		_, _ = fmt.Fprint(p.w, "\r\x1b[K")
		p.drawn = false
	}
}
