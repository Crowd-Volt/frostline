package inputverbs

// --into, --clear and --submit.

import (
	"cmp"
	"context"
	"encoding/json"
	"frostline/service"
	"slices"
	"strings"
	"time"

	"frostline/domain/gesture"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/domain/typing"
	"frostline/ports"
	"frostline/schema"
)

const (
	intoPoll = 300 * time.Millisecond
	// A target is tapped once nothing has been presented for intoQuiet, waited for at most intoQuietMax.
	intoQuiet    = 250 * time.Millisecond
	intoQuietMax = 2 * time.Second
	// The keyboard and the focus come a moment after the tap.
	intoFocusWait = 3 * time.Second
	intoFocusPoll = 250 * time.Millisecond
	replacePause  = 200 * time.Millisecond
	submitPause   = 400 * time.Millisecond
	returnUsage   = 40
	cmdUsage      = 227
	aUsage        = 4

	// A field under the keyboard is scrolled out from under it at most this often, by a swipe of this length in time.
	keyboardScrolls  = 2
	keyboardSwipeMS  = 350
	keyboardScrollIn = 800 * time.Millisecond
)

// keyboardClasses are the classes of the keyboard's own views (Python's KEYBOARD_CLS).
func keyboardClasses() []string {
	return []string{"UIKB", "KBKey", "UIKeyboard", "UIInputSetHostView", "UIInputSetContainerView",
		"_UIRemoteKeyboardPlaceholderView", "UIKeyboardLayout"}
}

// target is the field --into found.
type target struct { //nolint:govet // read order
	label, class, ref string
	center            []float64 // interface points
	// secure is the tree's word, known whether the tree had one.
	secure, known, tapped bool
	// view is the observer's number for the tapped input's view; zero when its read names none.
	view int64
	// listed is the screen the tap was aimed in.
	listed []observe.Node
	// movedTo names the field the tap brought up and gave the focus, when that is where the text goes.
	movedTo string
}

type intoReply struct { //nolint:govet // wire key order
	Label  string     `json:"label"`
	Secure bool       `json:"secure"`
	Class  string     `json:"cls"`
	Center []float64  `json:"c"`
	Ref    string     `json:"ref,omitempty"`
	Tapped bool       `json:"tapped"`
	Tap    *tappedAim `json:"tap,omitempty"`
	// Moved is the field the text went to instead, one the app showed on this tap.
	Moved string `json:"focus_moved_to,omitempty"`
}

type tappedAim struct {
	OK bool `json:"ok"`
}

func (t *target) info() intoReply {
	out := intoReply{Label: t.label, Secure: t.secure, Class: t.class, Center: t.center, Ref: t.ref, Tapped: t.tapped,
		Moved: t.movedTo}
	if t.tapped {
		out.Tap = &tappedAim{OK: true}
	}
	return out
}

func isFieldNode(n *observe.Node) bool { return isField(n.Field, n.Secure, n.IsSecure, n.Class) }

// held is the text a node says it holds: its value, else its text; false when it says neither.
func held(n *observe.Node) (string, bool) {
	var members map[string]json.RawMessage
	_ = json.Unmarshal(n.Raw, &members)
	if _, has := members["value"]; has || n.Value != "" {
		return n.Value, true
	}
	if _, has := members["text"]; has || n.Text != "" {
		return n.Text, true
	}
	return "", false
}

