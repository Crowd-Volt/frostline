package observeverbs

// REVIEW-1764 B1: the expectation of `swipe` and `key` is `frostline expect`'s, armed before the input and checked after it.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

type around struct { //nolint:govet // read order
	stdout bytes.Buffer
	call   service.Request
	verbs  Verbs
}

func newAround(o *fakeObserver, verb string) *around {
	o.clock = &fakeClock{now: time.Unix(1000, 0)}
	a := &around{verbs: Verbs{Clock: o.clock.Clock(),
		Open: func(context.Context, model.DeviceID) (ports.Observer, error) { return o, nil }}}
	a.call = service.Request{Verb: wire.VerbName(verb), Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: &a.stdout, Stderr: &a.stdout,
		Commit: func() error { return nil }}
	return a
}

// navTo is a screen with another title and other labels: another screen, as --navigated judges it.
func navTo(labels ...string) ports.Screen {
	var screen ports.Screen
	for i, label := range labels {
		node := on(int32(i+1), label, 200, 300+float64(60*i)) //nolint:gosec // a few test nodes
		screen.Nodes = append(screen.Nodes, node)
		screen.Locator = append(screen.Locator, locator.Node{Label: label, Class: "UILabel", Visible: true,
			Center: &model.Point{X: 200, Y: 300 + float64(60*i)}, Frame: node.Frame})
	}
	return screen
}

// An input's --expect-gone has the rule of `frostline expect`: not seen in a part of the screen is not gone.
func TestAnInputsGoneNeedsTheWholeScreen(t *testing.T) {
	t.Parallel()
	screen := navTo("Alpha")
	screen.Cut = &observe.TreeCut{Slow: true, Parts: []string{"Shop.List"}}
	o := &fakeObserver{readTakes: 100 * time.Millisecond, screens: []ports.Screen{screen}}
	a := newAround(o, "swipe")
	expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Gone: []string{"Beta"}, Timeout: seconds(1)})
	if refused != nil || expecting == nil {
		t.Fatal(refused)
	}
	if found := expecting.Check(t.Context(), &service.InputDone{}); found.Met != nil || !strings.Contains(a.stdout.String(), "gone 'Beta' (not proven: part of the app was not read: Shop.List answered too slowly)") ||
		!strings.Contains(a.stdout.String(), `frostline expect --gone \"Beta\" --timeout 40`) {
		t.Fatalf("%+v %s", found, a.stdout.String())
	}
}

// A tap where the app took no touches says so when what it should do did not come.
func TestAFailedExpectationSaysThatTheAppTookNoTouches(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{readTakes: 100 * time.Millisecond, screens: []ports.Screen{navTo("Alpha")}}
	a := newAround(o, "tap")
	expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Visible: []string{"Beta"}, Timeout: seconds(1)})
	if refused != nil || expecting == nil {
		t.Fatal(refused)
	}
	found := expecting.Check(t.Context(), &service.InputDone{TouchesOff: "the app took no touches there"})
	if printed := a.stdout.String(); found.Failed == nil || !strings.Contains(printed, `"touches_off":"the app took no touches there"`) ||
		!strings.Contains(printed, "; the app took no touches there\"") {
		t.Fatalf("%+v %s", found, printed)
	}
}

