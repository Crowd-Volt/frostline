package rn

import (
	"cmp"
	"context"
	"fmt"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/internal/sampler"
)

// A wait for a label that will not come is over when nothing on the screen moves any more: whoever asked guessed the name, and the answer is
// what the screen does say, with the command that waits on. A time that the caller gave is a limit and no duration.
//
// A script cannot read such an answer and go on. Outside an agent's shell a wait that nobody gave a time goes to its end, as it did in 0.2.0,
// whatever the screen does (Env.patient).

const (
	labelsShown   = 12 // the labels an answer names
	labelSaidMax  = 60
	labelWaitMost = 900 // seconds, of --timeout
)

// The lengths of a wait, variables so a test can lower them.
var (
	labelWait   = 60 * time.Second       // the longest, for a label nobody gave a time for
	stillEnough = 10 * time.Second       // how long a screen without the label has to stand still
	stillNear   = 2 * time.Second        // and one with a label on it that is nearly the one asked for
	stillAgain  = 200 * time.Millisecond // after a screen that moved, or an answer that came at once, as of a phone that is gone
	askEvery    = 100 * time.Millisecond // the least time between two questions to the phone, whoever of the wait asks
	endedEvery  = 2 * time.Second        // from one question whether the app has ended to the next
)

// stillFor is how long one look for the label goes on before the app's errors are looked at, and how long a screen may take to come to rest.
var stillFor = 5 * time.Second

// goesOnRx is a label of a screen that says itself that more is to come, though nothing on it may move: one of the usual first words, a loading
// anywhere, or something that is being done, with dots at its end ("Setting up your account..."). A field's "Search…" is none.
var goesOnRx = lazyre.New(`(?i)^(loading|please wait|one moment|just a moment|connecting|signing in|fetching|preparing)\b.{0,40}$` +
	`|^.{0,40}\bloading(…|\.\.\.)$|^\p{L}{2,}[^aeiou\P{L}]?ing\b.{0,40}(…|\.\.\.)$`)

// labelAsk is a wait for a label.
type labelAsk struct {
	place  placer      // names the lines of an error that the app shows
	moving func() bool // something of the app is on its way that the screen does not show (nil: nobody knows)
	label  string
	given  time.Duration // what the caller gave, 0 for nothing
	most   time.Duration // the longest it takes where they gave nothing (0: labelWait)
	after  float64       // errors up to this time in the app's log are old
}

// labelAnswer is how a wait for a label ended.
type labelAnswer struct {
	box      map[string]any // the box's own answer, of the last look for the label
	broken   *appError      // the app shows an error, so no longer wait can help
	labels   []string       // what the screen shows instead
	waited   time.Duration
	found    bool
	gone     bool // the app has ended, so no longer wait can help
	standing bool // the screen stood still
	early    bool // the screen ended it before the longest it could take
}

// patient says whether a wait for a label goes on to its end whatever the screen does: outside an agent's shell, where nobody gave it a time.
func (e *Env) patient(given time.Duration) bool { return given == 0 && !e.AgentShell }