// focusField finds the field --into names, taps it unless it is the field that has focus now, and waits for the focus to be on
// it.
func (t *typed) focusField(ctx context.Context, before *seen) (target, error) {
	var out target
	var node observe.Node
	var current *seen
	var index int
	var err error
	if locator.IsReference(t.call.into) {
		current, index, err = t.referenced(ctx, before, &out)
		if err != nil {
			return out, err
		}
		node = current.upright[index]
	} else {
		var matches []int
		current, matches, err = t.labelled(ctx, before)
		if err != nil {
			return out, err
		}
		index = t.chosen(ctx, current, matches)
		node = current.upright[index]
		out.label = t.call.into
	}
	out.secure, out.known = node.Secure || node.IsSecure, true
	out.class, out.center = node.Class, node.Center
	// A field that has focus already is not tapped again: the tap would move its caret.
	found, err := t.query(ctx)
	if err != nil {
		return out, err
	}
	if found.focused() && !out.secure && focusedIsTarget(current.upright, index, found.value()) {
		// The text proves it only among the fields listed: a focus mark on another input means a tap.
		if place, _ := t.focusPlace(ctx, typing.TargetView(current.upright, index)); place != typing.FocusElsewhere {
			return out, nil
		}
	}
	out.tapped = true
	if err := t.tapField(ctx, current, index, &out); err != nil {
		return out, err
	}
	unfocused := t.awaitFocus(ctx, &out) // out first: the wait writes to it
	return out, unfocused
}

// awaitFocus waits, after the tap, until the tapped input has focus. The keyboard and the focus come late, and another input
// can hold the focus until they do, so nothing is judged before intoFocusWait is over. Then no first responder types nothing,
// and so does a focus mark on another input that was on the screen tapped. An input the tap brought up (a search or a
// composer in a sheet over the field) takes the text, and the reply names it. A read that proves neither (an older observer,
// a web or hosted field, no input marked, a tapped field no longer listed) is accepted as any focus is.
func (t *typed) awaitFocus(ctx context.Context, out *target) error {
	end := t.now().Add(intoFocusWait * time.Duration(t.scale))
	for {
		late := !t.now().Before(end) // the read that refuses is one begun after the wait
		answer, err := t.query(ctx)
		if err != nil {
			return err
		}
		if answer.focused() {
			place, other := t.focusPlace(ctx, out.view)
			switch {
			case place == typing.FocusOnTarget, place == typing.FocusUnproved:
				return nil
			case !late:
			case other == nil: // no input is marked
				return nil
			default:
				return t.focusedElsewhere(out, other)
			}
		}
		if err := ctx.Err(); err != nil {
			return err
		}
		if late {
			return notTyped("no-effect", service.ClassNoEffect, nextstep.Frostline("look"), "tapped %s but no text input has focus", quoted(t.call.into))
		}
		t.poll(ctx, intoFocusPoll)
	}
}

// focusPlace reads the observer's focus marks, as to the input of view. A tree that cannot be read, or an observer without
// them, proves nothing.
func (t *typed) focusPlace(ctx context.Context, view int64) (typing.FocusPlace, *observe.Node) {
	if view == 0 {
		return typing.FocusUnproved, nil
	}
	tree, err := t.typist.Tree(ctx, "noax noweb", 0, true)
	if err != nil || !slices.Contains(tree.Caps, "focus") {
		return typing.FocusUnproved, nil
	}
	return typing.FocusAt(tree.Nodes, view)
}

// focusedElsewhere is the end of a wait that left the focus on other: a refusal when the screen tapped listed it, else the
// field the tap brought up.
func (t *typed) focusedElsewhere(out *target, other *observe.Node) error {
	view := typing.ViewOf(other)
	for i := range out.listed {
		if typing.ViewOf(&out.listed[i]) != view {
			continue
		}
		went := quoted(fieldName(&out.listed[i]))
		if strings.EqualFold(went, quoted(t.call.into)) {
			went = "another field of that name"
		}
		return notTyped("no-effect", service.ClassNoEffect, nextstep.Frostline("look", "--only", "fields").Hint("type without --into types into the field that has focus"),
			"tapped %s but the focus went to %s", quoted(t.call.into), went)
	}
	out.movedTo, out.known = fieldName(other), false // what the tapped field is says nothing about this one
	return nil
}

// fieldName names an input by what it is called, never by what it holds.
func fieldName(node *observe.Node) string {
	if node.Secure || node.IsSecure {
		return secureFieldLabel
	}
	return cmp.Or(node.Label, node.Identifier, typing.PlaceholderOf(node), node.Class)
}

