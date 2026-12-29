package inputverbs

import (
	"context"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	tapservice "frostline/service/tap"
)

// What a tap by label takes of one read of the app's whole screen: which matches a touch reaches, which the keyboard covers, and which
// of them it taps.

const (
	// labelReceivers are how many covering views a reply names.
	labelReceivers = 6
	// frameTolerance is how far a field's frame may fall short of holding its label's.
	frameTolerance = 2.0
)

// occluderClasses are the keyboard's own views, in its window or as the in-app host of a remote keyboard.
func occluderClasses() []string {
	return []string{"UIKB", "KBKey", "UIKeyboard", "UIInputSetHostView", "UIInputSetContainerView", "_UIRemoteKeyboardPlaceholderView",
		"UIRemoteKeyboardWindow", "TUIKeyplane", "UISystemKeyboardDockController", "_UIKBCompatInputView"}
}

// labelView is one read of the app's whole screen: in display points as the observer wrote it, and in interface points, node for
// node, with what the app's hit test said of the nodes it was asked about.
type labelView struct { //nolint:govet // read order
	hit    map[observe.NodeID]ports.Hit
	raw    []observe.Node
	up     []observe.Node
	screen ports.Screen
	// at is when the look's read began.
	at time.Time
	// restTaken says atRest has used what hit says of the target's rest: a later question asks the app again.
	restTaken bool
}

// beforeAge is how old a look may be for the effect to compare with it. What the app changes by itself between the look and the tap (a
// list that loads) would be told as the tap's effect, so an older look is not used.
const beforeAge = 250 * time.Millisecond

// before is the screen the target was picked from as the effect compares it. nil when the look is too old, the device is turned (the
// effect works in interface points), or the read did not keep the app's own tree or has only the rest of a screen: the effect then
// reads the tree itself.
func (w *labelView) before(now time.Time) *tapservice.Screen {
	if w.screen.App == nil || w.screen.Cut.IsRest() || w.screen.Orientation != model.Portrait || now.Sub(w.at) > beforeAge {
		return nil
	}
	return &tapservice.Screen{Nodes: w.screen.App.LocatorNodes(), Named: w.screen.App.Named(), Signature: w.screen.App.Signature(),
		Orientation: model.Portrait, Cut: w.screen.Cut}
}

func viewOf(screen *ports.Screen) *labelView {
	return &labelView{screen: *screen, raw: screen.Nodes, up: observe.ToInterface(screen.Nodes, &screen.Geometry, screen.Orientation),
		hit: map[observe.NodeID]ports.Hit{}}
}

// height is the screen's height as the caller sees it.
func (w *labelView) height() float64 {
	_, height := w.screen.Geometry.Bounds(model.SpaceInterface)
	return float64(height)
}

// annotate asks the app's hit test about the nodes a selector may tap (visible, centred, not hosted, not asked yet), at most 64. It
// never fails a selector: without an answer the nodes are left as they are (unknown, never a guess).
func (w *labelView) annotate(ctx context.Context, obs ports.Observer, pool []int) {
	var ids []observe.NodeID
	for _, i := range pool {
		n := &w.up[i]
		if n.Visible != nil && *n.Visible && len(n.Center) == 2 && n.Synthetic == "" && n.Hit == nil && !w.underSheet(i) {
			if _, asked := w.hit[n.ID]; !asked && !slices.Contains(ids, n.ID) {
				ids = append(ids, n.ID)
			}
		}
	}
	slices.Sort(ids)
	if len(ids) > hitLimit {
		ids = ids[:hitLimit]
	}
	if len(ids) == 0 {
		return
	}
	got, err := obs.Hits(ctx, ids)
	if err != nil {
		return
	}
	for id, h := range got {
		w.hit[id] = h
	}
}

// underSheet says that node i is the app's and a sheet of iOS's own is above the app. The sheet takes the touch, also in the quarter of a
// second it needs to leave (MEASURED on both iOS: such a tap was sent, called ok, and the app never heard of it). The app's own hit test
// knows nothing of it.
func (w *labelView) underSheet(i int) bool { return w.screen.Sheet != nil && w.up[i].Synthetic == "" }