// awaitLabel waits for a label on the phone until the screen without it stands still, at most as long as the caller said, else labelWait.
// A screen that says nothing yet, or says that more is to come, does not count as standing still, and neither does one with a spinner. An error
// that the app shows ends the wait too. A patient wait ends before its time only with the app, and then says what the screen shows.
func (e *Env) awaitLabel(ctx context.Context, ask *labelAsk) *labelAnswer {
	began, limit := time.Now(), cmp.Or(ask.given, ask.most, labelWait)
	e, patient := e.paced(), e.patient(ask.given)
	seen, stop := context.WithCancel(ctx) // the looks for the label go on until nothing more is to come
	defer stop()
	still, look := make(chan bool, 1), stillFor
	if patient {
		still <- false
		look = limit
	} else {
		go func() {
			stood := sampler.Pause(seen, askEvery) == nil && e.nothingComes(seen, ask) // the first question is the label's
			still <- stood
			stop()
		}()
	}
	over := make(chan map[string]any, 1)
	go func() {
		over <- e.appEnds(seen)
		stop()
	}()
	out := &labelAnswer{}
	// A look that is answered at once, as with an alert over the app, is not asked again in the same moment.
	_ = sampler.Until(seen, sampler.Retry, stillAgain, func(context.Context) (bool, error) {
		out.box = e.waitFor(seen, ask.label, min(limit-time.Since(began), look))
		if out.found = ok(out.box); out.found {
			return true, nil
		}
		if out.gone = hasEnded(out.box); !patient {
			out.broken = e.shownError(ctx, ask.after, ask.place)
		}
		return out.broken != nil || out.gone || time.Since(began) >= limit, nil
	})
	stop()
	said, stood := <-over, <-still // both, however it ended: nothing asks the phone any more when the caller goes on
	if said != nil && !out.found && out.broken == nil {
		out.box, out.gone = said, true
	}
	if !out.found && out.broken == nil && !out.gone {
		out.standing = stood
		out.early = out.standing && time.Since(began) < limit
		out.labels, _ = e.labels(ctx)
		out.box = e.waitFor(ctx, ask.label, 0) // it may have come with the last thing that moved
		if out.found = ok(out.box); !out.found && patient {
			out.broken = e.shownError(ctx, ask.after, ask.place)
		}
	}
	out.waited = time.Since(began)
	return out
}

// pace keeps the questions of one wait to the phone askEvery apart, so that no answer that comes at once is asked for in a circle.
type pace struct {
	next time.Time // when the next question may be asked
	mu   sync.Mutex
}

// turn waits until the caller may ask. The nil pace is that of a call that is no wait.
func (p *pace) turn(ctx context.Context) error {
	if p == nil {
		return nil
	}
	p.mu.Lock()
	wait := max(time.Until(p.next), 0)
	p.next = time.Now().Add(wait + askEvery)
	p.mu.Unlock()
	return sampler.Pause(ctx, wait) //nolint:wrapcheck // the end of the caller's own time
}

// paced is e with its questions to the phone askEvery apart.
func (e *Env) paced() *Env {
	paced := *e
	paced.CLI.pace = &pace{}
	return &paced
}

// hasEnded says whether the box's answer is that the app has ended. A wait for a label keeps the class of one whose time ran out, and says why.
func hasEnded(seen map[string]any) bool {
	return text(seen, "error") == "gone" || text(seen, "why") == "app-exited"
}

// appEnds asks the phone every endedEvery whether its app has ended, until ctx ends: the box's words for it, nil when it has not. The wait
// for a label of a box up to 0.3.0 says nothing of it: it goes on to its end (MEASURED 2026-12-25: 64 s for an app that ended after 5).
func (e *Env) appEnds(ctx context.Context) (said map[string]any) {
	if sampler.Pause(ctx, endedEvery) != nil {
		return nil
	}
	_ = sampler.Until(ctx, sampler.Retry, endedEvery, func(ctx context.Context) (bool, error) {
		said = e.appOver(ctx)
		return said != nil, nil
	})
	return said
}

// appOver is what the box says of an app that has ended, nil while the app runs or nobody can say. A look says it at once (MEASURED 2026-12-25:
// 30 ms), the status of an app that has just ended took 15.5 s.
func (e *Env) appOver(ctx context.Context) map[string]any {
	if seen, err := e.CLI.JSON(ctx, []string{"look"}, 10*time.Second); err == nil && hasEnded(seen) {
		return seen
	}
	return nil
}

// appEnded is the answer of a session whose app has ended while something of it was waited for: the box's own words and its next step.
func appEnded(box map[string]any, waited string) map[string]any {
	what := "The app ended while " + waited + " was waited for"
	if why := text(box, "message"); why != "" {
		what += ": " + cut(observe.TerminalText(why), 300)
	}
	return sayNext(map[string]any{"ok": false, "error": "gone", "session_kept": true, "message": what}, nextIn(box))
}

