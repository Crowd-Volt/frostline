package observeverbs

// REVIEW-1764 B1: the expectation of `swipe` and `key` is `frostline expect`'s, armed before the input and checked after it.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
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
	call   service.Call
	verbs  Verbs
}

func newAround(o *fakeObserver, verb string) *around {
	o.clock = &fakeClock{now: time.Unix(1000, 0)}
	a := &around{verbs: Verbs{Clock: o.clock.Clock(),
		Open: func(context.Context, model.DeviceID) (ports.Observer, error) { return o, nil }}}
	a.call = service.Call{Verb: wire.VerbName(verb), Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: &a.stdout, Stderr: &a.stdout,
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

// cutOff is an observer whose second read is still running when the expectation's time is up, and is cut off by it.
type cutOff struct{ *fakeObserver }

func (o cutOff) Read(ctx context.Context, all bool) (ports.Screen, error) {
	if o.reads == 0 {
		return o.fakeObserver.Read(ctx, all)
	}
	o.clock.now = o.clock.now.Add(time.Hour)
	return ports.Screen{}, &ports.ReadError{Cause: errors.New("read unix: use of closed network connection")}
}

// MEASURED on lab 4: after a swipe, an unmet expectation answered device-failed or timeout (which ends a Code Mode run) in 5 of 6
// tries, because the read the deadline cut off was reported instead of what the screen had last shown.
func TestAReadCutOffByTheDeadlineIsAnUnmetExpectationOnTheLastScreen(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Settings", 200, 100))}}
	a := newAround(o, "swipe")
	a.verbs.Open = func(context.Context, model.DeviceID) (ports.Observer, error) { return cutOff{o}, nil }
	expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Visible: []string{"Nope"}, Timeout: seconds(2)})
	if refused != nil || expecting == nil {
		t.Fatal(a.stdout.String())
	}
	found := expecting.Check(t.Context(), &service.InputDone{})
	if found.Failed == nil || found.Failed.Code != 16 || !strings.Contains(a.stdout.String(), `"error":"expectation"`) ||
		!strings.Contains(a.stdout.String(), `"first_unmet":"visible 'Nope'"`) || !strings.Contains(a.stdout.String(), `"Settings"`) {
		t.Fatalf("%+v %s", found.Failed, a.stdout.String())
	}
}
