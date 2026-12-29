package inputverbs_test

// `type` against a text input with a caret or a selection, fed by the plans the handler sends: each key acts at the caret, as
// UIKit's does. The cases are the 11-28 data-loss fix's (stack/tools/tests/test_type_keeps_existing_text.py), run against
// the whole handler.

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/domain/gesture"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/domain/typing"
	"frostline/ports"
)

type testField struct { //nolint:govet // read order
	text       []rune
	start, end int
	secure     bool
	class      string
	unfocused  bool
	// unfocusedUntilTap: no field has focus until a plan with a touch was played.
	unfocusedUntilTap bool
	// mangle changes the characters one plan delivers, by the number of the plan that types text (0 is the first).
	mangle func(plan int, text []rune) []rune
	// notDone makes the injector's end of that input unknown, after nothing arrived.
	notDone func(plan int) bool
	// late says the injector's end of that input is unknown and its keys have not landed: landLate plays them, and so does
	// the next plan injected, before its own keys.
	late    func(plan int) bool
	pending []byte
	// half says the injector's end of that input is unknown after its keys arrived (through mangle).
	half func(plan int) bool
	// extra are other nodes on the screen and of every tree read; covered are the nodes the app's hit test says a touch
	// does not reach.
	extra   []observe.Node
	covered []observe.NodeID
	// cut, when set, is what every read of the screen left out.
	cut *observe.TreeCut
	// noCaret: the observer has no caret verb.
	noCaret bool
	// insert is the observer's answer to its own insert, in turn.
	inserts []string
	// takes is what the field takes of an insert (its delegate, its keyboard's kind), and later what the app does after it.
	takes func(text []rune) []rune
	later func(f *testField)
	// lag is how long after the insert the app does it (at once when 0); the display presents all the while, as a caret makes it.
	lag time.Duration
	due time.Time
	now func() time.Time
	// noAnswer: that query (0 is the first) gets no answer in time, as from a busy app.
	noAnswer func(query int) bool
	// other, when set, is what a query reads: the focus has gone on to another field since the tree.
	other  string
	hosted bool
	// page: the field is a web page's, and the observer's answer to an insert gives no text.
	page    bool
	devices int
	stdin   string
	// doubleStart: a plan of several characters that lands on an empty field has its first doubleStart typed twice, as UIKit
	// did with keys that landed while Wikipedia took the first character of its search (lab 3, 12-08).
	doubleStart int
	// moves: once keys land, the app shows a list before the field: the field's node index moves and a scroll indicator with
	// a value takes its old index.
	moves, moved bool
	// above: an empty text input shows above the field until keys land, then scrolls off; below: one of the same class shows
	// below it once keys land (a form that scrolled).
	above, below bool
	// clearOnType: the first key clears the field (iOS, a secure field focused again); resignOnBackspace: the app ends
	// editing on a backspace; focusLate: the focus mark shows only once keys land; holdReads: a plan's keys land only after
	// this many tree reads.
	clearOnType, resignOnBackspace, resigned, focusLate bool
	holdReads                                           int
	// belowText is what the input that shows below holds; resign: the app ends editing once keys land (no focus mark).
	belowText string
	resign    bool
	// noFocus: an observer that marks neither each input's view nor the focused one.
	noFocus bool
	// next is a second input; once advanceAt characters are in the field, the app moves focus to it and later keys go there
	// (an OTP's next box).
	next      []rune
	advanceAt int
	advanced  bool
	// viewID is the observer's number for the field's view (7 when unset).
	viewID int
	// drip: of each plan's characters only the first lands at once, the rest one per tree read (a starved app).
	drip     bool
	dripping []rune
	// pauseAt: after this many characters dripped, the next lands only six reads (1.5 s) later.
	pauseAt, dripped, paused int
	// slowBackspaces: backspaces land one per tree read (a starved app); keepsText: the app ignores them.
	slowBackspaces, keepsText bool
	backspacing               int
	// animating is how many more times the display says an animation runs.
	animating int
	// holder, when set, is the view that has focus now (0: no first responder; below 0: a first responder that no input's
	// focus mark names). touched says a plan with a touch was played, queries counts the queries since.
	holder  func(f *testField) int
	touched bool
	queries int
	// gone: after a touch the tree reads no longer list the field (the app showed another screen); treeFails: they fail.
	gone, treeFails bool
	// noFocusCap: the observer does not say it marks focus; brought: the extra nodes show only once a touch was played.
	noFocusCap, brought bool

	plans, typedPlans, backspaces int
	forgot                        []model.PlanID
	salts                         []int
	asked                         []string
	// trees: what every tree read asked for; unnamed: a field without a name or a placeholder, which a read of what the screen
	// shows leaves out while it is empty.
	trees   []string
	unnamed bool
}

func field(text string, caret ...int) *testField {
	f := &testField{text: []rune(text), class: "UITextField", devices: 1}
	f.start = len(f.text)
	if len(caret) > 0 {
		f.start = caret[0]
	}
	f.end = f.start
	if len(caret) > 1 {
		f.end = caret[1]
	}
	return f
}

func (f *testField) view() int {
	if f.viewID == 0 {
		return 7
	}
	return f.viewID
}

func (f *testField) put(s []rune) {
	if f.next != nil && !f.advanced && f.advanceAt > 0 {
		if room := f.advanceAt - len(f.text); room <= len(s) {
			f.text = slices.Concat(f.text[:f.start], s[:max(room, 0)], f.text[f.end:])
			f.start += max(room, 0)
			f.end = f.start
			f.advanced, s = true, s[max(room, 0):]
		}
	}
	if f.advanced {
		f.next = append(f.next, s...)
		return
	}
	f.text = slices.Concat(f.text[:f.start], s, f.text[f.end:])
	f.start += len(s)
	f.end = f.start
}

func (f *testField) backspace() {
	f.backspaces++
	f.resigned = f.resigned || f.resignOnBackspace
	if f.advanced { // focus moved: the backspace deletes from the other input
		if len(f.next) > 0 {
			f.next = f.next[:len(f.next)-1]
		}
		return
	}
	if f.keepsText {
		return
	}
	if f.start == f.end && f.start > 0 {
		f.start--
	}
	f.text = slices.Concat(f.text[:f.start], f.text[f.end:])
	f.end = f.start
}

