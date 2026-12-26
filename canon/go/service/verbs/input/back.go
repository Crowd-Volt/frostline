package inputverbs

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"strconv"
	"time"

	"frostline/api/wire"
	"frostline/domain/gesture"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/domain/request"
	"frostline/internal/sampler"
	"frostline/ports"
	"frostline/service"
)

// Back serves `key back`: one navigation step back, never two. It taps the navigation bar's back item, else a visible "Back"
// control, skipping one the app's hit test says a touch cannot reach; with none on screen it drags once from the left edge, and with
// every one covered it sends nothing and says what covers them. It succeeds only when the app's whole tree shows another
// screen (locator.NavChanged): a highlight, a scroll or a spinner changes pixels and is not success (lab 4 t95). A pop that
// starts on the tap and completes only on the next input (lab 3 canon1/2) gets a tap on the status bar, which navigates
// nowhere. The input is sent through the tap's journal and settle; a second edge swipe is never sent (lab 4 L4-0108: it
// popped a second screen).
type Back struct{ verbs *Verbs }

// Back returns the back handler.
func (v *Verbs) Back() *Back { return &Back{verbs: v} }

// The waits, in app time.
const (
	// backWindowMS is how long the step's own change gets from the input, and then again from the nudge (or, for an edge swipe, from
	// the first window's end): a step that changed nothing fails after about two windows, near the tap's own settle budget, never
	// after the 18 s the old 15 s second window took (team box 12-08). A later look also mistakes more of a screen that changes by
	// itself for a navigation: an edge swipe on a root screen was answered "navigated" at 7.7 s.
	backWindowMS   = 3000
	backQuietMS    = 400 // a screen that arrived late is done once nothing was presented for this long
	backQuietMaxMS = 3000
	backReadMS     = 500 // the tree is read again after a present, and at least this often

	// backSample is the least host time between two tree reads.
	backSample = 30 * time.Millisecond
	// backChangeShare is the share of the screen's tiles below the status bar that a failed step must have repainted for the
	// failure to say the screen changed.
	backChangeShare = 0.15

	backTapHoldMS = 80

	// defaultTapHoldMS is a tap's press when the call names none: two frames and more at 60 Hz, the press a flow's tapOn
	// has used since perf r1.
	defaultTapHoldMS = 40
	backSwipeMS      = 200
	// The edge drag starts this far in from the left and reaches this far, at most this share of the width.
	backEdgeX     = 2.0
	backEdgeReach = 276.0
	backEdgeShare = 0.7
	// backNudgeY is inside the status bar: a tap there navigates nowhere (at most a scroll to the top).
	backNudgeY = 12.0

	edgeSwipe = "edge-swipe"
)

// backTimeoutNext is the way on when nobody can say which screen the app shows.
func backTimeoutNext() nextstep.Step {
	return nextstep.Frostline("look").Hint("see which screen it is before you go back again; when it is only late, wait until it stands still").
		Or(nextstep.Frostline("wait", "--still", "--timeout", "20"))
}

// backForceNext is the CLI's way past a false "occluded"; Code Mode's d.key has no such option, so its callers never see it.
func backForceNext() nextstep.Step {
	return nextstep.Frostline("key", "back", "--allow-occluded").Hint("--allow-occluded is for a control that you see uncovered")
}

type backTap struct { //nolint:govet // wire key order
	Tap   [2]json.Number `json:"tap"`
	Label *string        `json:"label"`
	Class *string        `json:"cls"`
}

type backDrag struct { //nolint:govet // wire key order
	Swipe       [4]json.Number    `json:"swipe"`
	Orientation model.Orientation `json:"orientation"`
}

// backReply keeps the Python reply's key order.
type backReply struct { //nolint:govet // wire key order
	OK        bool         `json:"ok"`
	How       string       `json:"how"`
	ChangedBy *string      `json:"changed_by"`
	Navigated bool         `json:"navigated"`
	Share     json.Number  `json:"changed_share"`
	Inputs    int          `json:"navigation_inputs"`
	BackS     json.Number  `json:"back_s"`
	Plan      model.PlanID `json:"plan"`
	// AllowOccluded and CoveredBy are a step taken with --allow-occluded, and what the hit test said covers the control it tapped.
	AllowOccluded bool       `json:"allow_occluded,omitempty"`
	CoveredBy     []receiver `json:"covered_by,omitempty"`
	*backTap
	*backDrag
	SettledS *json.Number `json:"settled_s,omitempty"`
	*Watched
	footer
}