// A part that was not read makes one screen look like two: --navigated holds only for what no unread part can explain.
func TestAnUnreadPartIsNotAnotherScreen(t *testing.T) {
	t.Parallel()
	slow := &observe.TreeCut{Slow: true, Parts: []string{"Shop.List"}}
	cut := func(screen ports.Screen) ports.Screen { screen.Cut = slow; return screen } //nolint:gocritic // a test's copy
	titled := func(title string, labels ...string) ports.Screen {
		screen := navTo(append(labels, title)...)
		last := &screen.Locator[len(labels)]
		last.Center = &model.Point{X: 200, Y: 80}
		return screen
	}
	const unread = "(not proven: %s, part of the app was not read: Shop.List answered too slowly)"
	whole := titled("Shop", "Tea", "Coffee", "Milk")
	for _, tc := range []struct { //nolint:govet // read order
		name         string
		before, then ports.Screen
		unread       bool   // --allow-unread
		says         string // the moment that was cut in the failure, "same" when it is the same screen, "" when it is met
	}{
		{"only the unread part is missing now", whole, cut(navTo("9 items", "Pay")), false, "now"},
		{"only the unread part was missing before", cut(navTo("9 items", "Pay")), navTo("Tea", "Coffee", "Milk"), false, "before"},
		{"both miss the same part, and the labels differ", cut(navTo("Tea", "Coffee", "Milk")), cut(navTo("9 items", "Pay")), false, "now"},
		{"both miss the same part, and one title went and another came", cut(titled("Shop", "Tea")), cut(titled("Cart", "Sum")), false, ""},
		{"a new title, and all was read before", whole, cut(titled("Cart", "Sum")), false, ""},
		{"the title is gone, and all is read now", cut(titled("Shop", "Tea")), titled("Cart", "Sum"), false, ""},
		{"the same labels", cut(whole), cut(whole), false, "same"},
		{"the caller accepts it", whole, cut(navTo("9 items", "Pay")), true, ""},
	} {
		o := &fakeObserver{screens: []ports.Screen{tc.before}}
		a := newAround(o, "swipe")
		expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Navigated: true, AllowUnread: tc.unread, Timeout: seconds(1)})
		if refused != nil || expecting == nil {
			t.Fatalf("%s: %+v", tc.name, refused)
		}
		o.screens, o.reads = []ports.Screen{tc.then}, 0
		found, printed := expecting.Check(t.Context(), &service.InputDone{}), a.stdout.String()
		switch {
		case (found.Failed == nil) != (tc.says == ""):
			t.Errorf("%s: %s", tc.name, printed)
		case tc.says == "same" && strings.Contains(printed, "not proven"), tc.unread != strings.Contains(string(found.Met), "so it may be the same screen"):
			t.Errorf("%s: %s %s", tc.name, printed, found.Met)
		case (tc.says == "now" || tc.says == "before") && (!strings.Contains(printed, fmt.Sprintf(unread, tc.says)) ||
			!strings.Contains(printed, `"truncated":true`) || !strings.Contains(printed, "frostline expect --visible")):
			t.Errorf("%s: %s", tc.name, printed)
		}
	}
}

func TestAnArmedExpectationComparesWithTheScreenFromBeforeTheInput(t *testing.T) {
	t.Parallel()
	before, after := navTo("Alpha", "Beta", "Gamma"), navTo("Delta", "Epsilon", "Zeta")
	for _, tc := range []struct {
		name string
		want service.Conditions
		then ports.Screen
		pix  uint32
		met  bool
	}{
		{"navigated, and it did", service.Conditions{Navigated: true}, after, 1, true},
		{"navigated, and it did not", service.Conditions{Navigated: true}, before, 1, false},
		{"change, and it did", service.Conditions{Change: true}, before, 2, true},
		{"change, and it did not", service.Conditions{Change: true}, before, 1, false},
		{"visible after", service.Conditions{Visible: []string{"Delta"}}, after, 1, true},
		{"gone after", service.Conditions{Gone: []string{"Alpha"}}, before, 1, false},
	} {
		o := &fakeObserver{screens: []ports.Screen{before}, records: []observe.ActivityRead{{Count: 1}}}
		a := newAround(o, "swipe")
		tc.want.Timeout = seconds(2)
		expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &tc.want)
		if refused != nil || expecting == nil {
			t.Fatalf("%s: %+v %s", tc.name, refused, a.stdout.String())
		}
		// the input happens here
		o.screens, o.reads = []ports.Screen{tc.then}, 0
		o.records, o.recordAt = []observe.ActivityRead{{Count: uint64(tc.pix), Box: observe.Box{20, 300, 200, 60}}}, 0
		found := expecting.Check(t.Context(), &service.InputDone{
			Durations: map[string]service.Duration{"settle_timeout": {Given: "5.0", AppMS: 5000, WallMS: 5000}},
			Effect:    json.RawMessage(`{"screen_changed":true}`)})
		if met := found.Failed == nil; met != tc.met {
			t.Fatalf("%s: met %v, want %v: %s", tc.name, met, tc.met, a.stdout.String())
		}
		if tc.met {
			if a.stdout.Len() != 0 || !strings.Contains(string(found.Met), `"step":"step"`) || found.Times["expect_timeout"].AppMS != 2000 {
				t.Fatalf("%s: met %s, times %+v, printed %s", tc.name, found.Met, found.Times, a.stdout.String())
			}
			continue
		}
		var reply map[string]json.RawMessage
		if err := json.Unmarshal(a.stdout.Bytes(), &reply); err != nil {
			t.Fatalf("%s: %v %s", tc.name, err, a.stdout.String())
		}
		out := found.Failed
		if out.Code != 16 || !out.Started || out.Err == nil || out.Err.Effect != wire.EffectApplied || string(reply["cmd"]) != `"swipe"` ||
			string(reply["error"]) != `"expectation"` || string(reply["effect"]) != `{"screen_changed":true}` || reply["screenshot"] == nil ||
			!strings.Contains(string(reply["time"]), "settle_timeout") || !strings.Contains(string(reply["time"]), "expect_timeout") {
			t.Fatalf("%s: outcome %+v %+v, reply %s", tc.name, out, out.Err, a.stdout.String())
		}
	}
}