// characters is what each key types, without and with shift.
func characters() map[gesture.TextKey]rune {
	out := map[gesture.TextKey]rune{}
	for r := rune(32); r < 127; r++ {
		if keys, _, ok := gesture.TextKeys(string(r)); ok && len(keys) == 1 {
			out[keys[0]] = r
		}
	}
	return out
}

// landLate plays the keys of a plan whose end was unknown.
func (f *testField) landLate() {
	if f.pending != nil {
		steps := f.pending
		f.pending = nil
		f.apply(steps)
	}
}

// apply plays a plan on the field.
func (f *testField) apply(steps []byte) {
	table := characters()
	var typed []rune
	shift, command := false, false
	for at := 0; at < len(steps); at += gesture.StepSize {
		kind, usage := gesture.Kind(steps[at]), binary.LittleEndian.Uint32(steps[at+28:])
		switch {
		case kind == gesture.Down || kind == gesture.Up:
			f.unfocusedUntilTap, f.touched = false, true
		case usage == 225:
			shift = kind == gesture.KeyDown
		case usage == 227:
			command = kind == gesture.KeyDown
		case kind != gesture.KeyDown:
		case command && usage == 4:
			f.start, f.end = 0, len(f.text)
		case usage == 42 && f.slowBackspaces:
			f.backspacing++
		case usage == 42:
			f.backspace()
		case usage == 40:
		default:
			if c, ok := table[gesture.TextKey{Usage: usage, Shift: shift}]; ok {
				typed = append(typed, c)
			}
		}
	}
	if len(typed) == 0 {
		return
	}
	{
		if f.mangle != nil {
			typed = f.mangle(f.typedPlans, typed)
		}
		if f.clearOnType && f.typedPlans == 0 {
			f.text, f.start, f.end = nil, 0, 0
		}
		f.typedPlans++
		f.moved = f.moves || f.above || f.below || f.resign || f.focusLate
		if f.holdReads > 0 {
			typed, f.dripping = nil, append(f.dripping, typed...)
		}
		if f.doubleStart > 0 && len(f.text) == 0 && len(typed) > 1 {
			typed = slices.Concat(typed[:min(f.doubleStart, len(typed))], typed)
		}
		if f.drip && len(typed) > 1 {
			typed, f.dripping = typed[:1], append(f.dripping, typed[1:]...)
		}
		if len(typed) != 0 {
			f.put(typed)
		}
	}
}

// dripOne lands one more character of a dripping plan.
func (f *testField) dripOne() {
	if f.holdReads > 0 && len(f.dripping) != 0 {
		if f.holdReads--; f.holdReads == 0 {
			f.put(f.dripping)
			f.dripping = nil
		}
		return
	}
	if f.backspacing > 0 {
		f.backspacing--
		f.backspace()
	}
	if len(f.dripping) == 0 {
		return
	}
	if f.pauseAt != 0 && f.dripped == f.pauseAt && f.paused < 6 {
		f.paused++
		return
	}
	f.put(f.dripping[:1])
	f.dripping = f.dripping[1:]
	f.dripped++
}

func (f *testField) shown() string {
	if f.secure {
		return strings.Repeat("•", len(f.text))
	}
	return string(f.text)
}

// said is the field's text as the observer's text verbs give it.
func (f *testField) said() string {
	if f.secure {
		return fmt.Sprintf("<secure: %d chars>", typing.UTF16Len(string(f.text)))
	}
	return string(f.text)
}

func (f *testField) node(hash string) observe.Node {
	yes := true
	members := map[string]any{"i": 3, "cls": f.class, "field": true, "vis": true, "f": []float64{20, 100, 300, 40},
		"c": []float64{170, 120}, "label": "Name", "empty": len(f.text) == 0}
	if !f.noFocus { // the observer's number for this view, and its focus mark
		members["fid"] = f.view()
		if !f.unfocused && !f.unfocusedUntilTap && !f.advanced && (!f.resign || !f.moved) && !f.resigned &&
			(!f.focusLate || f.moved) {
			members["focus"] = true
		}
	}
	value := f.shown()
	if len(f.text) == 0 {
		value = "Placeholder"
	}
	if most := 240; f.secure {
		value = string([]rune(value)[:min(32, len([]rune(value)))]) // as the observer cuts a value in its tree
	} else if len([]rune(value)) > most {
		value = string([]rune(value)[:most])
	}
	members["value"] = value
	if f.secure && hash != "" {
		members["vh"] = typing.ValueHash(hash, string(f.text))
	}
	raw, _ := json.Marshal(members)
	node := observe.Node{ID: 3, Class: f.class, Field: true, Visible: &yes, Frame: []float64{20, 100, 300, 40},
		Center: []float64{170, 120}, Label: "Name", Value: value, Secure: f.secure, Raw: raw}
	if f.hosted {
		node.Synthetic, node.PID = "hosted", 77
	}
	return node
}

func (f *testField) Ask(_ context.Context, verb, argument string, _ time.Duration, forget bool) (json.RawMessage, error) {
	f.asked = append(f.asked, strings.TrimSpace(verb+" "+argument))
	if !forget {
		return nil, fmt.Errorf("%s was not forgotten", verb)
	}
	reply := map[string]any{"status": "ok"}
	switch verb {
	case "query":
		n := 0
		for _, was := range f.asked {
			if was == "query" {
				n++
			}
		}
		if f.noAnswer != nil && f.noAnswer(n-1) {
			return nil, &ports.ReadError{Cause: fmt.Errorf("no answer"), Kind: ports.ReadTimedOut}
		}
		if f.touched {
			f.queries++
		}
		if !f.due.IsZero() && f.now().After(f.due) {
			f.due = time.Time{}
			f.later(f)
		}
		none := f.unfocused || f.unfocusedUntilTap || f.holder != nil && f.holder(f) == 0
		reply["still_first_responder"] = 0 // the observer writes this one as 1 or 0
		if !none {
			reply["still_first_responder"] = 1
		}
		if none {
			reply["status"] = "no-first-responder"
			break
		}
		reply["responder"] = f.class
		reply["after"] = f.said()
		if f.other != "" {
			reply["after"] = f.other
		}
	case "caret":
		if argument == "end" {
			f.start, f.end = len(f.text), len(f.text)
			reply["moved"] = true
		}
		reply["caret"], reply["length"], reply["selected"] = f.start, typing.UTF16Len(string(f.text)), f.end-f.start
	case "type":
		status := "ok"
		if len(f.inserts) != 0 {
			status, f.inserts = f.inserts[0], f.inserts[1:]
		}
		reply["status"], reply["responder"] = status, f.class
		reply["before"] = f.said()
		if status == "ok" {
			put := []rune(argument)
			if f.takes != nil {
				put = f.takes(put)
			}
			f.put(put)
		}
		reply["after"] = f.said()
		if f.page {
			delete(reply, "before")
			delete(reply, "after")
		}
		if f.later != nil && f.lag == 0 {
			f.later(f)
		} else if f.later != nil {
			f.due = f.now().Add(f.lag)
		}
	}
	return json.Marshal(reply)
}

