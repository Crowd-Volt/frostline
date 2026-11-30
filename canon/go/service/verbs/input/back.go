package inputverbs

import (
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
	"frostline/domain/request"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Back serves `back`: one navigation step back, never two. It taps the navigation bar's back item, else a visible "Back"
// control; with none on screen it drags once from the left edge. It succeeds only when the app's whole tree shows another
// screen (locator.NavChanged): a highlight, a scroll or a spinner changes pixels and is not success (lab 4 t95). A pop that
// starts on the tap and completes only on the next input (lab 3 canon1/2) gets a tap on the status bar, which navigates
// nowhere. The input is sent through the tap's journal and settle; a second edge swipe is never sent (lab 4 L4-0108: it
// popped a second screen).
type Back struct{ verbs *Verbs }

// Back returns the back handler.
func (v *Verbs) Back() *Back { return &Back{verbs: v} }

// The waits, in app time.
const (
	backTimeout    = 15.0 // --timeout's default, seconds: how long after the nudge the navigation may take
	backFirstMS    = 3000 // the step's own change gets this long from the input before the nudge
	backQuietMS    = 400  // a screen that arrived late is done once nothing was presented for this long
	backQuietMaxMS = 3000
	backReadMS     = 500 // the tree is read again after a present, and at least this often

	// backSample is the least host time between two tree reads.
	backSample = 30 * time.Millisecond
	// backChangeShare is the share of the screen's tiles below the status bar that a failed step must have repainted for the
	// failure to say the screen changed.
	backChangeShare = 0.15

	backTapHoldMS = 80
	backSwipeMS   = 200
	// The edge drag starts this far in from the left and reaches this far, at most this share of the width.
	backEdgeX     = 2.0
	backEdgeReach = 276.0
	backEdgeShare = 0.7
	// backNudgeY is inside the status bar: a tap there navigates nowhere (at most a scroll to the top).
	backNudgeY = 12.0

	edgeSwipe        = "edge-swipe"
	exitNotNavigated = 15
	exitTimedOut     = 5
)

const (
	notNavigatedNext = "frostline ui-tree --compact   (where you are), then tap the screen's own close/back control (tap-label NAME)"
	nothingBackNext  = "frostline ui-tree --compact   (what is on this screen)"
	backTimeoutNext  = "frostline screenshot, then frostline wait-for LABEL --timeout 20 (or wait-stable --timeout 20)"
)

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
	*backTap
	*backDrag
	SettledS *json.Number `json:"settled_s,omitempty"`
	*Watched
	footer
}

// backFailure is a back that did not navigate, or a screen that could not be read. sent says an input had been delivered.
type backFailure struct { //nolint:govet // read order
	reply                      *backReply
	kind, message, next        string
	exit                       int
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
	if e.known {
		fields["screen_changed"] = e.screenChanged
	}
	fields["ok"], fields["cmd"], fields["error"], fields["message"] = false, string(call.Verb), e.kind, e.message
	fields["ms"] = tenth(float64(time.Since(start)) / float64(time.Millisecond))
	if e.next != "" {
		fields["next"] = e.next
	}
	raw, err := json.Marshal(fields)
	if err != nil {
		return writeTapFailure(call, start, err)
	}
	if call.Reply == wire.ReplyText {
		_, _ = fmt.Fprintln(call.Stdout, string(raw))
	}
	data, err := json.Marshal(struct {
		ID    model.RequestID `json:"id"`
		Error string          `json:"error"`
		Next  string          `json:"next"`
	}{call.RequestID, e.kind, e.next})
	if err != nil {
		return writeTapFailure(call, start, err)
	}
	code := wire.CodeDeviceFailure
	switch e.kind {
	case "timeout":
		code = wire.CodeDeadline
	case "no-session":
		code = wire.CodeNoSession
	case "stale-session":
		code = wire.CodeStaleSession
	}
	effect := wire.EffectNone
	if e.sent {
		effect = wire.EffectApplied
	}
	return service.Reply{Row: raw, Code: e.exit, Started: e.sent,
		Err: &wire.Error{Code: code, Message: e.message, Effect: effect, Data: data}}
}

