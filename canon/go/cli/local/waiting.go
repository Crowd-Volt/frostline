package local

import (
	"context"
	"fmt"
	"io"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/status"
	"frostline/internal/sampler"
)

// What a person sees of an `up` before the core has answered. The core starts with the first command, and after the machine was
// off it reads a cold disk first: `up` showed nothing for 23 to 32 s (12-23, a disk of 500 operations a second), then a clock
// that began at 0. The core's own progress (service/verbs/lifecycle/progress.go) takes over with its first answer.
const (
	waitShown   = time.Second            // an answer that comes sooner is worth no line
	waitDraw    = 200 * time.Millisecond // between two draws on a terminal
	waitQuiet   = 15 * time.Second       // off a terminal: the first line, then one every waitEvery, as the core's progress
	waitEvery   = 10 * time.Second
	waitTold    = 5 * time.Second // from here on a terminal keeps a line that says how long it was
	justBooted  = 5 * time.Minute
	bootReason  = "the machine was just switched on"
	waitSpinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
)

type coreWait struct {
	begun, last time.Time
	w           io.Writer
	frame       int
	tty, booted bool
	drawn       bool
}

// sayWaiting tells the caller of an `up`, on its stderr, that it waits for the core, until the returned func is called; a second
// call of that does nothing.
func sayWaiting(ctx context.Context, call *wire.Call, stderr io.Writer) (stop func()) {
	if call.Verb != "up" || stderr == nil || call.Env["FROSTLINE_NO_PROGRESS"] != "" {
		return func() {}
	}
	up := machineUp()
	wait := &coreWait{begun: time.Now(), w: stderr, tty: call.TTY.Stderr && call.Output != wire.OutputJSON, booted: up > 0 && up < justBooted}
	ctx, end := context.WithCancel(ctx)
	ended := make(chan struct{})
	go func() {
		defer close(ended)
		sampler.Heartbeat(ctx, sampler.Progress, waitDraw, func() { wait.look(time.Now()) })
	}()
	return sync.OnceFunc(func() {
		end()
		<-ended
		wait.done(time.Now())
	})
}

func (c *coreWait) look(now time.Time) {
	elapsed := now.Sub(c.begun)
	why := ""
	if c.booted {
		why = ", " + bootReason
	}
	if c.tty {
		if elapsed < waitShown {
			return
		}
		spinner := []rune(waitSpinner)
		c.frame++
		c.drawn = true
		_, _ = fmt.Fprintf(c.w, "\r\x1b[K  %c Waiting for Frostline%s · %s", spinner[c.frame%len(spinner)], why, status.HumanTime(elapsed.Seconds()))
		return
	}
	if elapsed < waitQuiet || (!c.last.IsZero() && now.Sub(c.last) < waitEvery) {
		return
	}
	c.last = now
	_, _ = fmt.Fprintf(c.w, "frostline up: waiting for Frostline%s, %s so far\n", why, status.HumanTime(elapsed.Seconds()))
}

// done clears the line. After a long wait a terminal keeps one that says so: the core's clock begins at its first answer.
func (c *coreWait) done(now time.Time) {
	if !c.drawn {
		return
	}
	_, _ = fmt.Fprint(c.w, "\r\x1b[K")
	if waited := now.Sub(c.begun); waited >= waitTold {
		why := ""
		if c.booted {
			why = ": " + bootReason
		}
		_, _ = fmt.Fprintf(c.w, "  Frostline took %s to answer%s\n", status.HumanTime(waited.Seconds()), why)
	}
}