// quoted is a label in a sentence, never in a command: that is observe.ShellQuote.
func quoted(label string) string { return "'" + label + "'" }

// focusedIsTarget reports whether the text of the focused field proves it is the target: the target holds it, and no other
// field on the screen does. A wrong answer lets --clear clear another field, so a doubt means a tap. Empty text proves
// nothing: an empty field reads as its placeholder in the tree.
func focusedIsTarget(nodes []observe.Node, target int, have *string) bool {
	if have == nil || *have == "" {
		return false
	}
	if value, ok := held(&nodes[target]); !ok || value != *have {
		return false
	}
	for i := range nodes {
		if i == target || !isFieldNode(&nodes[i]) {
			continue
		}
		if value, _ := held(&nodes[i]); value == *have {
			return false
		}
	}
	return true
}

// chosen is the pick of a tap by label, which `type --into` tapped before it was answered here: of the fields a touch reaches (not
// under the keyboard, not covered by another view), the last.
func (t *typed) chosen(ctx context.Context, current *seen, matches []int) int {
	if len(matches) == 1 {
		return matches[0]
	}
	nodes := current.upright
	// prefer keeps the matches that pass, unless none does
	prefer := func(pool []int, pass func(*observe.Node) bool) []int {
		var kept []int
		for _, i := range pool {
			if pass(&nodes[i]) {
				kept = append(kept, i)
			}
		}
		if len(kept) == 0 {
			return pool
		}
		return kept
	}
	pool := prefer(matches, func(n *observe.Node) bool {
		return !strings.HasSuffix(n.Class, "AccessibilityElement") || len(n.Frame) < 2 || n.Frame[0] != 0 || n.Frame[1] != 0
	})
	hit := hitTest(ctx, current, pool)
	pool = prefer(pool, func(n *observe.Node) bool { v := hit(n); return v == nil || *v })
	if slices.ContainsFunc(pool, func(i int) bool { return nodes[i].Synthetic == "hosted" }) {
		pool = prefer(pool, func(n *observe.Node) bool { return n.Synthetic == "hosted" })
		pool = prefer(pool, func(n *observe.Node) bool { return !n.Noninteractive })
	}
	height := interfaceHeight(current)
	pool = prefer(pool, func(n *observe.Node) bool { _, covered := keyboard(nodes, n, height); return !covered })
	pool = prefer(pool, func(n *observe.Node) bool { v := hit(n); return v != nil && *v })
	return pool[len(pool)-1]
}

// hitLimit is how many nodes one hit test is asked about.
const hitLimit = 64

// hitTest is the app's answer for each of the pool: whether a touch at its centre reaches it, nil where it does not say. A
// hit test that does not answer leaves every node as it is.
func hitTest(ctx context.Context, current *seen, pool []int) func(*observe.Node) *bool {
	var ids []observe.NodeID
	for _, i := range pool {
		if n := &current.upright[i]; n.Synthetic == "" && n.Hit == nil && len(ids) < hitLimit {
			ids = append(ids, n.ID)
		}
	}
	var got map[observe.NodeID]ports.Hit
	if len(ids) != 0 {
		got, _ = current.obs.Hits(ctx, ids)
	}
	return func(n *observe.Node) *bool {
		if n.Hit != nil || n.Synthetic != "" {
			return n.Hit
		}
		return got[n.ID].Hit
	}
}

// interfaceHeight is the screen's height as the caller sees it.
func interfaceHeight(current *seen) float64 {
	width, height := current.screen.Geometry.Bounds(model.SpaceDisplay)
	if current.screen.Orientation == model.LandscapeLeft || current.screen.Orientation == model.LandscapeRight {
		return float64(width)
	}
	return float64(height)
}

