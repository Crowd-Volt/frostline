package inputverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"frostline/service"
	"math"
	"strconv"
	"strings"

	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// settleInfo is what the wait for the screen under the target saw: how long it waited, and whether it ended still (null: it did not
// wait).
type settleInfo struct {
	Stable   *bool `json:"stable"`
	WaitedMS int64 `json:"waited_ms"`
}

type occlusion struct {
	Skipped  int `json:"skipped_covered"`
	Scrolled int `json:"scrolled"`
}

// labelReply keeps the Python reply's key order.
type labelReply struct { //nolint:govet // wire key order
	OK         bool           `json:"ok"`
	Label      *string        `json:"label"`
	Class      string         `json:"cls"`
	Tap        [2]json.Number `json:"tap"`
	Frame      []float64      `json:"frame"`
	Candidates int            `json:"candidates"`
	Plan       model.PlanID   `json:"plan"`
	Injector   string         `json:"injector"`
	Settle     settleInfo     `json:"settle"`
	// Animating says the target kept moving through the wait.
	TargetAnimating bool `json:"target_animating,omitempty"`
	// LastTapPending is what the last tap at this place started and what had not come yet when this one went down, as the app knows it:
	// page, request, timer or work. Nothing waited for it.
	LastTapPending   string          `json:"last_tap_pending,omitempty"`
	Occlusion        *occlusion      `json:"occlusion,omitempty"`
	Scrolled         int             `json:"scrolled,omitempty"`
	Scroll           json.RawMessage `json:"scroll,omitempty"`
	CoveredBy        []receiver      `json:"covered_by,omitempty"`
	SkippedUnhitable int             `json:"skipped_unhittable,omitempty"`
	SelectedHittable bool            `json:"selected_hittable,omitempty"`
	HitMoved         string          `json:"hit_moved,omitempty"`
	Receiver         *receiver       `json:"occluded_receiver,omitempty"`
	OccludedTap      string          `json:"occluded_tap,omitempty"`
	TouchesOff       string          `json:"touches_off,omitempty"`
	*Watched
	footer
}

// belowBar is the status bar's band over a tap at y (the band's height, 0 when there is none): it is known only for a portrait
// screen whose device profile says how tall the bar is, and where the screen shows a status bar there.
func (r *labelRun) belowBar(ctx context.Context, w *labelView, y float64) float64 {
	if o := w.screen.Orientation; o == model.LandscapeLeft || o == model.LandscapeRight || r.verbs.statusBar == nil {
		return 0
	}
	band := r.verbs.statusBar(ctx, model.DeviceID(r.o.request.Call.Device))
	if band <= 0 || y >= band {
		return 0
	}
	for i := range w.up {
		n := &w.up[i]
		if n.Visible != nil && *n.Visible && (strings.HasPrefix(n.Class, "_UIStatusBar") || strings.HasPrefix(n.Class, "UIStatusBar")) {
			return band
		}
	}
	return 0
}

// underBar moves a tap that is inside the status bar's band below it, where the app takes the touch, or refuses one that has no
// place there. moved says what was done.
func (r *labelRun) underBar(node *observe.Node, y, band float64) (float64, string, error) {
	if band == 0 {
		return y, "", nil
	}
	f := node.Frame
	if len(f) != 4 {
		return y, "", nil
	}
	top, bottom := f[1], f[1]+f[3]
	if bottom-band < pointsBelow && (node.Hit == nil || !*node.Hit) {
		failed := notTyped("occluded", service.ClassFailed, r.dragDown(band),
			"%s lies under the status bar, where a tap goes to the system", observe.PyRepr(r.label))
		failed.extra = []member{{"blocked_by", "system-overlay"}, {"frames", [][]float64{f}}}
		return 0, "", failed
	}
	if bottom > band {
		depth := math.Max(band, top)
		return (depth + bottom) / 2, fmt.Sprintf("y %s is under the status bar (band %s pt): tapped below it", pyG(y), pyG(band)), nil
	}
	return (y + bottom) / 2, "", nil // UIKit already confirmed the receiver: the bottom half of the node
}