func (f *testField) Tree(_ context.Context, argument string, _ int, _ bool) (ports.TypingTree, error) {
	hash := ""
	if _, after, found := strings.Cut(argument, "hash="); found {
		hash = after
	}
	caps := []string{"caret", "empty"}
	if f.noCaret {
		caps = []string{"empty"}
	}
	if !f.noFocus && !f.noFocusCap {
		caps = append(caps, "focus")
	}
	if f.treeFails && f.touched {
		return ports.TypingTree{}, &ports.ReadError{Cause: fmt.Errorf("no tree"), Kind: ports.ReadFailed}
	}
	f.dripOne()
	f.trees = append(f.trees, argument)
	node := f.node(hash)
	nodes := []observe.Node{node}
	if f.unnamed && len(f.text) == 0 && !strings.HasPrefix(argument, "all") {
		nodes = nil
	}
	input := func(id observe.NodeID, view int, text string, focus bool) observe.Node {
		members := map[string]any{"empty": text == ""}
		if !f.noFocus {
			members["fid"] = view
			if focus {
				members["focus"] = true
			}
		}
		raw, _ := json.Marshal(members)
		value := text
		if text == "" {
			value = "Other"
		}
		return observe.Node{ID: id, Class: f.class, Field: true, Value: value, Raw: raw}
	}
	if f.above && !f.moved {
		nodes = append([]observe.Node{input(1, 8, "", false)}, nodes...)
	}
	if f.below && f.moved {
		nodes = append(nodes, input(node.ID+1, 9, f.belowText, false))
	}
	if f.next != nil { // the field focus may move to
		nodes = append(nodes, input(node.ID+2, 10, string(f.next), f.advanced))
	}
	if f.moves && f.moved {
		indicator := observe.Node{ID: node.ID, Class: "_UIScrollViewScrollIndicator", Value: "0%"}
		node.ID += 6
		nodes = []observe.Node{indicator, node}
	}
	nodes = append(nodes, f.extra...)
	if f.gone && f.touched {
		nodes = nodes[1:]
	}
	if f.holder != nil && !f.noFocus {
		nodes = marked(nodes, f.holder(f))
	}
	return ports.TypingTree{Nodes: nodes, Caps: caps}, nil
}

// marked is nodes with the focus mark on the input of view, and on no other.
func marked(nodes []observe.Node, view int) []observe.Node {
	out := slices.Clone(nodes)
	for i := range out {
		members := map[string]any{}
		_ = json.Unmarshal(out[i].Raw, &members)
		delete(members, "focus")
		if fid, ok := members["fid"].(float64); ok && int(fid) == view {
			members["focus"] = true
		}
		out[i].Raw, _ = json.Marshal(members)
	}
	return out
}

func (f *testField) ForgetPlan(_ context.Context, plan model.PlanID) {
	f.forgot = append(f.forgot, plan)
}
func (f *testField) MainThreadWait(context.Context) (time.Duration, bool) { return 0, false }
func (f *testField) DevicesUp(context.Context) (int, error)               { return f.devices, nil }
func (f *testField) Close()                                               {}

// fieldScreen is the whole screen with the one field on it.
type fieldScreen struct {
	ports.Observer
	field *testField
}

func (s *fieldScreen) Read(context.Context, bool) (ports.Screen, error) {
	nodes := []observe.Node{s.field.node("")}
	if !s.field.brought || s.field.touched {
		nodes = append(nodes, s.field.extra...)
	}
	return ports.Screen{Nodes: nodes, Cut: s.field.cut, Locator: []locator.Node{}, Orientation: model.Portrait,
		Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}}, nil
}
func (s *fieldScreen) Hits(_ context.Context, ids []observe.NodeID) (map[observe.NodeID]ports.Hit, error) {
	out := map[observe.NodeID]ports.Hit{}
	for _, id := range ids {
		hit := !slices.Contains(s.field.covered, id)
		out[id] = ports.Hit{Hit: &hit}
	}
	return out, nil
}
func (s *fieldScreen) Activity(context.Context) (uint64, bool) { return 0, s.field.lag > 0 }
func (s *fieldScreen) AwaitPresent(context.Context, uint64, time.Duration) error {
	return nil
}
func (s *fieldScreen) Search(ctx context.Context, _ uint32) (ports.Screen, error) {
	return s.Read(ctx, false)
}

func (s *fieldScreen) LastChangeAge(context.Context) (time.Duration, bool) { return time.Second, true }
func (s *fieldScreen) AnimationPending(context.Context) bool {
	if s.field.animating > 0 {
		s.field.animating--
		return true
	}
	return false
}

// typingDevice injects one plan into the field.
type typingDevice struct { //nolint:govet // one value per plan
	*still
	field *testField
	steps []byte
}

func (d *typingDevice) Inject(_ context.Context, plan *model.InputPlan, id model.RequestID, _ model.Budget) (model.ActionReceipt, error) {
	n := d.field.plans
	d.field.plans++
	d.field.landLate()
	unknown := model.Fail(model.CodeOutcomeUnknown, model.StageInject, model.EffectUnknown, "the injector wait expired")
	if d.field.late != nil && d.field.late(n) {
		d.field.pending = d.steps
		return nil, unknown
	}
	if d.field.notDone != nil && d.field.notDone(n) {
		return nil, fmt.Errorf("the injector did not report the plan done")
	}
	d.field.apply(d.steps)
	if d.field.half != nil && d.field.half(n) {
		return nil, unknown
	}
	return model.DeliveredReceipt{Receipt: model.Receipt{Session: plan.Session, AppEpoch: plan.AppEpoch, RequestID: id,
		At: d.clock.Now() + 1, InjectorPlan: model.PlanID(n + 1)}}, nil
}