// After an input, a tree that does not show its effect yet is read again at the display's next frame, a few times, rather than
// after the read's own gap (300 ms at least): the effect shows in the input's first frames.
func TestAfterAnInputATreeThatMissesIsReadAgainAtTheNextFrame(t *testing.T) {
	t.Parallel()
	before, after := navTo("Tickets: 0", "Add ticket"), navTo("Tickets: 1", "Add ticket")
	o := &fakeObserver{screens: []ports.Screen{before}, readTakes: 30 * time.Millisecond, presents: 16 * time.Millisecond}
	a := newAround(o, "tap")
	expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Visible: []string{"Tickets: 1"}, Timeout: seconds(2)})
	if refused != nil || expecting == nil {
		t.Fatal(a.stdout.String())
	}
	o.screens, o.reads = []ports.Screen{before, before, after}, 0 // the app shows the effect from its third read on
	began := o.clock.now
	found := expecting.Check(t.Context(), &service.InputDone{})
	if found.Failed != nil {
		t.Fatalf("not met: %s", a.stdout.String())
	}
	if waited := o.clock.now.Sub(began); waited > 150*time.Millisecond {
		t.Fatalf("waited %v for three reads, want each at the next frame (3 x 30 ms + 2 x 16 ms)", waited)
	}
	// once the quick reads are spent, the gap holds: a tree read costs the app its own time
	o.screens, o.reads = []ports.Screen{before, before, before, before, before, after}, 0
	expecting, refused = a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Visible: []string{"Tickets: 1"}, Timeout: seconds(2)})
	if refused != nil || expecting == nil {
		t.Fatal(a.stdout.String())
	}
	o.screens, o.reads = []ports.Screen{before, before, before, before, before, after}, 0
	began = o.clock.now
	if found = expecting.Check(t.Context(), &service.InputDone{}); found.Failed != nil {
		t.Fatalf("not met: %s", a.stdout.String())
	}
	if waited := o.clock.now.Sub(began); waited < 300*time.Millisecond {
		t.Fatalf("waited %v: the reads after the quick ones kept the gap", waited)
	}
}

func TestARegionThatKeepsMovingSaysNothingAboutNavigation(t *testing.T) {
	t.Parallel()
	// The only labels that change are inside the looping region (y 280..460).
	o := &fakeObserver{screens: []ports.Screen{navTo("Alpha", "Beta", "Gamma")}}
	a := newAround(o, "key")
	expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Navigated: true, Timeout: seconds(1)})
	if refused != nil || expecting == nil {
		t.Fatal(a.stdout.String())
	}
	o.screens, o.reads = []ports.Screen{navTo("Delta", "Epsilon", "Zeta")}, 0
	found := expecting.Check(t.Context(), &service.InputDone{Moving: []int64{0, 280, 402, 180}})
	if found.Failed == nil {
		t.Fatalf("a spinner's labels counted as navigation: %s", found.Met)
	}
}

func TestAConditionThatCannotBeReadIsRefusedBeforeTheInputUnderItsVerb(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf()}}
	a := newAround(o, "swipe")
	_, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Pixel: []string{"nonsense"}})
	if refused == nil || refused.Code != 2 || refused.Started || refused.Err.Effect != wire.EffectNone ||
		!strings.Contains(a.stdout.String(), `"cmd":"swipe"`) || !strings.Contains(a.stdout.String(), "a pixel condition is") {
		t.Fatalf("%+v %s", refused, a.stdout.String())
	}
}

func seconds(n float64) *schema.NumberOrText { return &schema.NumberOrText{Number: &n} }

// lateRead is an observer whose reads after the first `good` ones end past the expectation's time, with fails.
type lateRead struct {
	*fakeObserver
	fails ports.ReadKind
	good  int
}

func (o lateRead) Search(ctx context.Context, _ uint32) (ports.Screen, error) {
	return o.Read(ctx, false)
}

