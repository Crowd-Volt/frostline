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
	// noCaret: the observer has no caret verb.
	noCaret bool
	// insert is the observer's answer to its own insert, in turn.
	inserts []string
	hosted  bool
	devices int
	stdin   string

	plans, typedPlans, backspaces int
	forgot                        []model.PlanID
	salts                         []int
	asked                         []string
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

func (f *testField) put(s []rune) {
	f.text = slices.Concat(f.text[:f.start], s, f.text[f.end:])
	f.start += len(s)
	f.end = f.start
}

func (f *testField) backspace() {
	f.backspaces++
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
			f.unfocusedUntilTap = false
		case usage == 225:
			shift = kind == gesture.KeyDown
		case usage == 227:
			command = kind == gesture.KeyDown
		case kind != gesture.KeyDown:
		case command && usage == 4:
			f.start, f.end = 0, len(f.text)
		case usage == 42:
			f.backspace()
		case usage == 40:
		default:
			if c, ok := table[gesture.TextKey{Usage: usage, Shift: shift}]; ok {
				typed = append(typed, c)
			}
		}
	}
	if len(typed) != 0 {
		if f.mangle != nil {
			typed = f.mangle(f.typedPlans, typed)
		}
		f.typedPlans++
		f.put(typed)
	}
}

func (f *testField) shown() string {
	if f.secure {
		return strings.Repeat("•", len(f.text))
	}
	return string(f.text)
}

func (f *testField) node(hash string) observe.Node {
	yes := true
	members := map[string]any{"i": 3, "cls": f.class, "field": true, "vis": true, "f": []float64{20, 100, 300, 40},
		"c": []float64{170, 120}, "label": "Name", "empty": len(f.text) == 0}
	value := f.shown()
	if len(f.text) == 0 {
		value = "Placeholder"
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
		reply["still_first_responder"] = 0 // the observer writes this one as 1 or 0
		if !f.unfocused && !f.unfocusedUntilTap {
			reply["still_first_responder"] = 1
		}
		if f.unfocused || f.unfocusedUntilTap {
			reply["status"] = "no-first-responder"
			break
		}
		reply["responder"] = f.class
		if f.secure {
			reply["after"] = fmt.Sprintf("<secure: %d chars>", len(f.text))
		} else {
			reply["after"] = string(f.text)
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
		if status == "ok" {
			f.put([]rune(argument))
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
	return ports.TypingTree{Nodes: append([]observe.Node{f.node(hash)}, f.extra...), Caps: caps}, nil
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
	return ports.Screen{Nodes: append([]observe.Node{s.field.node("")}, s.field.extra...), Locator: []locator.Node{}, Orientation: model.Portrait,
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
func (s *fieldScreen) Activity(context.Context) (uint64, bool)             { return 0, false }
func (s *fieldScreen) LastChangeAge(context.Context) (time.Duration, bool) { return time.Second, true }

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

func TestLostOrDoubledKeysInsideTheTextEraseNothing(t *testing.T) {
	for _, c := range []struct{ text, got, after string }{{"hello", "hllo", "ahllob"}, {"x", "xx", "axxb"}} {
		f := field("ab", 1)
		f.mangle = first(c.got)
		got := typeBox(t, f).run("one", "type", c.text)
		has(t, got, `"check":"unverified: the typed text is not whole at one place beside the earlier text; nothing erased"`)
		has(t, got, `"ok":true`)
		holds(t, f, c.after, 0)
	}
}

func TestLostKeysAreRetypedAndOnlyTheyAreDeleted(t *testing.T) {
	for _, c := range []struct{ earlier, want string }{{"old ", "old appear"}, {"", "appear"}} {
		f := field(c.earlier)
		f.mangle = first("aper")
		got := typeBox(t, f).run("one", "type", "appear")
		has(t, got, `"check":"ok after 1 retype"`)
		has(t, got, `"retype_gap_ms":120`)
		holds(t, f, c.want, 4)
	}
}

func TestAFieldThatKeepsLosingKeysFailsAfterTwoRetypes(t *testing.T) {
	f := field("")
	f.mangle = func(_ int, text []rune) []rune { return text[:len(text)-2] }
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
		has(t, got, `"check":"unverified:`)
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
	got := typeBox(t, f).run("one", "type", "abc", "--no-check", "--no-verify", "--no-wait")
	has(t, got, `"text":"abc","via":"hid","plan":1,"injector":"done","ok":true,"field_secure":false,"cmd":"type"`)
	holds(t, f, "abc", 0)
}

func TestReplaceAndSubmitAroundTheText(t *testing.T) {
	f := field("old name")
	got := typeBox(t, f).run("one", "type", "new", "--replace", "--submit")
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