func typeBox(t *testing.T, f *testField) *box {
	t.Helper()
	b := newBox(t)
	b.field = f
	return b
}

func holds(t *testing.T, f *testField, want string, backspaces int) {
	t.Helper()
	if string(f.text) != want || f.backspaces != backspaces {
		t.Fatalf("the field holds %q after %d backspaces, want %q after %d", string(f.text), f.backspaces, want, backspaces)
	}
}

func TestTypeAtACaretOrOverASelectionErasesNothing(t *testing.T) {
	for _, c := range []struct {
		name, text, typed, want, compare string
		caret                            []int
	}{
		{"r12: the caret between the letters", "ab", "x", "axb", "insertion", []int{1}},
		{"the caret at the start", "ab", "xy", "xyab", "insertion", []int{0}},
		{"the caret at the end", "ab", "xy", "abxy", "content", []int{2}},
		{"a selection replaced", "hello", "z", "helz", "insertion", []int{3, 5}},
		{"a selection replaced by more keys", "hello", "ipp", "hippo", "", []int{1, 4}},
		{"emoji beside the caret", "a\U0001F680b", "x", "a\U0001F680xb", "insertion", []int{2}},
		{"shifted characters", "", "Hi, @You!", "Hi, @You!", "content", nil},
	} {
		argv := []string{"type", c.typed}
		if !gesture.PlainText(c.typed) {
			argv = append(argv, "--via", "hid")
		}
		t.Run(c.name, func(t *testing.T) {
			f := field(c.text, c.caret...)
			got := typeBox(t, f).run("one", argv...)
			has(t, got, `"via":"hid"`)
			has(t, got, `"injector":"done","ok":true,"check":"ok"`)
			if c.compare != "" {
				has(t, got, `"compare":"`+c.compare+`"`)
			}
			holds(t, f, c.want, 0)
			if got.outcome.Code != 0 {
				t.Fatalf("exit %d %+v", got.outcome.Code, got.outcome.Err)
			}
		})
	}
}

// first delivers got in place of the first plan's text; a retype is exact.
func first(got string) func(int, []rune) []rune {
	return func(plan int, text []rune) []rune {
		if plan == 0 {
			return []rune(got)
		}
		return text
	}
}

// firstTry delivers got in place of the first try at a text typed into an empty field: its first key alone (plan 0), then the
// rest (plan 1). Retypes are exact.
func firstTry(got string) func(int, []rune) []rune {
	return func(plan int, text []rune) []rune {
		switch plan {
		case 0:
			return []rune(got)[:1]
		case 1:
			return []rune(got)[1:]
		}
		return text
	}
}

func TestLostOrDoubledKeysInsideTheTextEraseNothingAndFail(t *testing.T) {
	for _, c := range []struct{ text, got, after string }{{"hello", "hllo", "ahllob"}, {"x", "xx", "axxb"}} {
		f := field("ab", 1)
		f.mangle = first(c.got)
		got := typeBox(t, f).run("one", "type", c.text)
		has(t, got, `"ok":false`)
		has(t, got, `"check":"mismatch: the typed text is not whole at one place beside the earlier text; nothing erased"`)
		has(t, got, `"error":"verify"`)
		holds(t, f, c.after, 0)
		if got.outcome.Code != 10 {
			t.Fatalf("exit %d, want 10 (a field that does not hold the text is never ok)", got.outcome.Code)
		}
	}
}

// 12-08 (lab 3, 8 Wikipedia devices): "70de7e0xy3zu6..." read back "70de7e70de7e0xy3zu6..." in 10 of 200 plans, 6 of them ok.
func TestTheStartOfTheTextIsNeverTypedTwiceIntoAnEmptyField(t *testing.T) {
	const text = "70de7e0xy3zu6tfj"
	f := field("")
	f.doubleStart = 6
	f.animating = 3
	got := typeBox(t, f).run("one", "type", text, "--via", "hid", "--clear")
	has(t, got, `"injector":"done","ok":true,"check":"ok"`)
	holds(t, f, text, 1) // --clear's backspace only
	if f.typedPlans != 2 || f.animating != 0 {
		t.Fatalf("%d plans typed text, animation asked until %d: want the first key alone, then the rest once the screen is quiet",
			f.typedPlans, f.animating)
	}
}

func TestARetypeIntoAnEmptyFieldNeverTypesTheStartTwice(t *testing.T) {
	f := field("")
	f.doubleStart = 3
	f.mangle = func(plan int, text []rune) []rune {
		if plan == 1 { // the rest after the first key loses one
			return text[1:]
		}
		return text
	}
	got := typeBox(t, f).run("one", "type", "appear", "--via", "hid")
	has(t, got, `"check":"ok after 1 retype"`)
	holds(t, f, "appear", 5)
}

func TestAFieldWhoseNodeMovesIsStillTheFieldTyped(t *testing.T) {
	for _, c := range []struct {
		earlier, want string
		backspaces    int
	}{{"old ", "old appear", 5}, {"", "appear", 5}} {
		f := field(c.earlier)
		f.moves = true
		lossy := 0 // the plan that types the text, or its rest after the first key into an empty field
		if c.earlier == "" {
			lossy = 1
		}
		f.mangle = func(plan int, text []rune) []rune {
			if plan == lossy {
				return text[1:]
			}
			return text
		}
		got := typeBox(t, f).run("one", "type", "appear", "--via", "hid")
		has(t, got, `"check":"ok after 1 retype"`)
		holds(t, f, c.want, c.backspaces)
	}
}

// Review of #2386: backspaces that land one per read, for longer than a native field's clear deadline, are waited for.
func TestARetypeWaitsForBackspacesStillLanding(t *testing.T) {
	f := field("old ")
	f.slowBackspaces = true
	f.mangle = first("123456789ab")
	got := typeBox(t, f).run("one", "type", "0123456789ab", "--via", "hid")
	has(t, got, `"check":"ok after 1 retype"`)
	holds(t, f, "old 0123456789ab", 11)
}

