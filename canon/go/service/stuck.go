package service

import (
	"context"
	"errors"
	"os"
	"runtime/pprof"
	"strings"
	"time"

	"frostline/internal/sampler"
)

// A core is stuck when it had its turns for a minute (12 ticks, 5 s apart) and its own locks did not come free in that time.
const (
	stuckPeriod = 5 * time.Second
	stuckTicks  = 12
)

// EndWhenStuck ends the process, with every goroutine's stack in its log, once the server is stuck; systemd starts it again. The
// unit's WatchdogSec cannot tell a stuck core from one that gets no CPU, so it is long, and only for a process that does not run.
func (s *Server) EndWhenStuck(ctx context.Context) {
	if err := sampler.Stuck(ctx, sampler.Stalled, stuckPeriod, stuckTicks, s.turn); !errors.Is(err, sampler.ErrStuck) {
		return
	}
	var dump strings.Builder
	_ = pprof.Lookup("goroutine").WriteTo(&dump, 2)
	s.cfg.Log.Error("the core is stuck and ends", "goroutines", dump.String())
	os.Exit(1) // not Stop, and no deferred close: what they wait for may be what is stuck
}

// turn returns once it has held each lock that every call takes: while one of them is never given back no call is answered, and
// turn does not return either.
func (s *Server) turn() {
	s.State()
	s.devices.Len()
	s.box.mu.Lock()
	_ = s.box.total // to have had the lock is the whole question
	s.box.mu.Unlock()
}