// hitOf is the hit test's answer for node i: nil when it was not asked or did not say.
func (w *labelView) hitOf(i int) *bool {
	if w.underSheet(i) {
		no := false
		return &no
	}
	if n := &w.up[i]; n.Hit != nil {
		return n.Hit
	}
	return w.hit[w.up[i].ID].Hit
}

// receiver is the view that takes a touch meant for a covered node.
type receiver struct { //nolint:govet // wire key order
	Class string    `json:"cls"`
	Frame []float64 `json:"frame,omitempty"`
	Label string    `json:"label,omitempty"`
}

// receiverOf is what takes a touch at node i's centre when it is not the node: the view the hit test named, else only its class.
func (w *labelView) receiverOf(i int) receiver {
	if w.underSheet(i) {
		return receiver{Class: "a sheet of iOS's own", Label: w.screen.Sheet.Name}
	}
	h := w.hit[w.up[i].ID]
	if h.By != nil {
		for j := range w.raw {
			if int64(w.raw[j].ID) == *h.By {
				r := &w.raw[j]
				out := receiver{Class: observe.ReceiverName(r.Class), Frame: r.Frame}
				if out.Class == "" {
					out.Class = "unknown view"
				}
				if !r.Secure && !r.IsSecure {
					if name := []rune(observe.NodeName(r)); len(name) != 0 {
						out.Label = string(name[:min(len(name), 120)])
					}
				}
				return out
			}
		}
	}
	out := receiver{Class: observe.ReceiverName(h.ByCls)}
	if out.Class == "" {
		out.Class = "unknown view"
	}
	return out
}

func isActionable(n *observe.Node) bool {
	if n.Noninteractive || n.Disabled {
		return false
	}
	switch {
	case n.Button, strings.HasSuffix(n.Class, "Button"), strings.HasSuffix(n.Class, "Switch"):
		return true
	}
	switch n.Class {
	case "UISwitch", "UIControl", "UISegmentedControl", "UISlider":
		return true
	}
	return false
}

// ownField says the view that takes the touch is the element that holds this label: an input's placeholder or title inside its own
// field. Its frame contains the label's, and its text is the label, possibly repeated.
func ownField(r *receiver, node *observe.Node) bool {
	if r == nil || !strings.HasSuffix(r.Class, "TextField") && !strings.HasSuffix(r.Class, "TextView") && !strings.HasSuffix(r.Class, "SearchField") {
		return false
	}
	label := strings.TrimSpace(firstNonEmpty(node.Label, node.Text))
	field := strings.TrimSpace(r.Label)
	rf, nf := r.Frame, node.Frame
	if len(rf) != 4 || len(nf) != 4 || label == "" || field != label && field != label+" "+label {
		return false
	}
	t := frameTolerance
	return rf[0]-t <= nf[0] && rf[1]-t <= nf[1] && nf[0]+nf[2] <= rf[0]+rf[2]+t && nf[1]+nf[3] <= rf[1]+rf[3]+t
}

func firstNonEmpty(parts ...string) string {
	for _, p := range parts {
		if p != "" {
			return p
		}
	}
	return ""
}

// keyboardViews are the visible keyboard views, any window: not the system alert's nodes, with a frame, and shorter than 80 % of
// the screen (a view as tall as the screen is no keyboard).
func (w *labelView) keyboardViews() []*observe.Node {
	var out []*observe.Node
	for i := range w.up {
		k := &w.up[i]
		f := k.Frame
		if k.Visible != nil && *k.Visible && len(f) == 4 && k.Synthetic == "" && f[2] > 0 && f[3] > 0 && f[3] < w.height()*0.8 &&
			containsAny(k.Class, occluderClasses()) {
			out = append(out, k)
		}
	}
	return out
}

// covering reports whether a keyboard view covers node i's centre. A node of the system alert, and the keyboard's own, is not covered.
func (w *labelView) covering(i int, keyboards []*observe.Node) bool {
	n := &w.up[i]
	if len(n.Center) != 2 || n.Synthetic != "" || containsAny(n.Class, occluderClasses()) {
		return false
	}
	return slices.ContainsFunc(keyboards, func(k *observe.Node) bool {
		f := k.Frame
		return f[0] <= n.Center[0] && n.Center[0] <= f[0]+f[2] && f[1] <= n.Center[1] && n.Center[1] <= f[1]+f[3]
	})
}

