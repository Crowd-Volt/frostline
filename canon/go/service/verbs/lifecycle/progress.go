package lifecycleverbs

import (
	"fmt"
	"io"
	"strings"
	"time"

	"frostline/domain/status"
)

// What a person sees while `up` waits (frostline_core.up_progress_line and the terminal's stage line). On a terminal one line,
// redrawn at every look; off one, a line on stderr once the launch has taken longer than progressQuiet and then every
// progressEvery. The JSON on stdout is untouched; stderr is no contract.
const (
	progressQuiet = 15 * time.Second
	progressEvery = 10 * time.Second
)

var spinner = []string{"⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"} //nolint:gochecknoglobals // a fixed table

type launchProgress struct {
	begun, last time.Time
	w           io.Writer
	app, place  string
	frame       int
	tty, drawn  bool
	uncached    bool
}

func newLaunchProgress(w io.Writer, tty bool, app string, now time.Time) *launchProgress {
	if w == nil {
		return nil
	}
	return &launchProgress{w: w, tty: tty, app: app, begun: now}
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
	if p != nil && p.drawn {
		_, _ = fmt.Fprint(p.w, "\r\x1b[K")
	}
}
