package observeverbs

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"math"
	"slices"
	"strconv"
	"time"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

func flag(b *bool) bool { return b != nil && *b }

// quote is json.dumps of a string: ASCII only, as the Python CLI writes the labels in its sentences. Never for a word of a command:
// that is observe.ShellQuote.
func quote(s string) string {
	var out bytes.Buffer
	observe.WritePyString(&out, s)
	return out.String()
}

// waitFor waits until a label is on screen (or, with --gone, until it is not) and answers with its node. Its timeout is app time.
func (v *Verbs) waitFor(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "wait")
	args, ok := service.TypedArguments(c.Args).(*schema.WaitArgs)
	if !ok {
		return r.failed(fail("usage", "invalid wait arguments")), nil
	}
	obs, refused, ok := v.opened(ctx, c, r, "wait")
	if !ok {
		return refused, nil
	}
	if hold := obs.Scene(ctx); hold != ports.SceneShown {
		return r.failed(inBackground(hold)), nil
	}
	w := &waiter{run: r, obs: obs, args: args, label: deref(args.Label), gone: flag(args.Gone), contains: flag(args.Contains)}
	answer, failed := w.wait(ctx)
	if failed != nil {
		return r.failed(failed), nil
	}
	if err := obs.Check(ctx); err != nil {
		return r.failed(readFailure(err)), nil
	}
	if err := c.Commit(); err != nil {
		return service.Reply{}, service.FailCode(wire.CodeDenied, "wait authorization changed")
	}
	return r.finish(answer), nil
}

type waiter struct {
	run      *run
	obs      ports.Observer
	args     *schema.WaitArgs
	evidence *observe.ActionEvidence
	typed    *observe.ActionEvidence
	watch    *observe.WaitWatch
	tw       *treeWait
	label    string
	timeout  float64
	gone     bool
	contains bool
}

// onceRead bounds the single screen read of `wait LABEL --timeout 0`.
const onceRead = 5 * time.Second

// stalled is the read still unanswered when the wait's time ran out.
type stalled struct{ read *ports.ReadError }