// unreadBack is a screen read back could not do without.
func unreadBack(err error, sent bool) *backFailure {
	out := &backFailure{kind: "device-failed", exit: 20, sent: sent, message: "the screen could not be read: " + err.Error(),
		next: "frostline status   (is the app still up?), then repeat; frostline doctor --last if it repeats"}
	var read *ports.ReadError
	if !errors.As(err, &read) {
		return out
	}
	switch read.Kind {
	case ports.ReadNoSession, ports.ReadRelaunching:
		out.kind, out.exit, out.message = "no-session", 3, "no current device session"
		out.next = "frostline up NAME   (frostline apps lists the names; frostline status says what is running)"
	case ports.ReadStale:
		out.kind, out.exit, out.message = "stale-session", 3, "the device session changed while back read the screen"
		out.next = "frostline status   (the session changed), then repeat"
	case ports.ReadStalled, ports.ReadTimedOut:
		out.kind, out.exit, out.message, out.next = "timeout", exitTimedOut, "the observation timed out", backTimeoutNext
	case ports.ReadNoSocket, ports.ReadFailed:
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

// aimBack picks the step back on a screen in display points: the back control's centre, else the drag from the left edge of
// the interface as the scene is turned.
func aimBack(screen *ports.Screen) (backAim, error) {
	if index, kind, found := locator.BackTarget(screen.Locator); found {
		node := &screen.Locator[index]
		x, y := node.Center.X, node.Center.Y
		name := node.Label
		if name == "" {
			name = node.Text
		}
		return backAim{how: string(kind), steps: tapSteps(x, y),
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
	obs   ports.Observer
	was   locator.NavSnapshot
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

// pause returns once the display has presented, or after most. It never returns sooner than backSample.
func (s *stepBack) pause(ctx context.Context, most time.Duration) {
	began := time.Now()
	if count, known := s.obs.Activity(ctx); known && most > backSample {
		_ = s.obs.AwaitPresent(ctx, count, most) // a failed wait only means the next read comes after backSample
	}
	rest := time.NewTimer(max(0, min(backSample, most)-time.Since(began)))
	defer rest.Stop()
	select {
	case <-rest.C:
	case <-ctx.Done():
	}
}

// look reads the whole screen and says why it is another one than before, or "".
func (s *stepBack) look(ctx context.Context) (string, error) {
	screen, err := s.obs.Read(ctx, false)
	if err != nil {
		return "", fmt.Errorf("read the screen after back: %w", err)
	}
	now := locator.NavOf(screen.Locator)
	return locator.NavChanged(&s.was, &now, 0), nil
}

// until looks until the screen is another one or deadline has passed; it always looks at least once. looks counts them.
func (s *stepBack) until(ctx context.Context, deadline time.Time) (by string, looks int, err error) {
	for {
		by, err = s.look(ctx)
		looks++
		if err != nil || by != "" || !time.Now().Before(deadline) {
			return by, looks, err
		}
		s.pause(ctx, min(s.app(backReadMS), time.Until(deadline)))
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
		s.pause(ctx, min(left, time.Until(deadline)))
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
	second.request.Call, second.options.noWait, second.before = &call, true, nil
	second.device.Call.Baseline = nil
	out, err := v.send(ctx, &second, tapSteps(float64(width)/2, backNudgeY))
	return out.deviceNS, err
}

// Handle sends one step back and answers when the app shows another screen.
func (h *Back) Handle(ctx context.Context, request Request) (Reply, error) {
	call := request.Call
	args, ok := typedArgs[schema.BackArgs](call.Args)
	if !ok {
		return Reply{}, &model.InvalidValue{Field: "back arguments"}
	}
	if err := supported("back", call.Args.Flags()); err != nil {
		return Reply{}, err
	}
	options := common{settle: args.SettleTimeout, hard: args.Deadline, noWait: set(args.NoWait), strict: set(args.Strict), inCall: true, // back judges the screen it lands on itself
		expect: conditionsOf(args.ExpectVisible, args.ExpectGone, args.ExpectPixel, args.ExpectChange, args.ExpectNavigated,
			args.ExpectContains, args.ExpectTimeout, args.Step)}
	if err := options.check(); err != nil {
		return Reply{}, err
	}
	limit := backTimeout
	if args.Timeout != nil {
		limit = *args.Timeout
	}
	if math.IsNaN(limit) || limit < 0 || limit > 600 {
		return Reply{}, refusal("", "back --timeout is 0 to 600 seconds")
	}
	ctx, cancel := deadline(ctx, options)
	defer cancel()
	o, early, err := h.verbs.open(ctx, request, options)
	if err != nil || early != nil {
		return Reply{Early: early}, err
	}
	return h.run(ctx, &o, limit)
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

func (h *Back) run(ctx context.Context, o *opened, limit float64) (Reply, error) {
	call := o.request.Call
	if o.device.Held != nil {
		return Reply{}, refusal(`frostline take DIR --frame-step 60 --step "tap X Y"`,
			"back reads the screen until it has navigated, and a frame-step take holds the device clock: tap the back control")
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
	aim, err := aimBack(&before)
	if err != nil {
		return Reply{}, err
	}
	step := &stepBack{obs: obs, was: locator.NavOf(before.Locator), millisecond: time.Duration(o.scale()) * h.verbs.millisecond}
	if tiles, _, tileErr := obs.Tiles(ctx, false); tileErr == nil {
		step.tiles = tiles.Tiles
	}
	call.Stages.Add("back_read", time.Since(mark))
	began := time.Now()
	sent, err := h.verbs.send(ctx, o, aim.steps)
	if err != nil {
		return Reply{}, err
	}
	keepAction(ctx, &o.device.Call, "back", nil, o.before)
	device := sent.deviceNS
	mark = time.Now()
	// The first look is right after the settle; a screen that is another one only later arrived after it.
	by, looks, err := step.until(ctx, began.Add(step.app(backFirstMS)))
	nudged := false
	if err == nil && by == "" {
		step.repainted(ctx)
		wait := math.Max(1, limit-float64(backFirstMS)/1000)
		if aim.how != edgeSwipe {
			width, _ := before.Geometry.Bounds(model.SpaceDisplay)
			spent, nudgeErr := h.verbs.nudge(ctx, o, width)
			device += spent
			if nudgeErr != nil {
				var delivered *delivery
				if errors.As(nudgeErr, &delivered) {
					delivered.started = true // the step back itself was delivered
				}
				return Reply{DeviceNS: device}, nudgeErr
			}
			nudged, wait = true, math.Max(1, limit)
		}
		var more int
		by, more, err = step.until(ctx, time.Now().Add(step.app(wait*1000)))
		looks += more
	}
	if err != nil {
		return readFailed(ctx, o, err, true)
	}
	reply := &backReply{OK: by != "", How: aim.how, ChangedBy: optional(by), Navigated: by != "", Inputs: 1, Plan: sent.plan,
		BackS: seconds(time.Since(began)), backTap: aim.tap, backDrag: aim.drag}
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
		return Reply{DeviceNS: device}, didNotNavigate(reply, step.share, aim.how)
	}
	reply.Watched = sent.watched
	out := Reply{Body: reply, Watched: sent.watched, DeviceNS: device, Text: "✓ Went back"}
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
// nothing at all.
func didNotNavigate(reply *backReply, share float64, how string) *backFailure {
	out := &backFailure{reply: reply, sent: true, known: true, kind: "not-navigated", exit: exitNotNavigated}
	switch {
	case share >= backChangeShare:
		out.screenChanged, out.next = true, notNavigatedNext
		out.message = "the screen changed but did not navigate back (its back controls, title and labels are the same)"
	case how == edgeSwipe:
		// An app's only screen: no back control and the edge swipe changed nothing. There is nothing to go back to.
		out.message = "nothing to go back to: this screen has no back control and one edge swipe did not change it"
		out.next = nothingBackNext
	default:
		out.kind, out.exit, out.next = "timeout", exitTimedOut, backTimeoutNext
		out.message = "the screen did not change after one back step"
	}
	return out
}