// backFailure is a back that did not navigate, a screen that could not be read, or a keyboard `key dismiss` left up. sent says an
// input had been delivered.
type backFailure struct { //nolint:govet // read order
	reply                      *backReply
	extra                      map[string]any
	kind, message              string
	next                       nextstep.Step
	class                      service.Class
	sent, screenChanged, known bool
}

func (e *backFailure) Error() string { return e.message }

func (e *backFailure) outcome(call *service.Request, start time.Time) service.Reply {
	fields := map[string]any{}
	if e.reply != nil {
		raw, err := json.Marshal(e.reply)
		if err == nil {
			err = json.Unmarshal(raw, &fields)
		}
		if err != nil {
			return writeTapFailure(call, start, err)
		}
	}
	for key, value := range e.extra {
		fields[key] = value
	}
	if e.known {
		fields["screen_changed"] = e.screenChanged
	}
	fields["ok"], fields["cmd"], fields["error"], fields["message"] = false, string(call.Verb), e.kind, e.message
	fields["ms"] = tenth(float64(time.Since(start)) / float64(time.Millisecond))
	sayNext(func(key string, value any) { fields[key] = value }, e.next.Said(string(call.Device)))
	raw, err := json.Marshal(fields)
	if err != nil {
		return writeTapFailure(call, start, err)
	}
	f := service.Fail(e.class, e.message)
	f.Name, f.Step, f.Code, f.Started = e.kind, e.next, codeOf(e.kind), e.sent
	if e.sent {
		f.Effect = wire.EffectApplied
	}
	return inputFailure(call, f, raw)
}

// unreadBack is a screen read back could not do without.
func unreadBack(err error, sent bool) *backFailure {
	out := &backFailure{kind: "device-failed", class: service.ClassDeviceFailed, sent: sent, message: "the screen could not be read: " + err.Error(),
		next: nextstep.OfKind("device-failed", "")}
	var read *ports.ReadError
	switch {
	case errors.Is(err, context.DeadlineExceeded):
		out.kind, out.class, out.next = "timeout", service.ClassTimeout, backTimeoutNext()
		out.message = "the call's deadline passed while back read the screen"
	case !errors.As(err, &read):
	case read.Kind == ports.ReadRelaunching:
		out.kind, out.class, out.message, out.next = "no-session", service.ClassNoSession, observe.RelaunchingText, observe.RelaunchingStep()
	case read.Kind == ports.ReadRelaunchLeft:
		out.kind, out.class, out.message, out.next = "no-session", service.ClassNoSession, observe.RelaunchLeftText, observe.RelaunchLeftStep()
	case read.Kind == ports.ReadNoSession:
		out.kind, out.class, out.message = "no-session", service.ClassNoSession, "no current device session"
		out.next = nextstep.OfKind("no-session", "")
	case read.Kind == ports.ReadStale:
		out.kind, out.class, out.message = "stale-session", service.ClassStaleSession, "the device session changed while back read the screen"
		out.next = nextstep.OfKind("session", "")
	case read.Kind == ports.ReadStalled, read.Kind == ports.ReadTimedOut:
		out.kind, out.class, out.message, out.next = "timeout", service.ClassTimeout, "the observation timed out", backTimeoutNext()
	}
	if sent {
		out.message += " (the back input had been sent: check the screen before you repeat it)"
	}
	return out
}

// backAim is the one input of a step back.
type backAim struct { //nolint:govet // read order
	how   string
	tap   *backTap
	drag  *backDrag
	steps []gesture.Step
}

func tapSteps(x, y float64) []gesture.Step {
	return []gesture.Step{{Kind: gesture.Down, X: x, Y: y, Delay: backTapHoldMS}, {Kind: gesture.Up, X: x, Y: y}}
}

