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

// What a person sees while `up` waits (frostline_core.up_progress_line and the terminal's stage line). On a terminal one line,
// redrawn at every look; off one, a line on stderr once the launch has taken longer than progressQuiet and then every
// progressEvery. The JSON on stdout is untouched; stderr is no contract.
const (
	progressQuiet = 15 * time.Second
	progressEvery = 10 * time.Second
	progressDraw  = 200 * time.Millisecond // how often a step without a record redraws the terminal's line
)

var spinner = []string{"⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"} //nolint:gochecknoglobals // a fixed table

type launchProgress struct {
	begun, last time.Time
	w           io.Writer
	app, place  string
	frame       int
	mu          sync.Mutex // the line is drawn by busy's ticker, a said line and the wait
	tty, drawn  bool
	uncached    bool
	spoken      bool // the runtime says itself what the launch waits for
	inLine      bool // it waits in line for the machine, and its line goes on counting
}

func newLaunchProgress(w io.Writer, tty bool, app string, now time.Time) *launchProgress {
	if w == nil {
		return nil
	}
	return &launchProgress{w: w, tty: tty, app: app, begun: now}
}

// busy keeps the line alive over the steps before the launch has a record to read (its slot, its supervisor): after a machine was
// off they read a cold disk for many seconds, and the caller saw nothing (12-23, after a boot: 23 to 32 s). The returned
// func ends it and clears the line; a second call does nothing.
func (p *launchProgress) busy(ctx context.Context, now func() time.Time) (stop func()) {
	if p == nil {
		return func() {}
	}
	ctx, end := context.WithCancel(ctx)
	ended := make(chan struct{})
	go func() {
		defer close(ended)
		sampler.Heartbeat(ctx, sampler.Progress, progressDraw, func() { p.stepLook(now()) })
	}()
	return sync.OnceFunc(func() {
		end()
		<-ended
		p.done()
	})
}

func (p *launchProgress) stepLook(now time.Time) {
	p.mu.Lock()
	defer p.mu.Unlock()
	switch {
	case p.inLine:
		p.draw(now, "booting", "Waiting in line for the machine")
	case !p.spoken:
		p.draw(now, "booting", "")
	}
}

// waits says what a launch waits for in line. The line under it counts the seconds from there on: a sentence that stood unchanged for ten
// minutes looked like a hang.
func (p *launchProgress) waits(now time.Time, line string) {
	p.say(line)
	p.mu.Lock()
	defer p.mu.Unlock()
	p.inLine, p.place, p.last = true, "Waiting in line for the machine", now
}

// say passes on a line of the runtime's, and leaves the word to it until the launch has a record.
func (p *launchProgress) say(line string) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.clear()
	p.spoken, p.inLine = true, false
	_, _ = fmt.Fprintln(p.w, line)
}

// turn says that a launch that waited in line begins now: its seconds count from here.
func (p *launchProgress) turn(now time.Time, waited time.Duration) {
	if p == nil {
		return
	}
	p.say(fmt.Sprintf("frostline up: the machine is free after %d s in line; it starts", int(waited.Round(time.Second)/time.Second)))
	p.mu.Lock()
	defer p.mu.Unlock()
	p.begun, p.last = now, time.Time{}
}

// phase is where the launch is, in plain words, from the record's state. An uncached launch says why it is slow: the first
// launch on a fresh box spent 105 s at "Starting iOS" with nothing said (dogfood 12-14, 4 vCPU).
func phase(state string, uncached bool) string {
	switch state {
	case "booting":
		return "Preparing the device"
	case "launching":
		if uncached {
			return "Starting iOS without the shared cache (slower; often 2 min on a first launch)"
		}
		return "Starting iOS"
	case "first-ui":
		return "Starting the app"
	}
	return "Checking the install"
}

// queuePlace is an `up --queue` launch's place in line from the record's `queue` ("" once granted, or when it does not wait): counts
// only, never who holds the slots or waits.
func queuePlace(doc map[string]any) string {
	q, _ := doc["queue"].(map[string]any)
	if q == nil {
		return ""
	}
	if granted, _ := q["granted"].(bool); granted {
		return ""
	}
	held, slots := intOf(q["box_held"]), intOf(q["box_slots"])
	if pos := intOf(q["position"]); pos > 0 {
		return fmt.Sprintf("Waiting for a device slot: %s in line (%d of %d in use)", ordinal(pos), held, slots)
	}
	return fmt.Sprintf("Waiting for a device slot: your own limit is reached (%d of %d); in line once one of your devices ends",
		intOf(q["held"]), intOf(q["slots"]))
}

// queueGranted says the launch's unit was given its slot (the supervisor marks it once the worker starts, waited in line or not).
func queueGranted(doc map[string]any) bool {
	q, _ := doc["queue"].(map[string]any)
	granted, _ := q["granted"].(bool)
	return granted
}

func intOf(v any) int {
	f, _ := v.(float64)
	return int(f)
}

func ordinal(n int) string {
	suffix := "th"
	if n%100 < 11 || n%100 > 13 {
		switch n % 10 {
		case 1:
			suffix = "st"
		case 2:
			suffix = "nd"
		case 3:
			suffix = "rd"
		}
	}
	return fmt.Sprintf("%d%s", n, suffix)
}

// look draws one look at the record (state, and an `up --queue` launch's place in line) taken at now.
func (p *launchProgress) look(now time.Time, state, place string) {
	if p == nil {
		return
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	p.draw(now, state, place)
}

func (p *launchProgress) draw(now time.Time, state, place string) {
	elapsed := now.Sub(p.begun)
	where := phase(state, p.uncached)
	if place != "" {
		where = place
	}
	if p.tty {
		p.frame++
		p.drawn = true
		_, _ = fmt.Fprintf(p.w, "\r\x1b[K  %s Launching %s  %s · %s", spinner[p.frame%len(spinner)], p.app, where, status.HumanTime(elapsed.Seconds()))
		return
	}
	moved := place != p.place // a new place in line is said at once
	p.place = place
	if !moved && (elapsed < progressQuiet || (!p.last.IsZero() && now.Sub(p.last) < progressEvery)) {
		return
	}
	p.last = now
	// mid-sentence: only the first letter is lowered, so iOS stays iOS
	_, _ = fmt.Fprintf(p.w, "frostline up: %s, %s so far\n", strings.ToLower(where[:1])+where[1:], status.HumanTime(elapsed.Seconds()))
}

// done clears the terminal line the answer is about to replace.
func (p *launchProgress) done() {
	if p == nil {
		return
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	p.clear()
}

func (p *launchProgress) clear() {
	if p.drawn {
		_, _ = fmt.Fprint(p.w, "\r\x1b[K")
		p.drawn = false
	}
}
