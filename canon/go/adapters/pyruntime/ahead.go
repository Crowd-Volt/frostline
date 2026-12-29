package pyruntime

import (
	"context"
	"io"
	"slices"
	"sync"

	"frostline/ports"
)

// A step that stands ready is a process of the wrapper that has loaded the runtime's code and waits for its request: a step that
// launches an app spends 90 ms of its processor on that alone, at the start of every launch. It has read only the kit's own files
// (frostline_guard.stand_ahead); everything of the device, the box and the call it reads after its request. It serves the one call
// with the same words and the same environment, and no other: one that differs in anything gets a process of its own.

// AheadEnv marks a step that stands ready; only the core sets it.
const AheadEnv = "FROSTLINE_STEP_AHEAD"

// aheadMax is the most steps that stand ready at once, over all devices: each holds 16 MiB.
const aheadMax = 4

// aheadStep is one of them.
type aheadStep struct {
	*process
	argv, environ []string
}

// aheadSteps are the steps that stand ready, the oldest first.
type aheadSteps struct {
	steps []*aheadStep
	mu    sync.Mutex
}

// takeAhead is the oldest step for argv and environ that still runs (nil: none), which no longer stands ready then. One for the
// same words with another environment ends: the call those words were awaited for has come.
func (r *Runner) takeAhead(argv, environ []string) *process {
	r.ahead.mu.Lock()
	defer r.ahead.mu.Unlock()
	var taken *process
	r.ahead.steps = slices.DeleteFunc(r.ahead.steps, func(s *aheadStep) bool {
		if taken != nil || !slices.Equal(s.argv, argv) {
			return false
		}
		if s.runs() && slices.Equal(s.environ, environ) {
			taken = s.process
		} else {
			go r.end(s)
		}
		return true
	})
	return taken
}

// runs says whether the process has not ended.
func (s *aheadStep) runs() bool {
	select {
	case err := <-s.exited:
		s.exited <- err // for end
		return false
	default:
		return true
	}
}

// end ends a step that nobody asked: its standard input ends with no request, and it leaves by itself.
func (r *Runner) end(s *aheadStep) {
	_ = s.stdin.Close()
	ctx, cancel := context.WithTimeout(context.Background(), KillGrace)
	defer cancel()
	_, _ = r.untilExit(ctx, s.process)
}

func (r *Runner) aheadEnviron(req *Request) []string {
	environ := append(r.Environ(req), AheadEnv+"=1")
	slices.Sort(environ)
	return environ
}

// Prepare has n steps ready for argv and env, started now when they are not there yet.
func (r *Runner) Prepare(argv []string, env map[string]string, n int) {
	req := &Request{Env: env, Argv: argv, Output: "json", Step: true}
	environ := r.aheadEnviron(req)
	r.ahead.mu.Lock()
	defer r.ahead.mu.Unlock()
	for _, s := range r.ahead.steps {
		if slices.Equal(s.argv, argv) && slices.Equal(s.environ, environ) && s.runs() {
			n--
		}
	}
	for ; n > 0; n-- {
		out, errs := &later{}, &later{}
		p, err := r.start(req, environ, out, errs, true)
		if err != nil {
			return // the call starts its own, and says what is wrong
		}
		p.out, p.errs = out, errs
		r.ahead.steps = append(r.ahead.steps, &aheadStep{process: p, argv: slices.Clone(argv), environ: environ})
	}
	for len(r.ahead.steps) > aheadMax {
		go r.end(r.ahead.steps[0])
		r.ahead.steps = r.ahead.steps[1:]
	}
}

// Dismiss ends the steps that stand ready for argv.
func (r *Runner) Dismiss(argv []string) {
	r.ahead.mu.Lock()
	defer r.ahead.mu.Unlock()
	r.ahead.steps = slices.DeleteFunc(r.ahead.steps, func(s *aheadStep) bool {
		if !slices.Equal(s.argv, argv) {
			return false
		}
		go r.end(s)
		return true
	})
}

// Preparer is a CLI that can have a step ready before it is asked for (Runner).
type Preparer interface {
	Prepare(argv []string, env map[string]string, n int)
	Dismiss(argv []string)
}

// Prepare implements ports.StepsAhead.
func (r Runtime) Prepare(as ports.RunAs, n int) {
	if p, ok := r.CLI.(Preparer); ok {
		p.Prepare(stepArgv(as, "_runtime", "up", nil, as.Solo), as.Env, n)
	}
}

// Dismiss implements ports.StepsAhead.
func (r Runtime) Dismiss(as ports.RunAs) {
	if p, ok := r.CLI.(Preparer); ok {
		p.Dismiss(stepArgv(as, "_runtime", "up", nil, as.Solo))
	}
}

// later is an output whose reader is known only once the step has its call; what comes before is kept for it.
type later struct {
	to   io.Writer
	held limited
	mu   sync.Mutex
}

func (l *later) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.to != nil {
		return l.to.Write(p) //nolint:wrapcheck // the caller's own writer
	}
	return l.held.Write(p)
}

// give names the reader (nil: nobody reads) and hands it what was kept.
func (l *later) give(to io.Writer) {
	if to == nil {
		to = io.Discard
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	_, _ = to.Write(l.held.buf)
	l.held, l.to = limited{}, to
}