// dragDown is the swipe that moves what is under the status bar's band out of it: down the middle of the screen, by the band and a row more.
func (r *labelRun) dragDown(band float64) nextstep.Step {
	const more = 60
	width, height := r.o.device.Call.Geometry.Bounds(model.SpaceInterface)
	point := func(v float64) string { return strconv.FormatFloat(math.Round(v), 'f', -1, 64) }
	x, y := point(float64(width)/2), float64(height)/2
	return nextstep.Frostline("swipe", x, point(y), x, point(y+band+more)).Hint("it drags the content down, clear of the status bar; then repeat the call")
}

func pyG(v float64) string { return strconv.FormatFloat(v, 'g', 6, 64) }

// fire judges what takes the touch, moves it clear of the status bar, and sends the tap once.
func (r *labelRun) fire(ctx context.Context, w *labelView, node int, out *labelReply) (Reply, error) {
	n := &w.up[node]
	raw := &w.raw[node]
	var take *receiver
	if hit := w.hitOf(node); hit != nil && !*hit {
		found := w.receiverOf(node)
		take = &found
	}
	own := ownField(take, n)
	if take != nil && !own {
		who := take.Class
		if take.Label != "" {
			who += " " + observe.PyRepr(take.Label)
		}
		out.OccludedTap = "not hittable: the touch goes to " + who
		out.Receiver = take
	}
	x, y := raw.Center[0], raw.Center[1]
	moved := ""
	tapY := plainNumber(y)
	if len(raw.Center) == 2 {
		band := r.belowBar(ctx, w, y)
		newY, note, err := r.underBar(n, y, band)
		if err != nil {
			return Reply{}, err
		}
		if note != "" || newY != y {
			tapY = number(newY)
		}
		y, moved = newY, note
	}
	steps, err := pressSteps(w, x, y, r.hold)
	if err != nil {
		return Reply{}, err
	}
	r.o.request.Call.Stages.Lap("aim")
	r.o.device.Call.Before = w.before(r.verbs.now())
	done, err := r.verbs.send(ctx, r.o, steps)
	if err != nil {
		return Reply{}, err
	}
	out.LastTapPending = r.pending
	if r.o.device.Held == nil {
		keepAction(ctx, &r.o.device.Call, "tap", &[2]float64{x, y}, r.o.before)
	}
	if !n.Secure {
		if name := firstNonEmpty(raw.Label, raw.Text); name != "" {
			out.Label = &name
		}
	}
	out.OK, out.Class, out.Tap, out.Frame, out.Candidates = true, raw.Class, [2]json.Number{plainNumber(x), tapY}, raw.Frame, len(r.found.Hits)
	out.Plan, out.Injector, out.Watched = done.plan, done.injector(), done.watched
	if r.skippedCovered != 0 {
		out.Occlusion = &occlusion{Skipped: r.skippedCovered, Scrolled: r.scrolledOut}
	}
	if r.report != nil {
		out.Scrolled = r.report.Pages
		if body, err := json.Marshal(r.report); err == nil {
			out.Scroll = body
		}
	}
	out.CoveredBy = r.keep.receivers
	if hit := w.hitOf(node); len(r.keep.skipped) != 0 && (hit == nil || *hit) {
		out.SkippedUnhitable = len(r.keep.skipped)
	}
	if hit := w.hitOf(node); hit != nil && *hit || own {
		out.SelectedHittable = true
	}
	out.HitMoved = moved
	reply := Reply{Body: out, Watched: done.watched, DeviceNS: done.deviceNS, Text: "✓ Tapped " + pyJSON(firstNonEmptyPtr(out.Label)) + done.filmed.text()}
	if err := r.o.strictly(&done, map[string]any{"label": out.Label, "tap": out.Tap}); err != nil {
		return reply, err
	}
	out.end(r.o.footer(&done))
	return reply, nil
}

func firstNonEmptyPtr(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

// pyJSON is json.dumps of a string: everything outside space..~ is escaped.
func pyJSON(text string) string {
	var out bytes.Buffer
	observe.WritePyString(&out, text)
	return out.String()
}
