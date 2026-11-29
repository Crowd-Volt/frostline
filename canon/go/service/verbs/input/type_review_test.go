package inputverbs_test

// The cases of the review of `type` (REVIEW-1773): which field --into types into, when the focused field is left alone,
// a selection the new text extends, and an input whose end is unknown.

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/domain/observe"
)

// otherField is a second text input on the screen, centred at y.
func otherField(label, value string, id observe.NodeID, y float64) observe.Node {
	yes := true
	members := map[string]any{"i": id, "cls": "UITextField", "field": true, "vis": true, "label": label, "value": value,
		"c": []float64{170, y}, "f": []float64{20, y - 20, 300, 40}}
	raw, _ := json.Marshal(members)
	return observe.Node{ID: id, Class: "UITextField", Field: true, Visible: &yes,
		Frame: []float64{20, y - 20, 300, 40}, Center: []float64{170, y}, Label: label, Value: value, Raw: raw}
}

func into(t *testing.T, got *answer) string {
	t.Helper()
	raw, err := json.Marshal(got.reply["into"])
	if err != nil {
		t.Fatal(err)
	}
	return string(raw)
}

// A form with two "Address" fields (billing above, shipping below): 4.38.6 typed into tap-label's pick, the last. The
// second argv is what Code Mode's d.type(text, {into, clear: true}) sends.
func TestIntoTwoFieldsWithOneLabelTakesTheLastAsTapLabelDid(t *testing.T) {
	for _, argv := range [][]string{
		{"type", "1 Main St", "--into", "Address", "--replace"},
		{"type", "--into=Address", "--replace", "--", "1 Main St"},
	} {
		f := field("")
		f.unfocusedUntilTap = true
		f.extra = []observe.Node{otherField("Address", "", 8, 300), otherField("Address", "", 9, 400)}
		got := typeBox(t, f).run("one", argv...)
		if sent := into(t, got); !strings.Contains(sent, `"c":[170,400]`) {
			t.Fatalf("%v typed into %s", argv, sent)
		}
	}
	for _, c := range []struct { //nolint:govet // read order
		name    string
		argv    []string
		covered []observe.NodeID
		want    string
	}{
		{"--index names one", []string{"--index", "1"}, nil, `"c":[170,300]`},
		{"--index 0", []string{"--index", "0"}, nil, `"c":[170,120]`},
		{"an --index past the end is the last", []string{"--index", "7"}, nil, `"c":[170,400]`},
		{"a covered field is passed over, as tap-label did", nil, []observe.NodeID{9}, `"c":[170,300]`},
		{"all covered: the last", nil, []observe.NodeID{3, 8, 9}, `"c":[170,400]`},
	} {
		f := field("")
		f.unfocusedUntilTap, f.covered = true, c.covered
		// the harness field is the first, labelled "Name": --into Name matches all three
		f.extra = []observe.Node{otherField("Name", "", 8, 300), otherField("Name", "", 9, 400)}
		got := typeBox(t, f).run("one", append([]string{"type", "x", "--into", "Name"}, c.argv...)...)
		if sent := into(t, got); !strings.Contains(sent, c.want) {
			t.Fatalf("%s: %s", c.name, sent)
		}
	}
}

// Focus is on Name, and the target holds the same text: without a tap --replace would clear Name.
func TestIntoTapsWhenAnotherFieldHoldsTheTargetsText(t *testing.T) {
	for _, value := range []string{"John", ""} {
		f := field(value)
		f.extra = []observe.Node{otherField("Billing", value, 9, 400)}
		got := typeBox(t, f).run("one", "type", "Jane", "--into", "Billing", "--replace")
		if sent := into(t, got); !strings.Contains(sent, `"c":[170,400]`) || !strings.Contains(sent, `"tapped":true`) {
			t.Fatalf("holding %q: not tapped: %s", value, sent)
		}
	}
	// an empty focused field reads as its placeholder in the tree: an empty target says nothing about which one has focus
	f := field("")
	f.extra = []observe.Node{otherField("Billing", "", 9, 400)}
	got := typeBox(t, f).run("one", "type", "Jane", "--into", "Billing")
	if sent := into(t, got); !strings.Contains(sent, `"tapped":true`) {
		t.Fatalf("not tapped: %s", sent)
	}
}