// plainNumber is a coordinate as the tree wrote it: 38 stays 38, 84.2 stays 84.2.
func plainNumber(v float64) json.Number { return json.Number(strconv.FormatFloat(v, 'f', -1, 64)) }

func optional(text string) *string {
	if text == "" {
		return nil
	}
	return &text
}

// backCover is a back control a touch cannot reach, and the view that takes the touch instead.
type backCover struct {
	by     receiver
	choice locator.BackChoice
}

// reachBack picks the back control to tap: the first of locator.BackTargets that the app's hit test does not say is covered (no
// answer counts as reachable). With back controls on screen and every one covered, it returns the first one's cover instead: a
// sheet or overlay is on top, and a tap there reaches it, not the control (team box 12-08: `key back` tapped "Go back" under a
// full-screen checkout sheet and waited 18 s for a screen that could not change). With none, it returns neither.
func reachBack(ctx context.Context, obs ports.Observer, screen *ports.Screen) (*locator.BackChoice, *backCover) {
	choices := locator.BackTargets(screen.Locator)
	if len(choices) == 0 {
		return nil, nil
	}
	view := viewOf(screen)
	raws := make([]int, len(choices))
	var pool []int
	for k := range choices {
		raws[k] = rawIndex(screen, choices[k].Index)
		if raws[k] >= 0 {
			pool = append(pool, raws[k])
		}
	}
	view.annotate(ctx, obs, pool)
	var first *backCover
	for k := range choices {
		if raws[k] < 0 {
			return &choices[k], nil
		}
		if hit := view.hitOf(raws[k]); hit == nil || *hit {
			return &choices[k], nil
		}
		if first == nil {
			first = &backCover{choice: choices[k], by: view.receiverOf(raws[k])}
		}
	}
	return nil, first
}

// rawIndex is the observer's node that locator node k was made from, or -1. The locator keeps the observer's visible, centred
// nodes in order (validated.Tree.LocatorNodes), so node k is the k-th of them: two identical controls, a presenter's "Go back"
// under a sheet and the sheet's own, stay two. A screen whose counts or fields disagree answers -1 (no hit test, as before).
func rawIndex(screen *ports.Screen, k int) int {
	n := &screen.Locator[k]
	seen := 0
	for j := range screen.Nodes {
		r := &screen.Nodes[j]
		if r.Visible != nil && !*r.Visible || len(r.Center) != 2 {
			continue
		}
		if seen == k {
			if r.Center[0] != n.Center.X || r.Center[1] != n.Center.Y || r.Class != n.Class || !n.Secure && (r.Label != n.Label || r.Text != n.Text) {
				return -1
			}
			return j
		}
		seen++
	}
	return -1
}

// coveredBack refuses a step back whose every back control is covered: nothing is sent. cli says the caller has the
// --allow-occluded flag (Code Mode and MCP callers do not).
func coveredBack(screen *ports.Screen, cover *backCover, cli bool) *backFailure {
	node := &screen.Locator[cover.choice.Index]
	name := nodeLabel(node)
	by := coverName(cover.by)
	next := nextstep.Frostline("look").Hint("see what covers it, then tap that sheet's own close or back control, or swipe it down")
	if cli {
		next = next.Or(backForceNext())
	}
	return &backFailure{kind: "occluded", class: service.ClassFailed, next: next,
		message: fmt.Sprintf("the back control %s is covered by %s, so a tap there would not reach it; nothing was sent", observe.PyRepr(name), by),
		extra: map[string]any{"how": string(cover.choice.Kind), "label": optional(name), "cls": optional(node.Class),
			"covered_by": []receiver{cover.by}, "navigation_inputs": 0}}
}

// coverName is the view that takes a touch, as a message names it: its class, and its label when it has one.
func coverName(by receiver) string {
	if by.Label != "" {
		return by.Class + " " + observe.PyRepr(by.Label)
	}
	return by.Class
}