// Review of #2386: a text too long for one plan is refused before its first key, even into an empty field.
func TestATextTooLongForAPlanSendsNoKey(t *testing.T) {
	f := field("")
	got := typeBox(t, f).run("one", "type", strings.Repeat("a", gesture.MaxSteps), "--via", "hid")
	has(t, got, `split it`)
	if f.plans != 0 {
		t.Fatalf("%d plans before the refusal", f.plans)
	}
}

// Review of #2386: a field is named by its place among the inputs only while the inputs are the same. An input above it that
// scrolls off must not make the typed field read as that input, whose emptiness would prove the user's text this call's.
func TestAnInputThatScrollsOffNeverMakesTheUsersTextOurs(t *testing.T) {
	for _, c := range []struct {
		name         string
		below, focus bool
	}{{"one scrolls off", false, true}, {"one scrolls off, one of its class scrolls in", true, true},
		{"one scrolls off, observer without focus", false, false}, {"a swap, observer without focus", true, false}} {
		t.Run(c.name, func(t *testing.T) {
			f := field("pp")
			f.above, f.below, f.noFocus = true, c.below, !c.focus
			got := typeBox(t, f).run("one", "type", "appear", "--via", "hid")
			holds(t, f, "ppappear", 0)
			if c.focus { // the focused field is the one typed into, wherever it moved
				has(t, got, `"ok":true,"check":"ok"`)
				return
			}
			has(t, got, `"ok":false`) // no proof which input it is: nothing erased, never ok
		})
	}
}

// Review of #2386 round 3: the app moves focus to the next input mid-text (an OTP's next box, holding text): nothing is
// erased there or typed again, and the call fails.
func TestFocusMovingToTheNextInputErasesNothingThere(t *testing.T) {
	f := field("")
	f.next, f.advanceAt = []rune("5551234"), 3
	got := typeBox(t, f).run("one", "type", "123456", "--via", "hid")
	has(t, got, `"ok":false`)
	has(t, got, `no longer has focus; nothing erased or typed again`)
	holds(t, f, "123", 0)
	if string(f.next) != "5551234456" {
		t.Fatalf("the next input holds %q", string(f.next))
	}
}

// Review of #2386 round 3: an app that formats the text and ends editing still typed it: the call is ok.
func TestAFieldThatFormatsAndEndsEditingIsOk(t *testing.T) {
	f := field("")
	f.resign = true
	f.mangle = func(plan int, text []rune) []rune {
		if plan == 1 {
			return []rune("55) 123-4567")
		}
		return []rune("(5")
	}
	got := typeBox(t, f).run("one", "type", "5551234567", "--via", "hid")
	has(t, got, `"ok":true,"check":"ok: the app changed the text`)
	holds(t, f, "(555) 123-4567", 0)
}

// Review of #2386 round 3 (C): every key lost, while an input holding exactly the text appears: never ok, never typed again.
func TestAnotherInputHoldingTheTextIsNotTheTypedField(t *testing.T) {
	f := field("")
	f.below, f.belowText = true, "a@b.co"
	f.mangle = func(int, []rune) []rune { return nil }
	got := typeBox(t, f).run("one", "type", "a@b.co", "--via", "hid")
	has(t, got, `"ok":false`)
	has(t, got, `the focused field shows none of the typed text; nothing typed again`)
	if f.typedPlans != 2 || f.backspaces != 0 {
		t.Fatalf("%d typing plans, %d backspaces", f.typedPlans, f.backspaces)
	}
}

// Review of #2386 round 4: a password field focused again clears on the first key; a new one as long as the old shows as
// many bullets. Its keyed hash proves the text.
func TestASecureFieldReenteredWithAsManyCharactersIsOk(t *testing.T) {
	f := field("pass")
	f.secure, f.clearOnType, f.stdin = true, true, "word\n"
	got := typeBox(t, f).run("one", "type", "--secret")
	has(t, got, `"ok":true,"check":"ok","compare":"hash"`)
	holds(t, f, "word", 0)
}

// Review of #2386 round 5: a focused password field whose keyed hash shows it does not hold the text is never ok, and one that
// already held the text before typing is not proof the keys arrived.
func TestAPasswordFieldNotHoldingTheTextIsNeverOk(t *testing.T) {
	f := field("pass")
	f.secure, f.stdin = true, "word\n"
	f.mangle = func(int, []rune) []rune { return nil } // every key lost
	got := typeBox(t, f).run("one", "type", "--secret")
	has(t, got, `"ok":false`)
	holds(t, f, "pass", 0)
	// It held the text already: not proof the keys arrived, so not judged on the first read; after the wait it holds the
	// text, which is said as unverified (round 6: re-entering the same password, cleared by its first key, is not a failure).
	for _, lost := range []bool{true, false} {
		g := field("word")
		g.secure, g.clearOnType, g.stdin = true, !lost, "word\n" // a key that arrives clears it
		if lost {
			g.mangle = func(int, []rune) []rune { return nil }
		}
		got := typeBox(t, g).run("one", "type", "--secret")
		has(t, got, `"ok":true,"check":"unverified: the focused password field holds the text, as it did before typing"`)
		holds(t, g, "word", 0)
	}
}

// Review of #2386 round 5: the same on the echo path (two devices up), a secure field included.
func TestAnEchoIntoAFocusedPasswordFieldThatShowsNothingFails(t *testing.T) {
	f := field("pass")
	f.secure, f.devices, f.stdin = true, 2, "word\n"
	f.mangle = func(int, []rune) []rune { return nil }
	got := typeBox(t, f).run("one", "type", "--secret")
	has(t, got, `"ok":false,"error":"verify","check":"opaque input: the focused field shows none of the typed text`)
}

// Review of #2386 round 4: a secret echoed key by key (two devices up) whose focused field shows none of it is never ok.
func TestAnEchoIntoAFocusedFieldThatShowsNothingFails(t *testing.T) {
	f := field("")
	f.devices, f.hosted, f.stdin = 2, false, "word\n"
	f.mangle = func(int, []rune) []rune { return nil }
	got := typeBox(t, f).run("one", "type", "--secret")
	has(t, got, `"ok":false,"error":"verify","check":"opaque input: the focused field shows none of the typed text`)
}

