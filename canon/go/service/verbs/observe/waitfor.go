package observeverbs

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"math"
	"slices"
	"time"

	"frostline/api/wire"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

const lastActionRecord = "last-action.json"

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

func flag(b *bool) bool { return b != nil && *b }

// quote is json.dumps of a string: ASCII only, as the Python CLI writes the labels in its sentences.
func quote(s string) string {
	var out bytes.Buffer
	observe.WritePyString(&out, s)
	return out.String()
}

// waitFor waits until a label is on screen (or, with --gone, until it is not) and answers with its node. Its timeout is app time.
func (v *Verbs) waitFor(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "wait-for")
	args, ok := service.TypedArguments(c.Args).(*schema.WaitForArgs)
	if !ok {
		return r.failed(fail("usage", "invalid wait-for arguments")), nil
	}
	obs, refused, ok := v.opened(ctx, c, r, "wait-for")
	if !ok {
		return refused, nil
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
		return service.Reply{}, service.FailCode(wire.CodeDenied, "wait-for authorization changed")
	}
	return r.finish(answer), nil
}

type waiter struct {
	run      *run
	obs      ports.Observer
	args     *schema.WaitForArgs
	evidence *observe.ActionEvidence
	typed    *observe.ActionEvidence
	watch    *observe.WaitWatch
	tw       *treeWait
	label    string
	timeout  float64
	gone     bool
	contains bool
}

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
		if flag(w.args.IncludeTyped) {
			return nil, fail("usage", "--new and --include-typed cannot be combined")
		}
		if w.gone {
			return nil, fail("usage", "--new checks for an appearing label; use --appear-within with --gone")
		}
		w.evidence = w.lastAction()
		if w.evidence == nil || w.evidence.Before == nil {
			return nil, fail("expectation", "no pre-action tree is available to check for a new label").With("next", encode("frostline look"))
		}
		missing = "no new visible node labelled"
	} else if !w.gone && !flag(w.args.IncludeTyped) {
		if last := w.lastAction(); last != nil && last.Kind == "type" {
			w.typed = last
		}
	}
	w.tw = newTreeWait(w.obs, clock, 250*time.Millisecond)
	w.tw.deadline = deadline
	base := clock.Now()
	w.watch = observe.NewWaitWatch(w.args.FailIf, func() float64 { return clock.Now().Sub(base).Seconds() })
	stopOnAlert := !flag(w.args.IgnoreAlerts)
	stillLimit, f := r.duration(w.args.StillFor, 0, "--still-for", true, false)
	if f != nil {
		return nil, f
	}
	var appearBy time.Time
	if w.args.AppearWithin != nil {
		if !w.gone {
			return nil, fail("usage", "--appear-within is for a --gone wait")
		}
		appear, f := r.duration(&schema.NumberOrText{Text: w.args.AppearWithin}, 0, "--appear-within", true, false)
		if f != nil {
			return nil, f
		}
		appearBy = t0.Add(time.Duration(appear * n * float64(time.Second)))
		if appearBy.After(deadline) {
			appearBy = deadline
		}
	}
	var stall *stalled
	seen, echoOnly := false, false
	var screen ports.Screen
	haveScreen := false
	for {
		if clock.Now().Before(deadline) {
			read, err := w.tw.read(ctx, false, false)
			switch {
			case err == nil:
				screen, haveScreen = read, true
			case clock.Now().Before(deadline) || !isTimeout(err):
				return nil, readFailure(err)
			default:
				var typed *ports.ReadError
				if errors.As(err, &typed) && typed.Kind == ports.ReadStalled {
					stall = &stalled{read: typed}
				}
			}
		}
		var nodes []observe.Node
		if haveScreen {
			nodes = screen.Nodes
		}
		candidates := nodes
		if w.evidence != nil {
			candidates = observe.FreshNodes(nodes, w.evidence)
		}
		hits := observe.MatchNodes(candidates, w.label, w.contains)
		echoOnly = false
		if len(hits) != 0 && w.typed != nil && w.typed.TypedScope != nil {
			upright := observe.ToInterface(nodes, &screen.Geometry, screen.Orientation)
			kept := hits[:0:0]
			for _, i := range hits {
				if i >= len(candidates) {
					continue
				}
				node := observe.ToInterface([]observe.Node{candidates[i]}, &screen.Geometry, screen.Orientation)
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
		var hint []observe.AlertHint
		if stopOnAlert {
			hint = w.watch.AlertHints(nodes)
		}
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
			alerts, appeared, line, next := w.alertExtra(ctx, nodes, deadline)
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
				if next == "" {
					next = "frostline look"
				}
				out.Set("next", encode(next))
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
			return w.found(candidates, hits, &screen, polls), nil
		}
		if haveScreen && w.gone && len(hits) == 0 && (seen || appearBy.IsZero()) {
			return w.goneAnswer(&screen, seen, polls), nil
		}
		if w.gone && !seen && !appearBy.IsZero() && !clock.Now().Before(appearBy) {
			return nil, fail("timeout", fmt.Sprintf("%s did not appear before the appearance deadline", observe.PyRepr(w.label))).With("seen", encode(false)).With("polls", encode(polls)).With("checks", encode(w.tw.checks)).With("visible", encode(observe.VisibleNames(nodes, 40))).With("next", encode("frostline look"))
		}
		if !clock.Now().Before(deadline) {
			return nil, w.timedOut(ctx, nodes, treeCut(haveScreen, &screen), stall, echoOnly, missing, visible, polls, deadline)
		}
		if !w.gone && stillLimit > 0 && w.tw.fresh {
			count, known := w.obs.Activity(ctx)
			var screenCount *int64
			if known {
				c := int64(count) //nolint:gosec // a presentation count
				screenCount = &c
			}
			stillS := w.watch.StillFor(nodes, screenCount) / n
			if stillS >= stillLimit {
				return nil, w.stillFailure(nodes, echoOnly, missing, visible, polls, waited, stillS)
			}
		}
		until := deadline
		if !appearBy.IsZero() && !seen {
			until = appearBy
		}
		w.tw.pause(ctx, until.Sub(clock.Now()))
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

func (w *waiter) lastAction() *observe.ActionEvidence {
	body, err := w.obs.RunFile(lastActionRecord)
	if err != nil {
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
func (w *waiter) alertExtra(ctx context.Context, nodes []observe.Node, deadline time.Time) (alerts []observe.Alert, appeared []observe.Appeared, line, next string) {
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
		next = "frostline look   (read the alert)"
		if buttons := alerts[len(alerts)-1].Buttons; len(buttons) != 0 {
			next += ", then frostline tap-label " + quote(buttons[0]) + " to answer it"
		}
		next += "; a longer wait cannot help while it is up"
		return alerts, appeared, "an alert is on screen: " + observe.AlertLine(alerts), next
	case len(errorsOnScreen) != 0:
		return alerts, appeared, "this came on screen while waiting: " + joinMax(errorsOnScreen, 3, " / "),
			"frostline look   (read what the app says); a longer wait will not help if that is an error"
	}
	return alerts, appeared, "", ""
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
		out.set("new_since", w.evidence.Kind) // --new: the input whose screen was the baseline (a wait-for is never one)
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
		note = "label was never seen; use appear_within to require a transition"
		answer.set("note", note)
	}
	if screen.Cut != nil {
		if note != "" {
			note += "; "
		}
		answer.set("truncated", true).set("note", note+"the tree was cut, so the label may be in the part that was not listed and gone is not proven: "+
			"check with frostline screenshot")
	}
	return answer
}

// timedOut is the failure of a wait whose time ran out.
func (w *waiter) timedOut(ctx context.Context, nodes []observe.Node, cut *observe.TreeCut, stall *stalled, echoOnly bool, missing string,
	visible []string, polls int, deadline time.Time) *service.Failure {
	alerts, appeared, line, next := w.alertExtra(ctx, nodes, deadline)
	more := newObject()
	if len(alerts) != 0 || len(appeared) != 0 {
		more.set("alerts", orEmpty(alerts)).set("appeared", appeared)
	}
	if stall == nil && cut != nil {
		note, _ := cut.Words()
		if line != "" {
			line += "; "
		}
		line += note
		more.set("truncated", true)
	}
	if stall != nil {
		line, next = w.stallReply(stall, line, next)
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
	longer := int(math.Max(2*timeout, 10))
	if w.gone {
		if next == "" {
			next = fmt.Sprintf("frostline wait-for %s --gone --timeout %d   (longer), or frostline screenshot to see why", quote(w.label), longer)
		}
		out := fail("timeout", fmt.Sprintf("%s is still on screen after %.1f s%s", observe.PyRepr(w.label), timeout, suffix)).With("polls", encode(polls)).With("checks", encode(w.tw.checks))
		copyFields(out, more)
		return out.With("next", encode(next))
	}
	if echoOnly && line == "" {
		line, next = typedFailure(w.label, w.contains)
		more.set("typed_echo_only", true)
		suffix = "; " + line
	}
	var near []string
	var hintNext string
	if w.evidence == nil && next == "" {
		near, hintNext = observe.LabelHints(nodes, w.label, w.contains)
	}
	if next == "" {
		next = hintNext
	}
	if next == "" {
		next = "frostline look"
		if w.evidence == nil {
			next = fmt.Sprintf("frostline wait-for %s --contains --timeout %d, or tap --text %s (OCR) if it is drawn but not in the tree", quote(w.label), longer, quote(w.label))
		}
	}
	didYouMean := ""
	if len(near) != 0 {
		didYouMean = " Did you mean " + observe.PyRepr(near[0]) + "?"
	}
	out := fail("timeout", fmt.Sprintf("%s %s after %.1f s%s%s", missing, observe.PyRepr(w.label), timeout, suffix, didYouMean)).With("polls", encode(polls)).With("checks", encode(w.tw.checks)).With("visible", encode(visible))
	copyFields(out, more)
	if len(near) != 0 {
		out.Set("near_matches", encode(near))
	}
	return out.With("next", encode(next))
}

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

func typedFailure(label string, contains bool) (line, next string) {
	next = "frostline wait-for " + quote(label)
	if contains {
		next += " --contains"
	}
	return "the only match is the text just typed into the input field; use --include-typed to accept it", next + " --include-typed"
}

// stallReply is the sentence and next step of a wait that ended with its read still unanswered: the wait did not see the screen, so
// "no visible node" alone would say the label is missing when the app never answered.
func (w *waiter) stallReply(stall *stalled, line, next string) (string, string) {
	why := stallFailure(stall.read).Message
	if line != "" {
		line += "; " + why
	} else {
		line = why
	}
	flags := ""
	if w.gone {
		flags = " --gone"
	}
	switch stall.read.State {
	case "queued", "walking":
		next = fmt.Sprintf("frostline wait-for %s%s --timeout %d   (longer: %s); %s", quote(w.label), flags, int(math.Max(2*w.timeout, 10)), why, relaunchAdvice)
	case "blocked":
		next = "frostline relaunch (restarts the app, keeps its data); the app's main thread has not started two reads in a row"
	}
	return line, next
}

// stillFailure is a wait that gave up because the screen stood still without the label.
func (w *waiter) stillFailure(nodes []observe.Node, echoOnly bool, missing string, visible []string, polls int, waited, stillS float64) *service.Failure {
	if echoOnly {
		line, next := typedFailure(w.label, w.contains)
		return fail("expectation", line).With("stopped_early", encode(true)).With("waited_s", encode(py(waited))).With("still_s", encode(py(math.Round(stillS*10)/10))).With("polls", encode(polls)).With("checks", encode(w.tw.checks)).With("visible", encode(visible)).With("typed_echo_only", encode(true)).With("next", encode(next))
	}
	var near []string
	next := "frostline look"
	if w.evidence == nil {
		var hinted string
		if near, hinted = observe.LabelHints(nodes, w.label, w.contains); hinted != "" {
			next = hinted
		}
	}
	didYouMean := ""
	if len(near) != 0 {
		didYouMean = " Did you mean " + observe.PyRepr(near[0]) + "?"
	}
	out := fail("expectation", fmt.Sprintf("%s %s and the screen has been still for %.1f s%s", missing, observe.PyRepr(w.label), stillS, didYouMean)).With("stopped_early", encode(true)).With("waited_s", encode(py(waited))).With("still_s", encode(py(math.Round(stillS*10)/10))).With("polls", encode(polls)).With("checks", encode(w.tw.checks)).With("visible", encode(visible))
	if len(near) != 0 {
		out.Set("near_matches", encode(near))
	}
	return out.With("next", encode(next))
}