// A selection whose replacement starts with the selected text looks like lost keys: "Price: 10", 10 selected, 100 typed.
func TestASelectionTheTextExtendsIsNotRetyped(t *testing.T) {
	for _, c := range []struct {
		text, typed, want string
		from, to          int
	}{
		{"Price: 10", "100", "Price: 100", 7, 9}, {"hello wor", "world", "hello world", 6, 9}, {"abc", "cd", "abcd", 2, 3},
	} {
		f := field(c.text, c.from, c.to)
		got := typeBox(t, f).run("one", "type", c.typed)
		holds(t, f, c.want, 0)
		has(t, got, `"ok":true,"check":"ok","compare":"insertion"`)
		// An observer that cannot say whether there was a selection: nothing is erased or typed again either way.
		g := field(c.text, c.from, c.to)
		g.noCaret = true
		blind := typeBox(t, g).run("one", "type", c.typed)
		holds(t, g, c.want, 0)
		has(t, blind, `"check":"unverified: the field reads as the text over a selection, or as lost keys`)
	}
	// With no selection the same reading is lost keys, and is still repaired.
	f := field("Price: 10")
	f.mangle = first("0")
	has(t, typeBox(t, f).run("one", "type", "100"), `"check":"ok after 1 retype"`)
	holds(t, f, "Price: 10100", 1)
}

// The injector does not say the plan finished and the keys land after the read: the plan is never sent again.
func TestAnInputWithAnUnknownEndIsNeverSentAgain(t *testing.T) {
	for _, c := range []struct {
		text, want string
		caret      []int
	}{{"", "ab", nil}, {"old ", "old ab", nil}, {"xy", "xaby", []int{1}}} {
		f := field(c.text, c.caret...)
		f.late = func(plan int) bool { return plan == 0 }
		got := typeBox(t, f).run("one", "type", "ab")
		f.landLate()
		holds(t, f, c.want, 0)
		if f.plans != 1 {
			t.Fatalf("%q: %d plans", c.text, f.plans)
		}
		has(t, got, `"injector":"unknown","ok":false,"check":"unverified: outcome unknown`)
		if got.outcome.Code == 0 || got.reply["resent"] != nil || got.outcome.Err.Effect != "applied" {
			t.Fatalf("%q: %+v %+v %s", c.text, got.outcome, got.outcome.Err, got.raw)
		}
	}
	// Part of the text arrived: it is neither erased nor typed again.
	f := field("old ")
	f.mangle, f.half = first("a"), func(plan int) bool { return plan == 0 }
	has(t, typeBox(t, f).run("one", "type", "appear"), `"ok":false,"check":"unverified: outcome unknown`)
	holds(t, f, "old a", 0)
	// The field shows the whole text: that is proof, and the call succeeds.
	g := field("old ")
	g.half = func(plan int) bool { return plan == 0 }
	has(t, typeBox(t, g).run("one", "type", "ab"), `"injector":"unknown","ok":true,"check":"ok"`)
	holds(t, g, "old ab", 0)
}

// The same on the paths that send more than one input: a paced key, and the backspaces before a retype.
func TestNoPathSendsAgainAfterAnUnknownEnd(t *testing.T) {
	f := field("")
	f.class = "RCTUITextField"
	f.late = func(plan int) bool { return plan == 2 }
	got := typeBox(t, f).run("one", "type", "user")
	f.landLate()
	holds(t, f, "use", 0)
	if f.plans != 3 {
		t.Fatalf("%d plans, want the three keys and nothing after the unknown one", f.plans)
	}
	has(t, got, `"ok":false,"error":"verify","reason":"unconfirmed"`)
	has(t, got, `"check":"unverified: outcome unknown`)

	g := field("")
	g.mangle = first("aper")
	g.late = func(plan int) bool { return plan == 1 } // the backspaces
	lost := typeBox(t, g).run("one", "type", "appear")
	g.landLate()
	if g.plans != 2 {
		t.Fatalf("%d plans, want the text and one run of backspaces", g.plans)
	}
	has(t, lost, `"ok":false`)
	has(t, lost, `outcome unknown`)
	holds(t, g, "", 4)
}