// forced marks a failure after a tap --allow-occluded sent through a cover: the reply still says the flag was used and what
// the hit test said covered the control.
func forced(err error, cover *backCover) error {
	var failed *backFailure
	if cover == nil || !errors.As(err, &failed) {
		return err
	}
	if failed.extra == nil {
		failed.extra = map[string]any{}
	}
	failed.extra["allow_occluded"], failed.extra["covered_by"] = true, []receiver{cover.by}
	return err
}

func nodeLabel(node *locator.Node) string {
	if node.Label != "" {
		return node.Label
	}
	return node.Text
}

// aimBack picks the step back on a screen in display points: choice's centre, else (with no choice) the drag from the left edge
// of the interface as the scene is turned.
func aimBack(screen *ports.Screen, choice *locator.BackChoice) (backAim, error) {
	if choice != nil {
		node := &screen.Locator[choice.Index]
		x, y := node.Center.X, node.Center.Y
		name := nodeLabel(node)
		return backAim{how: string(choice.Kind), steps: tapSteps(x, y),
			tap: &backTap{Tap: [2]json.Number{plainNumber(x), plainNumber(y)}, Label: optional(name), Class: optional(node.Class)}}, nil
	}
	edge, points := EdgeDrag(screen.Geometry, screen.Orientation)
	drag := gesture.Swipe{X0: points[0], Y0: points[1], X1: points[2], Y1: points[3], MS: backSwipeMS}
	steps, err := drag.Plan()
	if err != nil {
		return backAim{}, asRefusal(err)
	}
	return backAim{how: edgeSwipe, steps: steps, drag: &backDrag{Orientation: screen.Orientation,
		Swipe: [4]json.Number{plainNumber(edge[0]), plainNumber(edge[1]), plainNumber(edge[2]), plainNumber(edge[3])}}}, nil
}

// EdgeDrag is `back`'s drag from the left edge of a screen turned to orientation, as x0, y0, x1, y1: edge in interface
// points, as the reply says it, and points on the display, where it is sent (Python's back_edge).
func EdgeDrag(display model.Geometry, orientation model.Orientation) (edge, points [4]float64) {
	display.Orientation = orientation
	width, height := display.Bounds(model.SpaceInterface)
	middle, reach := float64(height)/2, math.Min(backEdgeReach, float64(width)*backEdgeShare)
	edge = [4]float64{backEdgeX, middle, reach, middle}
	points[0], points[1] = display.DisplayPoint(orientation, edge[0], edge[1])
	points[2], points[3] = display.DisplayPoint(orientation, edge[2], edge[3])
	return edge, points
}

// stepBack is one back in flight: the screen before it, and what has been seen since.
type stepBack struct { //nolint:govet // read order
	obs ports.Observer
	was locator.NavSnapshot
	// wasCut and cut are what was not read of the screen before the input, and of the newest one.
	wasCut, cut *observe.TreeCut
	// blank is two screens that were read whole and have nothing to compare: another page can not be told from the same one.
	blank bool
	tiles []uint32
	share float64
	// millisecond is one app millisecond on the host.
	millisecond time.Duration
}

// app is a wait of ms app milliseconds on the host.
func (s *stepBack) app(ms float64) time.Duration {
	return time.Duration(ms * float64(s.millisecond))
}

// repainted keeps the largest share of tiles seen to differ from the screen before the input. It is best effort.
func (s *stepBack) repainted(ctx context.Context) {
	if len(s.tiles) == 0 {
		return
	}
	hashes, _, err := s.obs.Tiles(ctx, false)
	now := hashes.Tiles
	if err != nil || len(now) != len(s.tiles) {
		return
	}
	differ := 0
	for i := range now {
		if now[i] != s.tiles[i] {
			differ++
		}
	}
	s.share = math.Max(s.share, float64(differ)/float64(len(now)))
}

// awaitPresent returns once the display has presented, or after most. It never returns sooner than backSample.
func (s *stepBack) awaitPresent(ctx context.Context, most time.Duration) {
	began := time.Now()
	if count, known := s.obs.Activity(ctx); known && most > backSample {
		_ = s.obs.AwaitPresent(ctx, count, most) // a failed wait only means the next read comes after backSample
	}
	_ = sampler.Pause(ctx, max(0, min(backSample, most)-time.Since(began)))
}