func (w *waiter) wait(ctx context.Context) (*object, *service.Failure) {
	r, clock := w.run, w.run.clock
	timeout, f := r.duration(w.args.Timeout, 10, "--timeout", true, false)
	if f != nil {
		return nil, f
	}
	w.timeout = timeout
	n := float64(r.scale)
	t0 := clock.Now()
	deadline := t0.Add(time.Duration(timeout * n * float64(time.Second)))
	missing := "no visible node labelled"
	if flag(w.args.New) {
		if w.gone {
			return nil, fail("usage", "--new checks for an appearing label, so it cannot be combined with --gone")
		}
		w.evidence = w.lastAction(ctx)
		if w.evidence == nil || w.evidence.Before == nil {
			return nil, fail("expectation", "no pre-action tree is available to check for a new label").WithStep(nextstep.Frostline("look"))
		}
		missing = "no new visible node labelled"
	} else if !w.gone {
		if last := w.lastAction(ctx); last != nil && last.Kind == "type" {
			w.typed = last
		}
	}
	w.tw = newTreeWait(w.obs, clock, 250*time.Millisecond)
	w.tw.deadline = deadline
	if timeout == 0 {
		w.tw.deadline = t0.Add(onceRead * time.Duration(r.scale)) // the one read needs time of its own: bounded by "now" it is never made
	}
	if !w.gone && w.evidence == nil { // a label that is there; "gone" and "new" are said of a whole screen
		w.tw.reader = readerNumber(clock.Now())
	}
	base := clock.Now()
	w.watch = observe.NewWaitWatch(nil, func() float64 { return clock.Now().Sub(base).Seconds() })
	var stall *stalled
	seen, echoOnly := false, false
	var look, screen ports.Screen // the last read, and the last one from the top (treeWait.top)
	haveScreen := false
	watched, stop := w.obs.App().While(ctx)
	defer stop()
	for {
		if end := endedApp(ctx, &watched, w.obs); end != nil {
			return nil, w.appEnded(end, tenths(clock.Now().Sub(t0).Seconds()/n), screen.Nodes)
		}
		if !haveScreen || clock.Now().Before(deadline) {
			read, err := w.tw.read(watched, false, false)
			switch {
			case err == nil:
				look, screen, haveScreen, stall = read, w.tw.top, true, nil
			case ports.AppIsGone(ctx, watched):
				continue
			case !isTimeout(err):
				return nil, readFailure(err)
			default:
				var typed *ports.ReadError
				if errors.As(err, &typed) && typed.Kind == ports.ReadStalled {
					stall = &stalled{read: typed}
				}
				// A read the observer did not answer is "not seen yet", not the end of the wait: a cold launch of a large app keeps
				// its main thread busy for 10 s and more, and the wait reads again until its own time is up (ci-proof-01 F3).
				if clock.Now().Before(deadline) {
					_ = clock.Wait(watched, min(w.tw.period, deadline.Sub(clock.Now())))
					if ctx.Err() != nil {
						return nil, fail("timeout", "the wait was cancelled").With("polls", encode(w.tw.reads)).With("checks", encode(w.tw.checks))
					}
					continue
				}
			}
		}
		var nodes, candidates []observe.Node
		if haveScreen {
			nodes, candidates = screen.Nodes, look.Nodes
		}
		if w.evidence != nil {
			candidates = observe.FreshNodes(candidates, w.evidence)
		}
		hits := observe.MatchNodes(candidates, w.label, w.contains)
		echoOnly = false
		if len(hits) != 0 && w.typed != nil && w.typed.TypedScope != nil {
			upright := observe.ToInterface(look.Nodes, &look.Geometry, look.Orientation)
			kept := hits[:0:0]
			for _, i := range hits {
				if i >= len(candidates) {
					continue
				}
				node := observe.ToInterface([]observe.Node{candidates[i]}, &look.Geometry, look.Orientation)
				if !observe.IsTypedEcho(&node[0], w.typed, w.label, w.contains, upright) {
					kept = append(kept, i)
				}
			}
			echoOnly = len(kept) == 0
			hits = kept
		}
		polls := w.tw.reads
		failedLabel, failedName, failedOn := w.watch.See(nodes)
		seen = seen || len(hits) != 0
		waited := math.Round(clock.Now().Sub(t0).Seconds()/n*10) / 10
		want := observe.PyRepr(w.label)
		if w.gone {
			want += " to go"
		}
		visible := observe.VisibleNames(nodes, 40)
		hint := w.watch.AlertHints(nodes)
		if len(hint) == 0 {
			w.watch.CheckedAlert = nil
		}
		builtin := ""
		for _, h := range hint {
			if observe.IsFailureLabel(h.Name) {
				builtin = h.Name
				break
			}
		}
		if failedOn || builtin != "" || len(hint) != 0 && !slices.Equal(hint, w.watch.CheckedAlert) {
			alerts, appeared, line, step := w.alertExtra(ctx, nodes, deadline)
			w.watch.CheckedAlert = hint
			if failedOn || builtin != "" || len(alerts) != 0 {
				blocker := builtin
				if failedOn {
					blocker = failedName
				}
				reason := fmt.Sprintf("%s is on screen", observe.PyRepr(blocker))
				if len(alerts) != 0 {
					reason = line
				}
				out := fail("expectation", fmt.Sprintf("stopped waiting for %s after %.1f s: %s", want, waited, reason)).With("waited_s", encode(py(waited))).With("stopped_early", encode(true)).With("alerts", encode(orEmpty(alerts))).With("appeared", encode(appeared)).With("visible", encode(visible)).With("polls", encode(polls)).With("checks", encode(w.tw.checks))
				if step.IsZero() {
					step = nextstep.Frostline("look")
				}
				out.Step = step
				if blocker != "" {
					out.Set("failed_on", encode(blocker))
				}
				if failedOn {
					out.Set("fail_if", encode(failedLabel))
				}
				return nil, out
			}
		}
		if len(hits) != 0 && !w.gone {
			if w.evidence != nil && w.evidence.Unread != "" && !flag(w.args.AllowUnread) {
				return nil, w.notNew()
			}
			return w.found(candidates, hits, &look, polls), nil
		}
		if haveScreen && w.gone && len(hits) == 0 && (screen.Cut == nil || flag(w.args.AllowUnread)) {
			return w.goneAnswer(&screen, seen, polls), nil
		}
		if !clock.Now().Before(deadline) {
			return nil, w.timedOut(ctx, nodes, haveScreen, treeCut(haveScreen, &screen), stall, echoOnly, missing, visible, polls, deadline)
		}
		w.tw.pause(watched, deadline.Sub(clock.Now()))
		if ctx.Err() != nil {
			return nil, fail("timeout", "the wait was cancelled").With("polls", encode(polls)).With("checks", encode(w.tw.checks))
		}
	}
}