// labelled waits for the label and returns the screen it is on and the fields among what carries it.
func (t *typed) labelled(ctx context.Context, before *seen) (*seen, []int, error) {
	label := t.call.into
	end := t.now().Add(time.Duration(t.call.wait * float64(t.scale) * float64(time.Second)))
	current := before
	var matches []int
	for {
		matches = observe.MatchWithSubstring(current.upright, label, false)
		if len(matches) != 0 || !t.now().Before(end) {
			break
		}
		if err := ctx.Err(); err != nil {
			return nil, nil, err
		}
		t.poll(ctx, intoPoll)
		next, err := t.screen(ctx)
		if err != nil {
			return nil, nil, err
		}
		current = next
	}
	if len(matches) == 0 {
		failed := notTyped("not-found", service.ClassNotFound,
			nextstep.Frostline("look").Hint(`type --into takes a label it prints; a password field is "`+secureFieldLabel+`"`),
			"no visible node labelled %s to type into", quoted(label)).searched(current.screen.Cut, label)
		failed.extra = append(failed.extra, member{"visible", observe.VisibleNames(current.upright, 60)})
		return nil, nil, failed
	}
	var among []int
	var classes []string
	secure := false
	for _, i := range matches {
		n := &current.upright[i]
		classes = append(classes, n.Class)
		if isFieldNode(n) {
			among = append(among, i)
			secure = secure || n.Secure || n.IsSecure
		}
	}
	if len(among) == 0 {
		slices.Sort(classes)
		classes = slices.Compact(classes)
		return nil, nil, notTyped("usage", service.ClassUsage, nextstep.Frostline("look").Hint("the field has its own label"),
			"%s is on the screen but is not a text field (%s)", quoted(label), strings.Join(classes[:min(len(classes), 3)], ", "))
	}
	if len(among) > 1 && secure && strings.EqualFold(label, secureFieldLabel) {
		failed := notTyped("usage", service.ClassUsage, nextstep.Frostline("look", "--only", "fields").Hint("tap the one you mean, then type without --into"),
			"%d secure fields are on the screen, and nothing says which one is meant", len(among))
		failed.extra = []member{{"count", len(among)}}
		return nil, nil, failed
	}
	return current, among, nil
}

// referenced resolves a ref from `look --only` as the tap does (the row is checked against the screen now), and finds the
// field at its centre.
func (t *typed) referenced(ctx context.Context, before *seen, out *target) (*seen, int, error) {
	call := &t.o.device.Call
	if call.Resolve == nil {
		return nil, 0, refusal(nextstep.Frostline("look", "--only", "fields"), "a ref cannot be resolved here")
	}
	ref := t.call.into
	point, err := call.Resolve(ctx, &schema.TapArgs{X: &schema.NumberOrText{Text: &ref}})
	if err != nil {
		return nil, 0, err
	}
	t.consumedRef = true
	if call.Screen != nil {
		// The target keeps the tree it resolved in for its next screen read. That read is the effect's "after" here: take it
		// now, or the effect would compare the screen before the input with itself.
		_, _ = call.Screen(ctx, model.Point{})
	}
	at := func(c []float64) bool {
		return len(c) == 2 && abs(c[0]-point.X) <= 3 && abs(c[1]-point.Y) <= 3
	}
	for i := range before.upright {
		n := &before.upright[i]
		if at(n.Center) && (n.Visible == nil || *n.Visible) && (n.Field || n.Secure || strings.Contains(n.Class, "Text")) {
			out.ref, out.label = ref, n.Label
			if out.label == "" {
				out.label = ref
			}
			return before, i, nil
		}
	}
	return nil, 0, notTyped("usage", service.ClassUsage, nextstep.Frostline("look", "--only", "fields"), "%s is not a text field", ref)
}

func abs(v float64) float64 { return max(v, -v) }