// look reads the whole screen and says why it is another one than before, or "". A part that was not read proves nothing.
func (s *stepBack) look(ctx context.Context) (string, error) {
	screen, err := s.obs.Read(ctx, false)
	if err != nil {
		return "", fmt.Errorf("read the screen after back: %w", err)
	}
	now := locator.NavOf(screen.Locator)
	s.cut = screen.Cut
	s.blank = s.wasCut == nil && s.cut == nil && s.was.Blank() && now.Blank()
	return locator.NavProven(&s.was, &now, 0, service.NavEvidence(s.wasCut, s.cut)), nil
}

// until looks until the screen is another one or deadline has passed; it always looks at least once. looks counts them.
func (s *stepBack) until(ctx context.Context, deadline time.Time) (by string, looks int, err error) {
	for {
		by, err = s.look(ctx)
		looks++
		if err != nil || by != "" || !time.Now().Before(deadline) {
			return by, looks, err
		}
		s.awaitPresent(ctx, min(s.app(backReadMS), time.Until(deadline)))
		if err := ctx.Err(); err != nil {
			return "", looks, fmt.Errorf("wait for the screen after back: %w", err)
		}
	}
}

// quiet waits until nothing has been presented for backQuietMS, so the next command sees the destination and not the
// transition: a repaint can pause between a transition's phases for longer than the settle's own quiet window (MEASURED lab
// 4: the first pop after a launch settled at 194 ms and went on drawing). drew says the display has drawn since the input:
// the time since its last change then counts, when it can be told.
func (s *stepBack) quiet(ctx context.Context, drew bool) {
	deadline, since := time.Now().Add(s.app(backQuietMaxMS)), time.Now()
	count, known := s.obs.Activity(ctx)
	if age, told := s.obs.LastChangeAge(ctx); drew && told {
		since = since.Add(-age)
	}
	for ctx.Err() == nil && time.Now().Before(deadline) {
		left := s.app(backQuietMS) - time.Since(since)
		if left <= 0 {
			return
		}
		s.awaitPresent(ctx, min(left, time.Until(deadline)))
		if now, ok := s.obs.Activity(ctx); known && ok && now != count {
			count, since = now, time.Now()
		}
	}
}

// nudgeID is the journal's name for the second input of one call: the journal sends one input per request id.
func nudgeID(id model.RequestID) model.RequestID {
	const suffix = ".nudge"
	return id[:min(len(id), request.MaxRequestID-len(suffix))] + suffix
}

// nudge taps the status bar once, without watching the screen.
func (v *Verbs) nudge(ctx context.Context, o *opened, width int64) (model.HostDurationNS, error) {
	call := *o.request.Call
	call.RequestID = nudgeID(call.RequestID)
	second := *o
	second.request.Call, second.options.immediate, second.before = &call, true, nil
	second.device.Call.Baseline = nil
	out, err := v.send(ctx, &second, tapSteps(float64(width)/2, backNudgeY))
	return out.deviceNS, err
}

// handle sends one step back and answers when the app shows another screen. options are the `key back` call's; force is
// --allow-occluded.
func (h *Back) handle(ctx context.Context, request Request, options common, force bool) (Reply, error) {
	options.settle = true // back judges the screen it lands on itself
	ctx, cancel := deadline(ctx, options)
	defer cancel()
	o, early, err := h.verbs.open(ctx, request, options)
	if err != nil || early != nil {
		return Reply{Early: early}, err
	}
	return h.run(ctx, &o, force)
}

// readFailed is a read of the screen that did not answer: an app that exited says so.
func readFailed(ctx context.Context, o *opened, err error, sent bool) (Reply, error) {
	if gone := tapAppExited(ctx, o.request.Call, o.request.Start, &o.device.Call); gone != nil {
		if sent {
			gone.Started = true
			if gone.Err != nil {
				gone.Err.Effect = wire.EffectApplied
			}
		}
		return Reply{Early: gone}, nil
	}
	return Reply{}, unreadBack(err, sent)
}

