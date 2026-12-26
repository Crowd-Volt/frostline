package local

import (
	"context"
	"fmt"
	"io"
	"sync"
	"sync/atomic"
	"time"

	"frostline/api/wire"
	"frostline/domain/status"
	"frostline/internal/sampler"
)

// What a person sees of an `up` before the core has answered. The core starts with the first command, and after the machine was
// off it reads a cold disk first: `up` showed nothing for 23 to 32 s (12-23, four starts, each after a boot), then a clock
// that began at 0. The core's own progress (service/verbs/lifecycle/progress.go) takes over with its first answer. The reason is
// said only when it is known: the machine came up a short while ago, and the core has not been ready since.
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
	ask         func() // asks once, beside the line, if the boot is the reason
	frame       int
	mu          sync.Mutex // the line is drawn by the ticker, and cleared by a sentence that goes before it
	booted      atomic.Bool
	tty, drawn  bool
	told        bool // another sentence gave the reason: the boot is none beside it
}

// sayWaiting tells the caller of an `up`, on its stderr, that it waits for the core, until stop is called with whether the
// core answered; a second call of that does nothing. Another sentence for the caller meanwhile goes to said: it is printed on a
// clear line, and the wait's comes after it.
func (c *Client) sayWaiting(ctx context.Context, call *wire.Call, stderr io.Writer) (said io.Writer, stop func(answered bool)) {
	if call.Verb != "up" || stderr == nil || call.Env["FROSTLINE_NO_PROGRESS"] != "" {
		return stderr, func(bool) {}
	}
	wait := &coreWait{begun: time.Now(), w: stderr, tty: call.TTY.Stderr && call.Output != wire.OutputJSON}
	ctx, end := context.WithCancel(ctx)
	var running sync.WaitGroup
	if c.AfterBoot != nil {
		wait.ask = sync.OnceFunc(func() { running.Go(func() { wait.booted.Store(c.AfterBoot(ctx)) }) })
	}
	running.Go(func() { sampler.Heartbeat(ctx, sampler.Progress, waitDraw, func() { wait.look(time.Now()) }) })
	var once sync.Once
	return wait, func(answered bool) {
		once.Do(func() {
			end()
			running.Wait()
			wait.done(time.Now(), answered)
		})
	}
}

// Write prints a sentence of the call's own on a clear line.
func (c *coreWait) Write(sentence []byte) (int, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.told = true
	if c.drawn {
		_, _ = fmt.Fprint(c.w, "\r\x1b[K")
	}
	return c.w.Write(sentence)
}

func (c *coreWait) look(now time.Time) {
	c.mu.Lock()
	defer c.mu.Unlock()
	elapsed := now.Sub(c.begun)
	if elapsed < waitShown {
		return
	}
	if c.ask != nil {
		c.ask()
	}
	why := ""
	if c.booted.Load() && !c.told {
		why = ", " + bootReason
	}
	if c.tty {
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

// done clears the line. After a long wait for an answer a terminal keeps one that says so: the core's clock begins at its first
// answer. A core that never answered gets no such line: the error says what happened.
func (c *coreWait) done(now time.Time, answered bool) {
	if !c.drawn {
		return
	}
	_, _ = fmt.Fprint(c.w, "\r\x1b[K")
	if waited := now.Sub(c.begun); answered && waited >= waitTold {
		why := ""
		if c.booted.Load() && !c.told {
			why = ": " + bootReason
		}
		_, _ = fmt.Fprintf(c.w, "  Frostline took %s to answer%s\n", status.HumanTime(waited.Seconds()), why)
	}
}