// Review of #2386 round 4: the app ends editing while the field is cleared: no more backspaces, no retype.
func TestFocusLostWhileClearingStopsTheRetype(t *testing.T) {
	f := field("")
	f.slowBackspaces, f.resignOnBackspace = true, true
	f.mangle = firstTry("123456789ab")
	got := typeBox(t, f).run("one", "type", "0123456789ab", "--via", "hid")
	has(t, got, `"ok":false`)
	has(t, got, `lost focus while it was cleared; nothing erased or typed again after that`)
	if f.plans != 3 {
		t.Fatalf("%d plans, want the first key, the rest and one run of backspaces", f.plans)
	}
}

// Review of #2386 round 4: a field focused only once keys landed is not proved the one typed into: nothing erased.
func TestAFocusMarkSeenOnlyAfterTypingProvesNothing(t *testing.T) {
	f := field("old ")
	f.focusLate = true
	f.mangle = first("ppear")
	got := typeBox(t, f).run("one", "type", "appear", "--via", "hid")
	has(t, got, `"ok":false`)
	holds(t, f, "old ppear", 0)
}

// Review of #2386 round 4: a starved app whose keys all land five seconds late is waited for, not failed.
func TestKeysThatAllLandLateAreWaitedFor(t *testing.T) {
	f := field("x")
	f.holdReads = 20
	got := typeBox(t, f).run("one", "type", "abcd", "--via", "hid")
	has(t, got, `"injector":"done","ok":true,"check":"ok"`)
	holds(t, f, "xabcd", 0)
}

// Review of #2386 (B): an input appearing elsewhere does not fail a type that arrived whole into a field with text.
func TestAnInputAppearingElsewhereDoesNotFailAWholeType(t *testing.T) {
	f := field("ab")
	f.below = true
	f.moves = false
	got := typeBox(t, f).run("one", "type", "xy", "--via", "hid")
	has(t, got, `"ok":true,"check":"ok"`)
	holds(t, f, "abxy", 0)
}

// 12-08 (lab 3): 95 of 200 fields were still filling when the check judged them, and whole 3 s later.
func TestKeysStillLandingAreWaitedForNotRetyped(t *testing.T) {
	f := field("x")
	f.drip = true
	got := typeBox(t, f).run("one", "type", "0123456789abcdef", "--via", "hid")
	has(t, got, `"injector":"done","ok":true,"check":"ok"`)
	holds(t, f, "x0123456789abcdef", 0)

	// keys that stop landing for longer than a native field's still window, then go on: still waited for
	g := field("x")
	g.drip, g.pauseAt = true, 4
	got = typeBox(t, g).run("one", "type", "0123456789", "--via", "hid")
	has(t, got, `"injector":"done","ok":true,"check":"ok"`)
	holds(t, g, "x0123456789", 0)
}

// #2960 (lab 7, 4.38.39, ten CPU hogs on eight CPUs): the first read after typing already held the start of the text (10 of 20
// characters), and the starved app then stopped for longer than a native field's still window. The check judged it at 1.8 s
// and retyped while the other keys were still landing, so the field could not be cleared. Keys of this call that are still
// arriving show on the first read as well as between two reads.
func TestKeysThatStopRightAfterTheFirstReadAreWaitedFor(t *testing.T) {
	f := field("x")
	f.drip, f.pauseAt = true, 1
	got := typeBox(t, f).run("one", "type", "0123456789", "--via", "hid")
	has(t, got, `"injector":"done","ok":true,"check":"ok"`)
	holds(t, f, "x0123456789", 0)
}

func TestLostKeysAreRetypedAndOnlyTheyAreDeleted(t *testing.T) {
	for _, c := range []struct{ earlier, want string }{{"old ", "old appear"}, {"", "appear"}} {
		f := field(c.earlier)
		f.mangle = first("aper")
		if c.earlier == "" {
			f.mangle = firstTry("aper")
		}
		got := typeBox(t, f).run("one", "type", "appear")
		has(t, got, `"check":"ok after 1 retype"`)
		has(t, got, `"retype_gap_ms":120`)
		holds(t, f, c.want, 4)
	}
}

// A field that does not give its characters back is never typed into again: the text would stand there twice.
func TestAFieldThatCannotBeClearedIsNotTypedAgain(t *testing.T) {
	for _, earlier := range []string{"", "old "} {
		f := field(earlier)
		f.keepsText = true
		f.mangle = func(_ int, text []rune) []rune { return text[:max(1, len(text)-2)] }
		got := typeBox(t, f).run("one", "type", "appear")
		has(t, got, `"ok":false`)
		has(t, got, `characters and could not be cleared`)
		if again := strings.Count(string(f.text), "a"); again > 2 || len(f.text) > len(earlier)+len("appear") {
			t.Errorf("over %q the field holds %q: the text was typed again", earlier, string(f.text))
		}
	}
}

func TestAFieldThatKeepsLosingKeysFailsAfterTwoRetypes(t *testing.T) {
	f := field("")
	f.mangle = func(_ int, text []rune) []rune { // the rest after the first key loses two
		if len(text) < 3 {
			return text
		}
		return text[:len(text)-2]
	}
	got := typeBox(t, f).run("one", "type", "appear")
	has(t, got, `"ok":false`)
	has(t, got, `"check":"mismatch: the field holds 4 characters where 6 were typed, after 2 retypes (other characters)","compare":"content","error":"verify"`)
	holds(t, f, "appe", 8)
	if got.outcome.Code != 10 || got.outcome.Err == nil || got.outcome.Err.Effect != "applied" {
		t.Fatalf("outcome %+v %+v", got.outcome, got.outcome.Err)
	}
}

func TestASecureFieldWithTextIsNeverErased(t *testing.T) {
	for _, caret := range []int{1, 4} {
		f := field("pass", caret)
		f.secure, f.stdin = true, "word\n"
		f.mangle = first("wrd")
		got := typeBox(t, f).run("one", "type", "--secret")
		has(t, got, `"text":"<secret: 4 chars>","via":"hid"`)
		has(t, got, `"ok":false,"check":"mismatch: the typed text is not whole at one place beside the earlier text; nothing erased"`)
		has(t, got, `"field_secure":true`)
		if len(f.text) != 7 || f.backspaces != 0 {
			t.Fatalf("the field holds %d characters after %d backspaces", len(f.text), f.backspaces)
		}
	}
	f := field("pass", 2)
	f.secure, f.stdin = true, "word\n"
	has(t, typeBox(t, f).run("one", "type", "--secret"), `"check":"ok","compare":"length"`)
	holds(t, f, "pawordss", 0)
}