// nothingComes returns true once a screen without the label has stood still for stillEnough, or for stillNear with a near match of the label on
// it. It returns false when ctx ends before.
func (e *Env) nothingComes(ctx context.Context, ask *labelAsk) bool {
	return sampler.Until(ctx, sampler.Retry, stillAgain, func(ctx context.Context) (bool, error) {
		return e.stoodStill(ctx, ask), ctx.Err()
	}) == nil
}

// stoodStill looks at the screen in rounds of stillNear for as long as it stands still. It returns false as soon as the screen moves, or says that
// more is to come: the time that it has to stand still begins anew then.
func (e *Env) stoodStill(ctx context.Context, ask *labelAsk) bool {
	var last []string
	for stood := time.Duration(0); stood < stillEnough; stood += stillNear {
		calm, moved := e.calm(ctx, min(stillNear, stillEnough-stood), stillFor) // a round is short, so that a bundle that came in it ends no wait
		labels, err := e.labels(ctx)
		if !calm || err != nil || goesOn(labels) || ask.moving != nil && ask.moving() {
			return false
		}
		if moved || !sameScreen(labels, last) {
			stood, last = 0, labels
			if near, _ := e.waitFor(ctx, ask.label, 0)["near_matches"].([]any); len(near) != 0 {
				return true
			}
		}
	}
	return true
}