func (h *Back) run(ctx context.Context, o *opened, force bool) (Reply, error) {
	call := o.request.Call
	if o.device.Held != nil {
		return Reply{}, refusal(nextstep.Frostline("frame", "resume"),
			"back reads the screen until it has navigated, and frame step holds the device clock: tap the back control, or resume the clock first")
	}
	mark := time.Now()
	if h.verbs.screens == nil {
		return Reply{}, errors.New("this service cannot read the screen for back")
	}
	obs, err := h.verbs.screens(ctx, model.DeviceID(call.Device))
	if err != nil {
		return readFailed(ctx, o, err, false)
	}
	before, err := obs.Read(ctx, false)
	if err != nil {
		return readFailed(ctx, o, err, false)
	}
	millisecond := time.Duration(o.scale()) * h.verbs.millisecond
	choice, covered := reachBack(ctx, obs, &before)
	if covered != nil && !force || choice == nil && covered == nil {
		// Right after a tap that pushes a screen, the push may still be on its way: a screen sliding in lies over the one it
		// replaces, so a hit test names it as the cover, and a read before it arrives has no back control, so an edge swipe
		// would go out and the push arriving would read as navigation (density-6, Bluesky's Create account under load: 4 and
		// 14 of 72 flow runs on lab 8). Read again once the display is quiet; a cover that stays is real.
		(&stepBack{obs: obs, millisecond: millisecond}).quiet(ctx, true)
		if before, err = obs.Read(ctx, false); err != nil {
			return readFailed(ctx, o, err, false)
		}
		choice, covered = reachBack(ctx, obs, &before)
	}
	if covered != nil && !force {
		call.Stages.Add("back_read", time.Since(mark))
		return Reply{}, coveredBack(&before, covered, call.Origin != wire.OriginCodeMode && call.Origin != wire.OriginMCP)
	}
	if covered != nil { // --allow-occluded and no control a touch reaches: the first one, whatever the hit test says
		choice = &covered.choice
	}
	aim, err := aimBack(&before, choice)
	if err != nil {
		return Reply{}, err
	}
	step := &stepBack{obs: obs, was: locator.NavOf(before.Locator), wasCut: before.Cut, millisecond: millisecond}
	if tiles, _, tileErr := obs.Tiles(ctx, false); tileErr == nil {
		step.tiles = tiles.Tiles
	}
	call.Stages.Add("back_read", time.Since(mark))
	began := time.Now()
	sent, err := h.verbs.send(ctx, o, aim.steps)
	if err != nil {
		return Reply{}, err
	}
	keepAction(ctx, &o.device.Call, "key", nil, o.before)
	device := sent.deviceNS
	mark = time.Now()
	// The first look is right after the settle; a screen that is another one only later arrived after it.
	by, looks, err := step.until(ctx, began.Add(step.app(backWindowMS)))
	nudged := false
	if err == nil && by == "" {
		step.repainted(ctx)
		if aim.how != edgeSwipe {
			width, _ := before.Geometry.Bounds(model.SpaceDisplay)
			spent, nudgeErr := h.verbs.nudge(ctx, o, width)
			device += spent
			if nudgeErr != nil {
				var delivered *delivery
				if errors.As(nudgeErr, &delivered) {
					delivered.started = true // the step back itself was delivered
				}
				if covered != nil { // a forced tap: the failure keeps its own classification and says the tap was forced
					if delivered == nil {
						delivered = &delivery{err: nudgeErr, started: true}
						nudgeErr = delivered
					}
					delivered.fields = map[string]any{"allow_occluded": true, "covered_by": []receiver{covered.by}}
				}
				return Reply{DeviceNS: device}, nudgeErr
			}
			nudged = true
		}
		var more int
		by, more, err = step.until(ctx, time.Now().Add(step.app(backWindowMS)))
		looks += more
	}
	if err != nil {
		out, failed := readFailed(ctx, o, err, true)
		return out, forced(failed, covered)
	}
	reply := &backReply{OK: by != "", How: aim.how, ChangedBy: optional(by), Navigated: by != "", Inputs: 1, Plan: sent.plan,
		BackS: seconds(time.Since(began)), backTap: aim.tap, backDrag: aim.drag}
	if covered != nil { // the flag was used: the tap went through a cover
		reply.AllowOccluded, reply.CoveredBy = true, []receiver{covered.by}
	}
	if nudged {
		reply.How += "+nudge"
	}
	if by != "" {
		// The new screen is late when only a later look saw it, or when the tree has it and the display had drawn nothing.
		watched := sent.watched
		undrawn := watched != nil && watched.Effect != nil && !watched.Effect.ScreenChanged
		if looks > 1 || undrawn {
			arrived(watched)
		}
		step.quiet(ctx, looks == 1 && !undrawn && watched != nil)
		done := seconds(time.Since(began))
		reply.SettledS = &done
	}
	step.repainted(ctx)
	call.Stages.Add("back_wait", time.Since(mark))
	reply.Share = number(math.RoundToEven(step.share*1000) / 1000)
	if by == "" {
		failed := didNotNavigate(reply, step.share, aim.how, cmp.Or(step.cut, step.wasCut), step.blank)
		if covered != nil { // the hit test was right after all
			failed.message += "; the hit test had said " + coverName(covered.by) + " covers the back control"
		}
		return Reply{DeviceNS: device}, failed
	}
	reply.Watched = sent.watched
	text := "✓ Went back"
	if covered != nil {
		text += " (tapped through " + coverName(covered.by) + ", --allow-occluded)"
	}
	out := Reply{Body: reply, Watched: sent.watched, DeviceNS: device, Text: text}
	if err := o.strictly(&sent, map[string]any{}); err != nil {
		return out, err
	}
	reply.end(o.footer(&sent))
	return out, nil
}

