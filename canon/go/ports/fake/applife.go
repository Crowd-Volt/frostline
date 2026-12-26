package fake

import (
	"context"
	"sync"
	"time"

	"frostline/ports"
)

// AppLife is a ports.AppLife whose app a test ends (Finish) and starts again (Restart). The zero value is an app that runs. A watch has
// ended when Finish returns, so a test on a fake clock does not race it.
type AppLife struct {
	watches map[int]context.CancelFunc
	end     ports.AppEnd
	mu      sync.Mutex
	next    int
	ended   bool
}

// Finish ends the app, with what is known of how.
func (l *AppLife) Finish(end ports.AppEnd) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.ended, l.end = true, end
	for _, cancel := range l.watches {
		cancel()
	}
}

// Restart puts another launch in the place of an app that has ended.
func (l *AppLife) Restart() {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.ended, l.end = false, ports.AppEnd{}
}

// Open is how many watches have not been stopped.
func (l *AppLife) Open() int {
	l.mu.Lock()
	defer l.mu.Unlock()
	return len(l.watches)
}

// While is ports.AppLife's.
func (l *AppLife) While(ctx context.Context) (watched context.Context, stop func()) {
	watched, cancel := context.WithCancel(ctx)
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.watches == nil {
		l.watches = map[int]context.CancelFunc{}
	}
	if l.ended {
		cancel()
	}
	l.next++
	mine := l.next
	l.watches[mine] = cancel
	return watched, func() {
		cancel()
		l.mu.Lock()
		defer l.mu.Unlock()
		delete(l.watches, mine)
	}
}

// End is ports.AppLife's.
func (l *AppLife) End(context.Context, time.Duration) (ports.AppEnd, bool) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.end, l.ended
}