// goesOn says whether a screen with these labels is on its way to another one, though nothing on it moves: it shows no word at all, or one
// that says so.
func goesOn(labels []string) bool {
	words := false
	for _, label := range labels {
		if goesOnRx.MatchString(label) {
			return true
		}
		words = words || !isClock(label)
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
	seen, err := e.still(ctx, hold, more)
	return err == nil && ok(seen)
}

// still is the box's wait for a screen that stands still for hold, within hold and more.
func (e *Env) still(ctx context.Context, hold, more time.Duration) (Answer, error) {
	return e.CLI.JSON(ctx, []string{"wait", "--still", "--ms", strconv.FormatInt(hold.Milliseconds(), 10), "--timeout",
		strconv.Itoa(int((hold + more + time.Second - 1) / time.Second))}, hold+more+30*time.Second)
}

// caretWide is the most that one column of the grid is wide that the wait for a still screen looks at, in points, on any phone (16 on an iPhone 17,
// 18 on a Pro Max): a caret stands in one, the smallest spinner (20) in two. An iPad's columns are wider, so a caret there counts as movement.
const caretWide = 19

// calm says whether nothing on the phone's screen moved for all of hold, within hold and more, not even a spinner, and whether something had
// moved in this time before that. The caret of a field that has the keyboard blinks for ever and is no movement.
func (e *Env) calm(ctx context.Context, hold, more time.Duration) (calm, moved bool) {
	seen, err := e.still(ctx, hold, more)
	if err != nil || !ok(seen) || seen["still"] == false {
		return false, true
	}
	if seen["animating"] == nil {
		changes, _ := seen["changes"].(float64)
		return true, changes > 0
	}
	places, _ := seen["changing"].([]any)
	return len(places) == 1 && isCaret(places[0]), false
}

// isCaret says whether a place that keeps changing can be a caret: one column wide, and higher than wide. A dot that blinks and a thin bar that
// fills are as narrow and lie flat, and several places at once are a loader's dots: a phone has one caret.
func isCaret(raw any) bool {
	place, _ := raw.(map[string]any)
	rect, _ := place["rect"].([]any)
	if len(rect) != 4 {
		return false
	}
	width, _ := rect[2].(float64)
	height, _ := rect[3].(float64)
	return width <= caretWide && height > width
}

// missing says in one sentence that label is not there, and what is.
func (a *labelAnswer) missing(label string) string {
	why := fmt.Sprintf("in %d s", wholeSeconds(a.waited))
	what := fmt.Sprintf("The app is open, but no %q came on its screen %s.", label, why)
	if a.standing {
		what = fmt.Sprintf("The app is open and its screen stands still; no %q on it.", label)
	}
	if said := sayLabels(a.labels); said != "" {
		what += " On the screen: " + said + "."
	}
	return what
}

// ended says why the wait was over before the limit that the caller gave it, "" where it was not.
func (a *labelAnswer) ended(limit time.Duration, near string) string {
	if !a.early || !a.standing {
		return ""
	}
	why := "nothing on this screen moves any more"
	if near != "" {
		why = fmt.Sprintf("%q is nearly the label asked for", observe.TerminalText(near))
	}
	return fmt.Sprintf(" The wait ended after %d s and not after %d, as %s.", wholeSeconds(a.waited), wholeSeconds(limit), why)
}

func wholeSeconds(d time.Duration) int { return int(d.Round(time.Second) / time.Second) }

// sayLabels names what a screen shows, the clock left out: "Fern, Email address, Continue".
func sayLabels(labels []string) string {
	var said []string
	for _, label := range labels {
		if isClock(label) {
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

// near is the label on the screen that is nearest to the one asked for, "" for none.
func (a *labelAnswer) near() string {
	near, _ := a.box["near_matches"].([]any)
	if len(near) == 0 {
		return ""
	}
	first, _ := near[0].(string)
	return first
}

// notReady is the answer of a session that runs and does not show the label asked for: what the box said of its near ones, the sentence with
// what is there, and the next step: this `rn up` with a near label, or the wait that goes on to its end. A near label that only holds the one
// asked for ("Welcome to Fern", for "Fern") may be the words of a first screen: the wait goes on for the label that was asked for then.
func (a *labelAnswer) notReady(o *Options) map[string]any {
	near, _ := a.box["near_matches"].([]any)
	other, on, limit := a.near(), waitOn(o.WaitFor, o.LabelWait), cmp.Or(o.LabelWait, labelWait)
	with := *o
	with.WaitFor = other
	next, hint := nextstep.Step{}, "wait for a label that is there; one that comes late is waited for with frostline wait LABEL --timeout SECONDS"
	switch there := nextstep.Frostline(upWords(&with, o.Port)...); {
	case other != "" && holds(other, o.WaitFor):
		next, hint = on.Or(there), "it waits on for the label you named; the other command is for the one that is there"
	case other != "":
		next, hint = there.Or(on), "wait for a label that is there; the other command waits on for the one you named"
	case a.early || o.LabelWait > 0:
		next, hint = on, waitsOn
	}
	return map[string]any{"ok": false, "error": "not-ready", "session_kept": true, "message": a.missing(o.WaitFor) + a.ended(limit, other),
		"app_ready": map[string]any{"ok": false, "error": "not-visible", "near_matches": append([]any{}, near...), "visible": append([]string{}, a.labels...)},
		"next":      next.Hint(hint)}
}

// waitsOn is the hint of waitOn.
const waitsOn = "it waits on for that label, also on a screen that stands still; or wait for a label that is there"

// holds says whether label is a part of near and not all of it, letters large or small and the spaces as they come.
func holds(near, label string) bool {
	plain := func(s string) string { return strings.ToLower(strings.Join(strings.Fields(s), " ")) }
	near, label = plain(near), plain(label)
	return near != label && strings.Contains(near, label)
}

// waitOn is the wait for label that goes on to its end whatever the screen does, as long as the caller gave the one before it.
func waitOn(label string, given time.Duration) nextstep.Step {
	words := []string{"wait", "--timeout", strconv.Itoa(wholeSeconds(cmp.Or(given, labelWait)))}
	if strings.HasPrefix(label, "-") {
		words = append(words, "--")
	}
	return nextstep.Frostline(append(words, label)...)
}