// keyboard is the frame of the keyboard's view that covers node, if one does.
func keyboard(nodes []observe.Node, node *observe.Node, height float64) ([]float64, bool) {
	if node.Synthetic != "" || containsAny(node.Class, keyboardClasses()) || len(node.Center) != 2 {
		return nil, false
	}
	for i := range nodes {
		f, up := keyboardView(&nodes[i], height)
		if !up {
			continue
		}
		if x, y := node.Center[0], node.Center[1]; f[0] <= x && x <= f[0]+f[2] && f[1] <= y && y <= f[1]+f[3] {
			return f, true
		}
	}
	return nil, false
}

// keyboardView is the frame of k when it is a view of the keyboard, not one of those that span the screen.
func keyboardView(k *observe.Node, height float64) ([]float64, bool) {
	f := k.Frame
	return f, k.Visible != nil && *k.Visible && len(f) == 4 && k.Synthetic == "" && f[2] > 0 && f[3] > 0 && f[3] < height*0.8 &&
		containsAny(k.Class, keyboardClasses())
}

func containsAny(s string, parts []string) bool {
	return slices.ContainsFunc(parts, func(p string) bool { return strings.Contains(s, p) })
}

// quietScreen waits until nothing has been presented for intoQuiet, and reports whether it had to wait.
func (t *typed) quietScreen(ctx context.Context, obs ports.Observer) bool {
	if age, told := obs.LastChangeAge(ctx); told && age >= intoQuiet {
		return false
	}
	end, since := t.now().Add(intoQuietMax*time.Duration(t.scale)), t.now()
	count, known := obs.Activity(ctx)
	for ctx.Err() == nil && t.now().Before(end) && t.now().Sub(since) < intoQuiet*time.Duration(t.scale) {
		t.v.poll(ctx, obs, 50*time.Millisecond)
		if now, ok := obs.Activity(ctx); known && ok && now != count {
			count, since = now, t.now()
		}
	}
	return true
}

// tapField taps the field once the screen is still, never through the keyboard: a field under it is scrolled up first.
func (t *typed) tapField(ctx context.Context, current *seen, index int, out *target) error {
	again := func() error {
		next, err := t.screen(ctx)
		if err != nil {
			return err
		}
		current = next
		var matches []int
		for _, i := range observe.MatchWithSubstring(next.upright, t.call.into, false) {
			if isFieldNode(&next.upright[i]) {
				matches = append(matches, i)
			}
		}
		if len(matches) == 0 {
			return notTyped("not-found", service.ClassNotFound, nextstep.Frostline("look"), "no visible text field labelled %s after the screen settled",
				quoted(t.call.into)).searched(next.screen.Cut, t.call.into)
		}
		index = t.chosen(ctx, current, matches)
		return nil
	}
	byLabel := !locator.IsReference(t.call.into)
	if byLabel && t.quietScreen(ctx, current.obs) {
		if err := again(); err != nil {
			return err
		}
	}
	for scrolled := 0; byLabel; scrolled++ {
		width, height := current.screen.Geometry.Bounds(model.SpaceDisplay)
		if current.screen.Orientation == model.LandscapeLeft || current.screen.Orientation == model.LandscapeRight {
			width, height = height, width
		}
		node := &current.upright[index]
		frame, covered := keyboard(current.upright, node, float64(height))
		if !covered {
			break
		}
		if scrolled == keyboardScrolls {
			return notTyped("occluded", service.ClassFailed, nextstep.Frostline("key", "escape").Hint("or scroll the field into view; then repeat the call"),
				"%s is only under the keyboard; scrolled twice and it stayed covered", quoted(t.call.into))
		}
		top, aim := frame[1], node.Center[1]
		travel := min(max(aim-(top-80), 120), top-140)
		x, y := float64(width)/2, max(min(top-40, aim), 200)
		x0, y0 := current.screen.Geometry.DisplayPoint(current.screen.Orientation, x, y)
		x1, y1 := current.screen.Geometry.DisplayPoint(current.screen.Orientation, x, max(y-travel, 100))
		plan := gesture.Swipe{X0: x0, Y0: y0, X1: x1, Y1: y1, MS: keyboardSwipeMS}
		steps, err := plan.Plan()
		if err != nil {
			return asRefusal(err)
		}
		if _, err := t.keys(ctx, steps, false); err != nil {
			return err
		}
		t.pause(ctx, keyboardScrollIn)
		if err := again(); err != nil {
			return err
		}
	}
	node := &current.upright[index]
	out.class, out.center = node.Class, node.Center
	out.view, out.listed = typing.TargetView(current.upright, index), current.upright
	if len(node.Center) != 2 {
		return notTyped("not-found", service.ClassNotFound, nextstep.Frostline("look"), "%s has no place on the screen to tap", quoted(t.call.into))
	}
	x, y := current.screen.Geometry.DisplayPoint(current.screen.Orientation, node.Center[0], node.Center[1])
	done, err := t.keys(ctx, tapSteps(x, y), false)
	if err != nil {
		return err
	}
	if !done.done() {
		return notTyped("device-failed", service.ClassFailed, nextstep.Frostline("look"), "the tap on %s did not finish", quoted(t.call.into))
	}
	return nil
}

