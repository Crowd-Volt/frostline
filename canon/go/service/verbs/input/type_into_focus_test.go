package inputverbs_test

// `type --into` after its tap: the focus must be on the field it tapped (the observer's fid and focus marks), and a read that
// proves nothing either way refuses nothing.

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/domain/observe"
)

// billing is a second input below the harness field "Name" (view 7), with the observer's number for its view.
func billing() []observe.Node {
	node := otherField("Billing", "", 9, 400)
	members := map[string]any{}
	_ = json.Unmarshal(node.Raw, &members)
	members["fid"] = 9
	node.Raw, _ = json.Marshal(members)
	return []observe.Node{node}
}

// then is the view that has focus: before until the tap, first for the next polls queries, last after them.
func then(before, first, polls, last int) func(*testField) int {
	return func(f *testField) int {
		switch {
		case !f.touched:
			return before
		case f.queries <= polls:
			return first
		}
		return last
	}
}

func TestIntoTypesOnlyOnceTheTappedFieldHasFocus(t *testing.T) {
	const name, other, none, unnamed = 7, 9, 0, -1
	for _, c := range []struct { //nolint:govet // read order
		name  string
		setup func(*testField)
	}{
		{"the focus comes late", func(f *testField) { f.holder = then(none, none, 4, name) }},
		{"the old field keeps focus for a while", func(f *testField) { f.holder = then(other, other, 4, name) }},
		{"no field is marked for a while", func(f *testField) { f.holder = then(unnamed, unnamed, 4, name) }},
		// Missing evidence refuses nothing: what was accepted before is accepted still.
		{"an observer without focus marks", func(f *testField) { f.holder, f.noFocus = then(other, other, 0, other), true }},
		{"an input component holds focus for its backed field", func(f *testField) { f.holder = then(none, unnamed, 0, unnamed) }},
		{"a hosted process's field", func(f *testField) { f.holder, f.hosted = then(none, other, 0, other), true }},
		{"the tapped field left the screen", func(f *testField) { f.holder, f.gone = then(none, other, 0, other), true }},
		{"an observer that does not say it marks focus", func(f *testField) { f.holder, f.noFocusCap = then(none, other, 0, other), true }},
		{"the tree cannot be read", func(f *testField) { f.holder, f.treeFails = then(none, other, 0, other), true }},
	} {
		t.Run(c.name, func(t *testing.T) {
			f := field("")
			f.extra = billing()
			c.setup(f)
			got := typeBox(t, f).run("one", "type", "abc", "--into", "Name", "--no-check")
			if got.outcome.Code != 0 {
				t.Fatalf("exit %d %s", got.outcome.Code, got.raw)
			}
			has(t, got, `"tapped":true`)
			holds(t, f, "abc", 0)
		})
	}
}

func TestIntoRefusesWhenTheFocusWentToAnotherField(t *testing.T) {
	for _, c := range []struct { //nolint:govet // read order
		name   string
		holder func(*testField) int
	}{
		{"the tap focused another field", then(0, 9, 0, 9)},
		{"the other field kept the focus", then(9, 9, 0, 9)},
		{"the focus came late, on another field", then(0, 0, 2, 9)},
		{"no input was marked at first", then(-1, -1, 2, 9)},
	} {
		t.Run(c.name, func(t *testing.T) {
			f := field("")
			f.extra, f.holder = billing(), c.holder
			got := typeBox(t, f).run("one", "type", "abc", "--into", "Name", "--clear")
			has(t, got, `"error":"no-effect","message":"tapped 'Name' but the focus went to 'Billing'"`)
			if got.outcome.Code == 0 || f.plans != 1 { // the tap, and nothing after it
				t.Fatalf("exit %d, %d plans: %s", got.outcome.Code, f.plans, got.raw)
			}
			if f.queries < 5 {
				t.Fatalf("refused after %d queries: a late focus must be waited for", f.queries)
			}
		})
	}
}

// A device slowed three times takes three times as long to give the focus.
func TestIntoWaitsLongerForTheFocusOfASlowedDevice(t *testing.T) {
	f := field("")
	f.extra, f.holder = billing(), then(9, 9, 20, 7)
	b := typeBox(t, f)
	b.scale = 3
	got := b.run("one", "type", "abc", "--into", "Name", "--no-check")
	if got.outcome.Code != 0 {
		t.Fatalf("exit %d %s", got.outcome.Code, got.raw)
	}
	holds(t, f, "abc", 0)
}

// The refusal names the field that has the focus as the screen listed it, never by what it holds.
func TestIntoNamesTheFieldThatTookTheFocus(t *testing.T) {
	for _, c := range []struct { //nolint:govet // read order
		name   string
		change func(*observe.Node)
		want   string
	}{
		{"by its identifier", func(n *observe.Node) { n.Label, n.Identifier = "", "billing-zip" }, "'billing-zip'"},
		{"by its class when it has no name", func(n *observe.Node) { n.Label, n.Value = "", "4111 1111" }, "'UITextField'"},
		{"by the placeholder an empty field shows", func(n *observe.Node) {
			n.Label, n.Value, n.Raw = "", "Zip code", json.RawMessage(`{"fid":9,"empty":true}`)
		}, "'Zip code'"},
		{"a password field", func(n *observe.Node) { n.Secure = true }, "'<secure field>'"},
		{"one of the same name", func(n *observe.Node) { n.Label = "name" }, "another field of that name"},
	} {
		f := field("")
		f.extra, f.holder = billing(), then(0, 9, 0, 9)
		c.change(&f.extra[0])
		f.covered = []observe.NodeID{9} // of two fields of one name --into takes the one a touch reaches
		got := typeBox(t, f).run("one", "type", "abc", "--into", "Name")
		message, _ := got.reply["message"].(string)
		if want := "tapped 'Name' but the focus went to " + c.want; message != want {
			t.Fatalf("%s: %q, want %q: %s", c.name, message, want, got.raw)
		}
	}
}

// A tap that brings up a field of its own (a search or a composer in a sheet, the tapped field still under it) types there, as
// before, and the reply names it. Only an input that was on the screen tapped is a wrong one.
func TestIntoAFieldTheTapBroughtUpTakesTheText(t *testing.T) {
	f := field("")
	f.extra, f.holder, f.brought = billing(), then(0, 9, 0, 9), true
	got := typeBox(t, f).run("one", "type", "abc", "--into", "Name", "--no-check")
	if got.outcome.Code != 0 {
		t.Fatalf("exit %d %s", got.outcome.Code, got.raw)
	}
	has(t, got, `"tapped":true,"tap":{"ok":true},"focus_moved_to":"Billing"}`)
	holds(t, f, "abc", 0)
}

// The focused field holds the target's text and no other listed field does, but the observer marks another one focused: the
// field is tapped.
func TestIntoTapsWhenTheFocusMarkNamesAnotherField(t *testing.T) {
	f := field("ab")
	f.extra, f.holder = billing(), then(9, 7, 0, 7)
	got := typeBox(t, f).run("one", "type", "c", "--into", "Name")
	if sent := into(t, got); !strings.Contains(sent, `"tapped":true`) {
		t.Fatalf("not tapped: %s", sent)
	}
}
