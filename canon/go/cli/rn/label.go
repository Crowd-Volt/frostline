package rn

import (
	"context"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// A wait for a label that will not come is over when nothing on the screen moves any more: whoever asked guessed the name, and the answer is
// what the screen does say. A time that the caller gave is kept to its end, because they may know that a slow answer is still to come.

const (
	labelsShown   = 12 // the labels an answer names
	labelSaidMax  = 60
	labelWaitMost = 900 // seconds, of --timeout
)

// labelWait is the longest wait for a label nobody gave a time for. A variable so a test can lower it.
var labelWait = 60 * time.Second

// stillFor is how long a screen without the label has to stand still. A variable so a test can lower it.
var stillFor = 5 * time.Second

// goesOnRx is a label of a screen that says itself that more is to come, though nothing on it may move: one of the usual first words, a loading
// anywhere, or something that is being done, with dots at its end ("Setting up your account..."). A field's "Search…" is none.
var goesOnRx = regexp.MustCompile(`(?i)^(loading|please wait|one moment|just a moment|connecting|signing in|fetching|preparing)\b.{0,40}$` +
	`|^.{0,40}\bloading(…|\.\.\.)$|^\p{L}{2,}[^aeiou\P{L}]?ing\b.{0,40}(…|\.\.\.)$`)

// labelAsk is a wait for a label.
type labelAsk struct {
	place  placer      // names the lines of an error that the app shows
	moving func() bool // something of the app is on its way that the screen does not show (nil: nobody knows)
	label  string
	given  time.Duration // what the caller gave, 0 for nothing
	after  float64       // errors up to this time in the app's log are old
}

// labelAnswer is how a wait for a label ended.
type labelAnswer struct {
	box      map[string]any // the box's own answer, of the last look for the label
	broken   *appError      // the app shows an error, so no longer wait can help
	labels   []string       // what the screen shows instead
	waited   time.Duration
	found    bool
	standing bool // the screen stood still
}

// awaitLabel waits for a label on the phone: as long as the caller said, else until the screen without it stands still, at most labelWait.
// A screen that says nothing yet, or says that more is to come, does not count as standing still.
func (e *Env) awaitLabel(ctx context.Context, ask *labelAsk) *labelAnswer {
	began := time.Now()
	limit := labelWait
	if ask.given > 0 {
		limit = ask.given
	}
	out := &labelAnswer{}
	for {
		seen, stop := context.WithCancel(ctx) // a look for the label goes on until the screen stood still
		still, round := make(chan bool, 1), stillFor
		if ask.given == 0 {
			round = 2 * stillFor // an app that just opened or reloaded moves for a moment first
		}
		go func() {
			stood := ask.given == 0 && e.standsStill(seen, stillFor, stillFor)
			still <- stood
			if stood {
				stop()
			}
		}()
		out.box = e.waitFor(seen, ask.label, min(limit-time.Since(began), round))
		if out.found = ok(out.box); out.found {
			stop()
			break
		}
		out.standing = <-still
		stop()
		over := time.Since(began) >= limit || ctx.Err() != nil
		if out.broken = e.shownError(ctx, ask.after, ask.place); out.broken != nil {
			break
		}
		if !out.standing && !over {
			continue
		}
		out.labels, _ = e.labels(ctx)
		if !over && (ask.moving != nil && ask.moving() || goesOn(out.labels)) {
			continue
		}
		out.box = e.waitFor(ctx, ask.label, 0) // it may have come with the last thing that moved
		out.found = ok(out.box)
		break
	}
	out.waited = time.Since(began)
	return out
}

// goesOn says whether a screen with these labels is on its way to another one, though nothing on it moves: it shows no word at all, or one
// that says so.
func goesOn(labels []string) bool {
	words := false
	for _, label := range labels {
		if goesOnRx.MatchString(label) {
			return true
		}
		words = words || !clockRx.MatchString(label)
	}
	return !words
}

// waitFor is the box's wait for label, as an answer whatever happens.
func (e *Env) waitFor(ctx context.Context, label string, limit time.Duration) map[string]any {
	seconds := strconv.Itoa(int((limit + time.Second - 1) / time.Second))
	seen, err := e.CLI.JSON(ctx, []string{"wait", label, "--timeout", seconds}, limit+30*time.Second)
	if err != nil {
		return map[string]any{"ok": false, "message": err.Error()}
	}
	return seen
}

// standsStill says whether the phone's screen did not change for all of hold, within hold and more. The status bar is not looked at, and a
// spinner is a change (`wait --still`).
func (e *Env) standsStill(ctx context.Context, hold, more time.Duration) bool {
	seen, err := e.CLI.JSON(ctx, []string{"wait", "--still", "--ms", strconv.FormatInt(hold.Milliseconds(), 10), "--timeout",
		strconv.Itoa(int((hold + more + time.Second - 1) / time.Second))}, hold+more+30*time.Second)
	return err == nil && ok(seen)
}

// missing says in one sentence that label is not there, and what is.
func (a *labelAnswer) missing(label string) string {
	why := fmt.Sprintf("in %d s", int(a.waited.Round(time.Second)/time.Second))
	what := fmt.Sprintf("The app is open, but no %q came on its screen %s.", label, why)
	if a.standing {
		what = fmt.Sprintf("The app is open and its screen stands still; no %q on it.", label)
	}
	if said := sayLabels(a.labels); said != "" {
		what += " On the screen: " + said + "."
	}
	return what
}

// sayLabels names what a screen shows, the clock left out: "Fern, Email address, Continue".
func sayLabels(labels []string) string {
	var said []string
	for _, label := range labels {
		if clockRx.MatchString(label) {
			continue
		}
		if len(said) == labelsShown {
			said = append(said, "…")
			break
		}
		said = append(said, strings.TrimRight(cut(observe.TerminalText(label), labelSaidMax), "."))
	}
	return strings.Join(said, ", ")
}

// notReady is the answer of a session that runs and does not show the label asked for: what the box said of its near ones, the sentence with
// what is there, and one next step: this `rn up` with a near label.
func (a *labelAnswer) notReady(o *Options) map[string]any {
	near, _ := a.box["near_matches"].([]any)
	next := nextstep.Step{}
	if len(near) > 0 {
		if other, isText := near[0].(string); isText {
			with := *o
			with.WaitFor = other
			next = nextstep.Frostline(upWords(&with, o.Port)...)
		}
	}
	return map[string]any{"ok": false, "error": "not-ready", "session_kept": true, "message": a.missing(o.WaitFor),
		"app_ready": map[string]any{"ok": false, "error": "not-visible", "near_matches": append([]any{}, near...), "visible": append([]string{}, a.labels...)},
		"next":      next.Hint("wait for a label that is there; one that comes late gets its time with --timeout SECONDS")}
}

// clockRx is the status bar's clock; the space before PM is often U+202F, which \s is not.
var clockRx = regexp.MustCompile(`^[0-9]{1,2}:[0-9]{2}([\s\x{00A0}\x{202F}]?[AP]M)?$`)