// A secret on stdin with no line ending (the live canvas sends its typed text so) is typed whole, as one with "\n" is; text after
// the first line is not typed.
func TestASecretWithNoNewlineIsTypedWhole(t *testing.T) {
	for _, stdin := range []string{"word", "word\n", "word\r\n", "word\nmore"} {
		f := field("")
		f.secure, f.stdin = true, stdin
		has(t, typeBox(t, f).run("one", "type", "--secret"), `"text":"<secret: 4 chars>"`)
		holds(t, f, "word", 0)
	}
}

func TestASecretIsNeverSaidQueriedOrJournaledInTheClear(t *testing.T) {
	f := field("")
	f.secure, f.stdin = true, "hunter2-Secret\r\n"
	b := typeBox(t, f)
	got := b.run("one", "type", "--secret")
	has(t, got, `"check":"ok","compare":"hash"`)
	has(t, got, `"verify":"skipped: the field query logs the field contents","field_secure":true`)
	holds(t, f, "hunter2-Secret", 0)
	if strings.Contains(got.raw, "hunter2") || slices.ContainsFunc(f.asked, func(a string) bool { return strings.HasPrefix(a, "query") }) {
		t.Fatalf("asked %v, reply %s", f.asked, got.raw)
	}
	if len(f.salts) != 1 || f.salts[0] == 0 || len(f.forgot) != 1 || f.forgot[0] != 1 {
		t.Fatalf("salts %v, forgotten plans %v", f.salts, f.forgot)
	}
	for _, record := range b.records.kept {
		if strings.Contains(string(record), "hunter2") || strings.Contains(string(record), `"echo"`) {
			t.Fatalf("record %s", record)
		}
	}
}

func TestARepeatedRequestTypesNothing(t *testing.T) {
	for _, text := range []string{"abc", "café"} {
		f := field("")
		b := typeBox(t, f)
		has(t, b.run("one", "type", text), `"ok":true`)
		again := b.run("one", "type", text)
		has(t, again, `"check":"unverified: this request already reached the device; nothing was typed again"`)
		holds(t, f, text, 0)
		if again.outcome.Code != 10 {
			t.Fatalf("exit %d", again.outcome.Code)
		}
	}
}

func TestTheObserverInsertAsksAgainOnlyAfterNoFieldHadFocus(t *testing.T) {
	f := field("a")
	f.inserts = []string{"no-first-responder", "no-first-responder", "ok"}
	got := typeBox(t, f).run("one", "type", "é \U0001F680")
	has(t, got, `"via":"text","focus_wait_s":`)
	has(t, got, `"observer":"ok","ok":true,"field":"a`)
	has(t, got, `"field_secure":"unknown"`)
	holds(t, f, "aé \U0001F680", 0)

	g := field("a")
	g.inserts = []string{"responder-not-key-input"}
	refused := typeBox(t, g).run("one", "type", "é")
	has(t, refused, `"error":"no-effect","message":"nothing was typed: no focused text input. Tap the field first"`)
	if refused.outcome.Code != 18 || refused.outcome.Err.Effect != "none" {
		t.Fatalf("outcome %+v %+v", refused.outcome, refused.outcome.Err)
	}
}

func TestNoFocusTypesNothing(t *testing.T) {
	f := field("a")
	f.unfocused = true
	got := typeBox(t, f).run("one", "type", "x")
	has(t, got, `"error":"no-effect"`)
	holds(t, f, "a", 0)
	if f.plans != 0 {
		t.Fatalf("%d plans", f.plans)
	}
}

func TestAControlledFieldIsTypedOneAcknowledgedKeyAtATime(t *testing.T) {
	f := field("")
	f.class = "RCTUITextField"
	lost := 0
	f.mangle = func(plan int, text []rune) []rune {
		if plan == 2 {
			lost++
			return nil
		}
		return text
	}
	got := typeBox(t, f).run("one", "type", "user")
	has(t, got, `"pacing":"ack","keys_sent":5,"repairs":1`)
	has(t, got, `"ok":true,"check":"ok after 1 repair","compare":"content","got":"user","field_secure":false,"field":"user","responder":"RCTUITextField"`)
	holds(t, f, "user", 0)

	// one key over a selection: stock typed it over, then judged it as a mismatch or erased the rest
	g := field("hello", 3, 5)
	g.class = "RCTUITextField"
	has(t, typeBox(t, g).run("one", "type", "z"), `"ok":true,"check":"ok","compare":"insertion","got":"helz"`)
	holds(t, g, "helz", 0)

	// a key the app moved inside what the field held: nothing is deleted
	h := field("ab", 1)
	h.class = "RCTUITextField"
	h.mangle = func(int, []rune) []rune { return []rune("qq") }
	failed := typeBox(t, h).run("one", "type", "x")
	has(t, failed, `"ok":false,"error":"verify","reason":"changed"`)
	holds(t, h, "aqqb", 0)
}

// Asking for the whole tree makes every table build the rows nobody sees (50 for 11 on the screen, 0.25 s).
func TestTheWholeTreeIsReadOnlyWhenTheScreenDoesNotShowTheField(t *testing.T) {
	yes := true
	other := func(class string, secure bool) []observe.Node {
		return []observe.Node{{ID: 40, Class: class, Field: true, Visible: &yes, Value: "Password", Label: "Password", Secure: secure}}
	}
	for name, c := range map[string]struct {
		change func(*testField)
		secure string
		whole  bool
	}{
		"a plain field":                        {func(*testField) {}, "false", false},
		"a secure field":                       {func(f *testField) { f.secure = true }, "true", false},
		"a secure field of its class beside":   {func(f *testField) { f.extra = other("UITextField", true) }, "true", false},
		"a secure field of another class":      {func(f *testField) { f.extra = other("AppSecureField", true) }, "false", false},
		"an empty field nobody named":          {func(f *testField) { f.unnamed, f.text, f.start, f.end = true, nil, 0, 0 }, "false", true},
		"the same, secure: the app says so":    {func(f *testField) { f.unnamed, f.secure, f.text, f.start, f.end = true, true, nil, 0, 0 }, "true", false},
		"an observer that marks no focus":      {func(f *testField) { f.noFocus = true }, "false", true},
		"a focus that no field is marked with": {func(f *testField) { f.holder = func(*testField) int { return -1 } }, "false", true},
	} {
		t.Run(name, func(t *testing.T) {
			f := field("a")
			c.change(f)
			got := typeBox(t, f).run("one", "type", "b", "--no-check", "--no-verify")
			has(t, got, `"field_secure":`+c.secure)
			if whole := slices.Contains(f.trees, "all noweb"); whole != c.whole {
				t.Fatalf("the reads were %q", f.trees)
			}
		})
	}
}