// choice is what a call keeps while it chooses: the views that took touches meant for matches, and the matches the hit test said
// no touch reaches.
type choice struct {
	skipped   map[string]bool
	receivers []receiver
}

func (c *choice) addReceiver(r receiver) {
	for _, have := range c.receivers {
		if have.Class == r.Class && slices.Equal(have.Frame, r.Frame) && have.Label == r.Label {
			return
		}
	}
	if len(c.receivers) < labelReceivers {
		c.receivers = append(c.receivers, r)
	}
}

func nodeKey(n *observe.Node) string {
	key := strconv.FormatInt(int64(n.ID), 10)
	for _, v := range n.Center {
		key += "," + strconv.FormatFloat(v, 'g', -1, 64)
	}
	return key
}

// candidates are the matches the choice is made among: no zero-origin accessibility element when another match exists, the matches
// a touch reaches when the hit test says any does, the exact label when one is exact, then the system alert's actionable nodes,
// then hosted nodes.
func (t *labelCall) candidates(ctx context.Context, obs ports.Observer, w *labelView, hits []int, keep *choice) []int {
	pool := slices.DeleteFunc(slices.Clone(hits), func(i int) bool {
		n := &w.up[i]
		return strings.HasSuffix(n.Class, "AccessibilityElement") && len(n.Frame) >= 2 && n.Frame[0] == 0 && n.Frame[1] == 0
	})
	if len(pool) == 0 {
		pool = slices.Clone(hits)
	}
	w.annotate(ctx, obs, pool)
	for _, i := range pool {
		if hit := w.hitOf(i); hit != nil && !*hit {
			keep.skipped[nodeKey(&w.up[i])] = true
			keep.addReceiver(w.receiverOf(i))
		}
	}
	if reached := slices.DeleteFunc(slices.Clone(pool), func(i int) bool { h := w.hitOf(i); return h != nil && !*h }); len(reached) != 0 {
		pool = reached
	}
	folded := observe.FoldLabel(t.label)
	exact := slices.DeleteFunc(slices.Clone(pool), func(i int) bool {
		n := &w.up[i]
		return observe.FoldLabel(n.Label) != folded && observe.FoldLabel(n.Text) != folded && observe.FoldLabel(n.Identifier) != folded
	})
	if len(exact) != 0 {
		pool = exact
	}
	if alert := slices.DeleteFunc(slices.Clone(pool), func(i int) bool {
		return w.up[i].Synthetic != "system-alert" || !isActionable(&w.up[i])
	}); len(alert) != 0 {
		return alert
	}
	hosted := slices.DeleteFunc(slices.Clone(pool), func(i int) bool { return w.up[i].Synthetic != "hosted" })
	if free := slices.DeleteFunc(slices.Clone(hosted), func(i int) bool { return w.up[i].Noninteractive }); len(free) != 0 {
		return free
	}
	if len(hosted) != 0 {
		return hosted
	}
	return pool
}

// pick is the one node a tap goes to: a control before a plain view, a touch-reaching one before a covered one (unless --index says
// which), and by default the last, the topmost.
func (t *labelCall) pick(w *labelView, pool []int) int {
	choices := slices.DeleteFunc(slices.Clone(pool), func(i int) bool { return !isActionable(&w.up[i]) })
	if len(choices) == 0 {
		choices = pool
	}
	if t.index == nil {
		if reached := slices.DeleteFunc(slices.Clone(choices), func(i int) bool { h := w.hitOf(i); return h == nil || !*h }); len(reached) != 0 {
			choices = reached
		}
	}
	if k := t.index; k != nil {
		switch n := int64(len(choices)); {
		case *k >= 0 && *k < n:
			return choices[*k]
		case *k < 0 && -*k <= n:
			return choices[n+*k] // Python's own negative index
		}
	}
	return choices[len(choices)-1]
}

// unreached is whether the hit test says no touch reaches any node of the pool.
func (w *labelView) unreached(pool []int) bool {
	return len(pool) != 0 && !slices.ContainsFunc(pool, func(i int) bool { h := w.hitOf(i); return h == nil || *h })
}