func isTimeout(err error) bool {
	var read *ports.ReadError
	return errors.As(err, &read) && read != nil && (read.Kind == ports.ReadStalled || read.Kind == ports.ReadTimedOut)
}

func treeCut(have bool, screen *ports.Screen) *observe.TreeCut {
	if !have {
		return nil
	}
	return screen.Cut
}

func orEmpty(alerts []observe.Alert) []observe.Alert {
	if alerts == nil {
		return []observe.Alert{}
	}
	return alerts
}

func (w *waiter) lastAction(ctx context.Context) *observe.ActionEvidence {
	body := w.obs.LastAction(ctx)
	if body == nil {
		return nil
	}
	evidence, ok := observe.ParseActionEvidence(body)
	if !ok {
		return nil
	}
	return evidence
}

// alertExtra is the alerts on screen for a wait's answer (from one read of every view, else the labelled tree the wait holds), the
// labels that came while it waited, and the sentence and next step they explain; those are empty when nothing explains the wait.
func (w *waiter) alertExtra(ctx context.Context, nodes []observe.Node, deadline time.Time) (alerts []observe.Alert, appeared []observe.Appeared, line string, step nextstep.Step) {
	readCtx, cancel := context.WithDeadline(ctx, deadline.Add(time.Second))
	defer cancel()
	if all, err := w.obs.Read(readCtx, true); err == nil {
		alerts = observe.ScreenAlerts(all.Nodes)
	} else {
		alerts = observe.ScreenAlerts(nodes)
	}
	appeared = w.watch.Appeared(nodes)
	var errorsOnScreen []string
	for _, a := range appeared {
		if observe.IsErrorWords(a.Label) {
			errorsOnScreen = append(errorsOnScreen, quote(a.Label))
		}
	}
	switch {
	case len(alerts) != 0:
		step = nextstep.Frostline("look").Hint("read the alert, then answer it: a longer wait cannot help while it is up")
		if buttons := alerts[len(alerts)-1].Buttons; len(buttons) != 0 && nextstep.IsName(buttons[0]) {
			step = step.Or(nextstep.Frostline("tap", buttons[0]))
		}
		return alerts, appeared, "an alert is on screen: " + observe.AlertLine(alerts), step
	case len(errorsOnScreen) != 0:
		return alerts, appeared, "this came on screen while waiting: " + joinMax(errorsOnScreen, 3, " / "),
			nextstep.Frostline("look").Hint("read what the app says: a longer wait will not help if that is an error")
	}
	return alerts, appeared, "", step
}

func joinMax(items []string, limit int, sep string) string {
	out := ""
	for i, item := range items[:min(len(items), limit)] {
		if i != 0 {
			out += sep
		}
		out += item
	}
	return out
}

// found is the answer of a label that is on screen: the node, in interface points.
func (w *waiter) found(candidates []observe.Node, hits []int, screen *ports.Screen, polls int) *object {
	picked := make([]observe.Node, 0, len(hits))
	for _, index := range hits {
		if index < len(candidates) {
			picked = append(picked, candidates[index])
		}
	}
	if len(picked) == 0 {
		return newObject().set("ok", true).set("label", w.label).set("polls", polls).set("checks", w.tw.checks).set("matches", 0)
	}
	picked = observe.ToInterface(picked, &screen.Geometry, screen.Orientation)
	h := &picked[0]
	for i := len(picked) - 1; i >= 0; i-- {
		if picked[i].Synthetic == "hosted" {
			h = &picked[i]
			break
		}
	}
	var label any
	if name := firstNonEmpty(h.Label, h.Text); name != "" {
		label = name
	}
	node := newObject().set("i", h.ID).set("label", label).set("c", pyList(h.Center)).set("f", pyList(h.Frame)).
		set("cls", h.Class).set("button", h.Button)
	out := newObject().set("ok", true).set("label", w.label).set("polls", polls).set("checks", w.tw.checks).set("node", node).
		set("matches", len(hits))
	if w.evidence != nil {
		out.set("new_since", w.evidence.Kind) // --new: the input whose screen was the baseline (a wait is never one)
		if w.evidence.Unread != "" {
			out.set("note", "of the screen before the last action, "+w.evidence.Unread+", so the label may be an old one ("+observe.AllowUnread+" accepts that)")
		}
	}
	return out
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v != "" {
			return v
		}
	}
	return ""
}