func TestAHostedFieldWithTwoDevicesUpEchoesEveryCharacter(t *testing.T) {
	f := field("")
	f.hosted, f.devices = true, 2
	got := typeBox(t, f).run("one", "type", "mail")
	has(t, got, `"ok":true,"check":"ok","pacing":"echo","confirmed_chars":4`)
	holds(t, f, "mail", 0)
	if f.plans != 4 {
		t.Fatalf("%d plans, want one per character", f.plans)
	}
}

func TestNoCheckAndNoVerifyOnlySendTheKeys(t *testing.T) {
	f := field("")
	got := typeBox(t, f).run("one", "type", "abc", "--no-check", "--no-verify")
	// into an empty field the first key goes alone, then the rest: two plans
	has(t, got, `"text":"abc","via":"hid","plan":2,"injector":"done","ok":true,"lead_ms":`)
	has(t, got, `"field_secure":false,`)
	holds(t, f, "abc", 0)
}

func TestReplaceAndSubmitAroundTheText(t *testing.T) {
	f := field("old name")
	got := typeBox(t, f).run("one", "type", "new", "--clear", "--submit")
	has(t, got, `"replaced":true,"submit":{"key":"return","ok":true,"return_key_on_keyboard":false`)
	if string(f.text) != "new" {
		t.Fatalf("the field holds %q", string(f.text))
	}
}

func TestIntoAFocusedFieldDoesNotTapIt(t *testing.T) {
	f := field("ab")
	got := typeBox(t, f).run("one", "type", "c", "--into", "Name")
	has(t, got, `"into":{"label":"Name","secure":false,"cls":"UITextField","c":[170,120],"tapped":false}`)
	holds(t, f, "abc", 0)
	missing := typeBox(t, field("")).run("two", "type", "c", "--into", "Nowhere", "--into-wait", "1")
	has(t, missing, `"error":"not-found","message":"no visible node labelled 'Nowhere' to type into"`)
	if missing.outcome.Code != 7 {
		t.Fatalf("exit %d", missing.outcome.Code)
	}
	slow := field("")
	slow.cut = &observe.TreeCut{Slow: true}
	missing = typeBox(t, slow).run("three", "type", "c", "--into", "Nowhere", "--into-wait", "1")
	has(t, missing, `"message":"no visible node labelled 'Nowhere' to type into, but part of the app was not read: it answered too slowly"`)
	has(t, missing, `"truncated":true,"visible":[`)
}

func TestUsageIsRefusedBeforeAnythingIsSent(t *testing.T) {
	for _, c := range []struct { //nolint:govet // read order
		argv []string
		want string
	}{
		{[]string{"type", "é", "--via", "hid"}, "no US-keyboard key for 'é'; use --via text"},
		{[]string{"type", "a", "b"}, "type takes TEXT, or REF TEXT"},
		{[]string{"type", "--secret", "pw"}, "--secret reads the text from stdin"},
		{[]string{"type", "--secret"}, "--secret: no text on stdin"},
		{[]string{"type"}, "frostline type TEXT"},
		{[]string{"type", "x", "--only", "buttons"}, "type --only is not available"},
		{[]string{"type", "x", "--submit", "nokey"}, "unknown key 'nokey'"},
	} {
		f := field("")
		got := typeBox(t, f).run("one", c.argv...)
		if got.outcome.Err == nil || !strings.Contains(got.outcome.Err.Message+got.raw, c.want) || f.plans != 0 {
			t.Errorf("%v: %+v %s, %d plans", c.argv, got.outcome.Err, got.raw, f.plans)
		}
	}
}

// --into REF resolves the ref once. The target's step before an input spends it, so it must not run again for the keys that
// follow the tap, and the tree it resolved in must not be read as the screen after.
func TestIntoARefSpendsItOnceAndDoesNotReuseItsTree(t *testing.T) {
	f := field("ab")
	f.unfocusedUntilTap = true
	b := typeBox(t, f)
	spent := 0
	b.beforeInject = func(context.Context) error {
		spent++
		if spent > 1 {
			return model.Fail(model.CodeStaleSession, model.StagePlan, model.EffectNone, "tap reference frame changed")
		}
		return nil
	}
	b.resolve = &model.Point{X: 170, Y: 120, Space: model.SpaceInterface}
	got := b.run("one", "type", "@e1~s1", "cd")
	has(t, got, `"into":{"label":"Name","secure":false,"cls":"UITextField","c":[170,120],"ref":"@e1~s1","tapped":true,"tap":{"ok":true}}`)
	holds(t, f, "abcd", 0)
	if spent != 1 || b.screenReads < 2 {
		t.Fatalf("the ref's step ran %d times, %d screen reads", spent, b.screenReads)
	}
}

func (fieldScreen) Scene(context.Context) ports.SceneHold { return ports.SceneShown }

// Typing under load (lab 8, 12-14): a web view's DOM field, empty and with no native focus mark before typing, showed no change
// in the tree for longer than an app field's deadline on the first type of a busy device, so the call said "unverified" while
// the text arrived (2 of 240 at load average 48 on 8 CPUs). A screen that held a web field waits out the web deadline.
func TestAWebFieldWhoseKeysLandLateIsWaitedFor(t *testing.T) {
	for _, hold := range []int{3, 12} {
		f := field("")
		f.class, f.holdReads = "WKWebElement", hold
		got := typeBox(t, f).run("one", "type", "abcde fghij", "--via", "hid")
		has(t, got, `"ok":true,"check":"ok"`)
		holds(t, f, "abcde fghij", 0)
	}
}