// press sends one chord, as the Python `type` pressed its own --clear and --submit keys.
func (t *typed) press(ctx context.Context, chord []gesture.Key) (bool, error) {
	var steps []gesture.Step
	if len(chord) == 1 {
		steps = gesture.Taps([]uint32{chord[0].Usage}, 0, keyGapMS)
	} else {
		steps, _ = gesture.PlanEdges(gesture.ChordEdges(usages(chord), 1, 0, 0))
	}
	done, err := t.keys(ctx, steps, false)
	return done.done(), err
}

// replaceAll selects everything in the focused field and deletes it.
func (t *typed) replaceAll(ctx context.Context) error {
	for _, chord := range [][]gesture.Key{{{Name: "cmd", Usage: cmdUsage}, {Name: "a", Usage: aUsage}},
		{{Name: "backspace", Usage: backspaceUsage}}} {
		if _, err := t.press(ctx, chord); err != nil {
			return err
		}
	}
	t.pause(ctx, replacePause)
	return nil
}

// returnKeyNames are what a keyboard's return key can be labelled.
func returnKeyNames() []string {
	return []string{"return", "go", "search", "done", "next", "send", "join", "continue", "enter", "route", "yahoo", "google",
		"emergency call"}
}

type submitted struct { //nolint:govet // wire key order
	Key      string `json:"key"`
	OK       bool   `json:"ok"`
	OnScreen bool   `json:"return_key_on_keyboard"`
	Note     string `json:"note,omitempty"`
}

// submit presses --submit's key as a hardware key, and says whether the keyboard shows one: a keyboard with no return key (a
// number pad) is said, not guessed.
func (t *typed) submit(ctx context.Context) (submitted, error) {
	out := submitted{Key: t.call.submit}
	if screen, err := t.screen(ctx); err == nil {
		for i := range screen.upright {
			n := &screen.upright[i]
			var extra struct {
				Trait *string `json:"trait"`
			}
			_ = json.Unmarshal(n.Raw, &extra)
			trait := "Key"
			if extra.Trait != nil {
				trait = *extra.Trait
			}
			if n.Visible != nil && *n.Visible && slices.Contains(returnKeyNames(), strings.ToLower(strings.TrimSpace(n.Label))) &&
				strings.Contains(n.Class+trait, "Key") {
				out.OnScreen = true
			}
		}
	}
	before, read := t.values(ctx, "", 0)
	pressed, err := t.press(ctx, t.call.chord)
	if err != nil {
		return out, err
	}
	t.pause(ctx, submitPause)
	after, readAfter := t.values(ctx, "", 0)
	out.OK = pressed
	same := read == readAfter && (!read || before.Equal(after))
	if pressed && strings.EqualFold(t.call.submit, "return") && !out.OnScreen && same {
		out.Note = "the keyboard shows no return key and nothing changed: the app may not take a submit here"
	}
	return out, nil
}