func seconds(took time.Duration) json.Number {
	return number(math.RoundToEven(took.Seconds()*100) / 100)
}

// didNotNavigate is the failure of a step that left the app on the same screen: changed pixels, nothing to go back to, or
// nothing at all. cut is what was not read of the screens before and after it, and blank says that both were read whole and have
// nothing to compare: then nobody can say whether the app went back, and navigated is null.
func didNotNavigate(reply *backReply, share float64, how string, cut *observe.TreeCut, blank bool) *backFailure {
	out := &backFailure{reply: reply, sent: true, known: true, kind: "not-navigated", class: service.ClassNotNavigated}
	switch {
	case cut != nil:
		out.kind, out.class, out.next, out.screenChanged = "timeout", service.ClassTimeout, backTimeoutNext(), share >= backChangeShare
		out.message = "cannot say whether the app went back: " + cut.Unread() +
			"; the back input had been sent: check the screen before you repeat it"
		out.extra = map[string]any{"navigated": nil, "truncated": true}
	case blank && share >= backChangeShare:
		out.kind, out.class, out.next, out.screenChanged = "timeout", service.ClassTimeout, observe.SeeScreen().Hint("a picture: see which page it is before you go back again"), true
		out.message = "cannot say whether the app went back: the screen changed, but it had no title, label or list to read, before or after" +
			"; the back input had been sent: check the screen before you repeat it"
		out.extra = map[string]any{"navigated": nil}
	case share >= backChangeShare:
		out.screenChanged, out.next = true, nextstep.OfKind("not-navigated", "")
		out.message = "the screen changed but did not navigate back (its back controls, title and labels are the same)"
	case how == edgeSwipe:
		// An app's only screen: no back control and the edge swipe changed nothing. There is nothing to go back to.
		out.message = "nothing to go back to: this screen has no back control and one edge swipe did not change it"
		out.next = nextstep.Frostline("look").Hint("what is on this screen")
	default:
		out.kind, out.class, out.next = "timeout", service.ClassTimeout, backTimeoutNext()
		control := "the back control"
		if reply.backTap != nil && reply.Label != nil {
			control = observe.PyRepr(*reply.Label)
		}
		out.message = fmt.Sprintf("the screen did not change in %s s after one back step (a tap on %s, then one on the status bar); "+
			"the back input had been sent: check the screen before you repeat it", reply.BackS, control)
	}
	return out
}