func (w *waiter) goneAnswer(screen *ports.Screen, seen bool, polls int) *object {
	answer := newObject().set("ok", true).set("label", w.label).set("gone", true).set("seen", seen).set("polls", polls).set("checks", w.tw.checks)
	note := ""
	if !seen {
		note = "label was never seen"
		answer.set("note", note)
	}
	if screen.Cut != nil {
		if note != "" {
			note += "; "
		}
		answer.set("truncated", true).set("note", note+acceptedUnread(screen.Cut))
	}
	return answer
}

// again is the same wait with other options.
func (w *waiter) again(options ...string) nextstep.Step {
	words := containsOption(w.contains)
	if w.gone {
		words = append([]string{"--gone"}, words...)
	}
	if w.evidence != nil {
		words = append([]string{"--new"}, words...)
	}
	return observe.Asking("wait", w.label, append(words, options...)...)
}

// notNew is the failure of wait --new whose label is on the screen, when the screen before the last input was not read whole.
func (w *waiter) notNew() *service.Failure {
	contains := containsOption(w.contains)
	return fail("expectation", fmt.Sprintf("cannot say that %s is new: of the screen before the last action, %s", observe.PyRepr(w.label), w.evidence.Unread)).
		With("new_since", encode(w.evidence.Kind)).With("truncated", encode(true)).
		WithStep(observe.Asking("wait", w.label, contains...).Hint("it is on the screen now").Or(w.again(observe.AllowUnread)).
			Hint(observe.AllowUnread + " takes it for new"))
}

// acceptedUnread is what an answer that a label is gone says when a part of the screen was not read and the caller accepted that.
func acceptedUnread(cut *observe.TreeCut) string {
	return cut.Unread() + ", so the label may still be there (" + observe.AllowUnread + " accepts that)"
}

// appEnded is the failure of a wait whose app ended: with the class of one whose time ran out, since neither got what it waited for.
func (w *waiter) appEnded(end *ports.AppEnd, waited float64, nodes []observe.Node) *service.Failure {
	wanted := observe.PyRepr(w.label) + " cannot come any more"
	if w.gone {
		wanted = "nothing of it is on the screen any more, " + observe.PyRepr(w.label) + " neither"
	}
	f := fail("timeout", endedText(end, waited)+"; "+wanted).With("waited_s", encode(py(waited))).With("stopped_early", encode(true)).
		With("polls", encode(w.tw.reads)).With("checks", encode(w.tw.checks)).With("visible", encode([]string{}))
	if last := observe.VisibleNames(nodes, 40); len(last) != 0 {
		f.Set("last_visible", encode(last)) // the last screen that was read, while the app still ran
	}
	return withEnd(f, end)
}