func (o lateRead) Read(ctx context.Context, all bool) (ports.Screen, error) {
	if o.reads < o.good {
		return o.fakeObserver.Read(ctx, all)
	}
	o.clock.now = o.clock.now.Add(time.Hour)
	return ports.Screen{}, &ports.ReadError{Kind: o.fails, Cause: errors.New("read unix: use of closed network connection")}
}

// judgeLate arms want on o, runs the check, and is its outcome and printed reply.
func judgeLate(t *testing.T, o lateRead, want *service.Conditions) (service.Expected, string) {
	t.Helper()
	a := newAround(o.fakeObserver, "swipe")
	a.verbs.Open = func(context.Context, model.DeviceID) (ports.Observer, error) { return o, nil }
	expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, want)
	if refused != nil || expecting == nil {
		t.Fatal(a.stdout.String())
	}
	return expecting.Check(t.Context(), &service.InputDone{}), a.stdout.String()
}

// MEASURED on lab 4: after a swipe, an unmet expectation answered device-failed or timeout (which ends a Code Mode run) in 5 of 6
// tries, because the read the deadline cut off was reported instead of what the screen had last shown.
func TestAReadCutOffByTheDeadlineIsAnUnmetExpectationOnTheLastScreen(t *testing.T) {
	t.Parallel()
	for _, kind := range []ports.ReadKind{ports.ReadTimedOut, ports.ReadStalled} {
		o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Settings", 200, 100))}}
		found, printed := judgeLate(t, lateRead{fakeObserver: o, good: 1, fails: kind},
			&service.Conditions{Visible: []string{"Nope"}, Timeout: seconds(2)})
		if found.Failed == nil || found.Failed.Code != 16 || !strings.Contains(printed, `"error":"expectation"`) ||
			!strings.Contains(printed, `"first_unmet":"visible 'Nope'"`) || !strings.Contains(printed, `"Settings"`) {
			t.Fatalf("kind %d: %+v %s", kind, found.Failed, printed)
		}
	}
}

// REVIEW-1764b S1: the first read after the input is cut off too. It is an unmet expectation, and no condition holds on a
// screen nobody read: --gone and --navigated would otherwise be met by no labels.
func TestAFirstReadCutOffByTheDeadlineIsAnUnmetExpectation(t *testing.T) {
	t.Parallel()
	for name, want := range map[string]service.Conditions{
		"visible": {Visible: []string{"Nope"}},
		"gone":    {Gone: []string{"Settings"}},
	} {
		o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Settings", 200, 100))}}
		want.Timeout = seconds(1)
		found, printed := judgeLate(t, lateRead{fakeObserver: o, fails: ports.ReadTimedOut}, &want)
		if found.Failed == nil || found.Failed.Code != 16 || !found.Failed.Started || !strings.Contains(printed, `"error":"expectation"`) ||
			!strings.Contains(printed, `"first_unmet":"the screen could not be read before the timeout"`) {
			t.Fatalf("%s: %+v %s", name, found, printed)
		}
	}
	// --navigated reads once to arm; the read after the input is the one cut off.
	o := &fakeObserver{screens: []ports.Screen{navTo("Alpha", "Beta", "Gamma")}}
	found, printed := judgeLate(t, lateRead{fakeObserver: o, good: 1, fails: ports.ReadTimedOut},
		&service.Conditions{Navigated: true, Timeout: seconds(1)})
	if found.Failed == nil || found.Failed.Code != 16 || !strings.Contains(printed, "the screen could not be read before the timeout") {
		t.Fatalf("navigated: %+v %s", found, printed)
	}
}

// REVIEW-1764b S2: past the deadline, a read that failed for another reason says what is wrong with the device, not that a
// label is missing from the screen of before.
func TestADeviceFailureAfterTheDeadlineIsNotAnUnmetExpectation(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		code string
		kind ports.ReadKind
	}{{"no-session", ports.ReadNoSession}, {"device-failed", ports.ReadFailed}, {"stale-session", ports.ReadStale}} {
		for _, good := range []int{0, 1} {
			o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Settings", 200, 100))}}
			found, printed := judgeLate(t, lateRead{fakeObserver: o, good: good, fails: tc.kind},
				&service.Conditions{Visible: []string{"Nope"}, Timeout: seconds(2)})
			if found.Failed == nil || found.Failed.Code == 16 || !strings.Contains(printed, `"error":"`+tc.code+`"`) {
				t.Fatalf("%s after %d reads: %+v %s", tc.code, good, found.Failed, printed)
			}
		}
	}
}