// timedOut is the failure of a wait whose time ran out.
func (w *waiter) timedOut(ctx context.Context, nodes []observe.Node, read bool, cut *observe.TreeCut, stall *stalled, echoOnly bool, missing string,
	visible []string, polls int, deadline time.Time) *service.Failure {
	alerts, appeared, line, step := w.alertExtra(ctx, nodes, deadline)
	more := newObject()
	if len(alerts) != 0 || len(appeared) != 0 {
		more.set("alerts", orEmpty(alerts)).set("appeared", appeared)
	}
	if stall != nil {
		cut = nil // the read that did not answer is the reason
	}
	if cut != nil {
		more.set("truncated", true)
	}
	if stall != nil {
		line, step = w.stallReply(stall, line, step)
		more.set("read_state", stall.read.State).set("queued_ms", queuedMS(stall.read)).set("waited_ms", int64(math.Round(stall.read.WaitedMS)))
	}
	if w.evidence != nil {
		more.set("new_since", w.evidence.Kind)
	}
	timeout := w.timeout
	suffix := ""
	if line != "" {
		suffix = "; " + line
	}
	longer := w.longer()
	if w.gone {
		what := observe.PyRepr(w.label) + " is still on screen"
		if read && len(observe.MatchNodes(nodes, w.label, w.contains)) == 0 {
			what = "cannot say that " + observe.PyRepr(w.label) + " is gone"
			if cut != nil {
				suffix = "; " + cut.Unread() + suffix
			}
			if cut != nil && step.IsZero() {
				step = cut.GoneStep(w.again)
			}
		}
		if step.IsZero() {
			step = w.again("--timeout", longer).Or(observe.SeeScreen()).Hint("a longer wait, or a picture of the screen to see why")
		}
		out := fail("timeout", fmt.Sprintf("%s after %.1f s%s", what, timeout, suffix)).With("polls", encode(polls)).With("checks", encode(w.tw.checks))
		copyFields(out, more)
		return out.WithStep(step)
	}
	if echoOnly && line == "" {
		line, step = typedFailure()
		more.set("typed_echo_only", true)
		suffix = "; " + line
	}
	var near []string
	var spelled nextstep.Step
	if w.evidence == nil && step.IsZero() {
		near, spelled = observe.LabelHints(nodes, w.label, w.contains)
	}
	if step.IsZero() && cut != nil {
		step = cut.SearchStep(w.label)
	}
	if step.IsZero() {
		step = spelled
	}
	if step.IsZero() {
		step = nextstep.Frostline("look")
		if w.evidence == nil {
			step = observe.Asking("wait", w.label, "--contains", "--timeout", longer).Or(tapDrawn(w.label))
		}
	}
	didYouMean := ""
	if len(near) != 0 {
		didYouMean = " Did you mean " + observe.PyRepr(near[0]) + "?"
	}
	kind, after := "timeout", fmt.Sprintf(" after %.1f s", timeout)
	if timeout == 0 && stall == nil && read {
		kind, after = "not-found", "" // --timeout 0 asks the screen once: it was read and has no such node
	}
	out := fail(kind, fmt.Sprintf("%s %s%s%s%s%s", missing, observe.PyRepr(w.label), after, cut.But(), suffix, didYouMean)).With("polls", encode(polls)).With("checks", encode(w.tw.checks)).With("visible", encode(visible))
	copyFields(out, more)
	if len(near) != 0 {
		out.Set("near_matches", encode(near))
	}
	return out.WithStep(step)
}

// longer is a longer time for the same wait, in seconds.
func (w *waiter) longer() string { return strconv.Itoa(int(math.Max(2*w.timeout, 10))) }

func queuedMS(read *ports.ReadError) any {
	if !read.HasQueued {
		return nil
	}
	return int64(math.Round(read.QueuedMS))
}

func copyFields(f *service.Failure, from *object) {
	for _, key := range from.keys {
		f.Set(key, encode(from.values[key]))
	}
}

func typedFailure() (line string, step nextstep.Step) {
	return "the only match is the text just typed into the input field, which a wait does not count",
		nextstep.Frostline("look").Hint("what the app shows in answer; then wait for one of those labels")
}

// stallReply is the sentence and next step of a wait that ended with its read still unanswered: the wait did not see the screen, so
// "no visible node" alone would say the label is missing when the app never answered.
func (w *waiter) stallReply(stall *stalled, line string, step nextstep.Step) (string, nextstep.Step) {
	why := stallFailure(stall.read).Message
	if line != "" {
		line += "; " + why
	} else {
		line = why
	}
	switch stall.read.State {
	case "queued", "walking":
		step = w.again("--timeout", w.longer()).Or(nextstep.Frostline("relaunch")).
			Hint("a longer wait; if reads keep timing out, relaunch restarts the app and keeps its data")
	case "blocked":
		step = observe.StallStep(stall.read.State)
	}
	return line, step
}
