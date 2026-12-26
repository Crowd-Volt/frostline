package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

// Of two commands the one that began last may read on (text_input.m, ax_younger): its number is the time, also when that comes round
// and when both begin at once.
func TestTheNumberOfAReaderSaysWhenItBegan(t *testing.T) { //nolint:paralleltest // the numbers of one process follow each other
	began := time.Now().Add(time.Hour)
	last := readerNumber(began)
	for k := range 5000 { // ten hours
		began = began.Add(7201 * time.Millisecond)
		is := readerNumber(began)
		if after := (is - last) & math.MaxInt32; is == 0 || is > math.MaxInt32 || after < 720_099 || after > 720_101 {
			t.Fatalf("look %d: %d, and 7.2 s later %d", k, last, is)
		}
		last = is
	}
	if is := readerNumber(began); (is-last)&math.MaxInt32 != 1 {
		t.Errorf("two at the same time: %d and %d", last, is)
	}
}

func cutScreen(cut *observe.TreeCut, nodes ...observe.Node) ports.Screen {
	screen := screenOf(nodes...)
	screen.Cut, screen.RunMS = cut, 2000
	return screen
}

// aLongScreen is a screen that takes three looks: the first from the top, and two that go on where the one before stopped.
func aLongScreen() []ports.Screen {
	return []ports.Screen{
		cutScreen(&observe.TreeCut{Unfinished: true}, on(1, "9:41", 60, 20), on(2, "Loading", 60, 60)),
		cutScreen(&observe.TreeCut{Unfinished: true, Rest: true}, on(1, "Middle", 60, 400)),
		cutScreen(&observe.TreeCut{Rest: true}, on(1, "Save", 60, 800)),
	}
}

func seek(t *testing.T, o *fakeObserver, q service.SeekQuery) (service.Found, *service.Failure) {
	t.Helper()
	o.clock = &fakeClock{now: time.Unix(1000, 0)}
	return (&Verbs{Clock: o.clock.Clock()}).Seek(t.Context(), &service.Request{Verb: wire.VerbName("tap")}, o, q)
}

// A label is new only when all of the screen before the last input was read: else it may have stood in the part that was not.
func TestNewNeedsTheWholeScreenFromBeforeTheInput(t *testing.T) {
	t.Parallel()
	const unread = "part of the app was not read: there was no time for all of it in one look"
	cut, whole := []byte(`{"kind":"tap","salt":"s","before":{"x":1},"before_unread":"`+unread+`"}`), []byte(`{"kind":"tap","salt":"s","before":{"x":1}}`)
	screens := []ports.Screen{screenOf(on(1, "Save it", 60, 800))}
	if got := serve(t, &fakeObserver{screens: screens, lastAction: whole}, "wait-for", `{"label":"Save it","new":true,"timeout":3}`); got.code != 0 {
		t.Errorf("all was read: %s", got.stdout)
	}
	got := serve(t, &fakeObserver{screens: screens, lastAction: cut}, "wait-for", `{"label":"Save it","new":true,"timeout":3}`)
	if got.code == 0 || got.str("error") != "expectation" || got.str("message") != "cannot say that 'Save it' is new: of the screen before the last action, "+unread ||
		!strings.Contains(got.str("next"), `frostline wait 'Save it' --new --allow-unread takes it for new`) {
		t.Errorf("a part was not read: %d %s", got.code, got.stdout)
	}
	got = serve(t, &fakeObserver{screens: screens, lastAction: cut}, "wait-for", `{"label":"Save it","new":true,"allow_unread":true,"timeout":3}`)
	if got.code != 0 || !strings.Contains(got.str("note"), "the label may be an old one") {
		t.Errorf("the caller accepts it: %d %s", got.code, got.stdout)
	}
	if got := serve(t, &fakeObserver{screens: screens, lastAction: cut}, "wait-for", `{"label":"Pay","new":true,"timeout":3}`); got.str("error") != "timeout" {
		t.Errorf("a label that does not come: %s", got.stdout)
	}
}

// Two looks at a still screen must show the same to whoever compares them, counts in them or wants to know that something is not there.
// Only a search for something that is there may read on where a look stopped.
func TestWhoReadsOnWhereALookStopped(t *testing.T) {
	t.Parallel()
	before := []byte(`{"kind":"tap","salt":"s","before":{"x":1}}`)
	for _, tc := range []struct {
		verb, args string
		searches   bool
	}{
		{"wait-for", `{"label":"Save","timeout":30}`, true},
		{"wait-for", `{"label":"Sav","contains":true,"timeout":30}`, true},
		{"wait-for", `{"label":"Save","gone":true,"timeout":30}`, false},
		{"wait-for", `{"label":"Save","new":true,"timeout":30}`, false},
		{"expect", `{"visible":["Save"],"timeout":30}`, true},
		{"expect", `{"gone":["Save"],"timeout":30}`, false},
		{"expect", `{"visible":["Save"],"gone":["Loading"],"timeout":30}`, false},
		{"expect", `{"visible":["Save"],"navigated":true,"timeout":30}`, false},
		{"expect", `{"visible":["Save"],"change":true,"timeout":30}`, false},
		{"expect", `{"visible":["Save","Loading"],"timeout":30}`, false},
	} {
		o := &fakeObserver{screens: aLongScreen(), lastAction: before}
		got := serve(t, o, tc.verb, tc.args)
		if o.reads == 0 || (len(o.searched) == o.reads) != tc.searches || !tc.searches && len(o.searched) != 0 {
			t.Errorf("%s %s: %d of %d reads searched: %s", tc.verb, tc.args, len(o.searched), o.reads, got.stdout)
		}
		if tc.searches && (!got.flag("ok") || o.reads != 3 || o.searched[0] == 0 || o.searched[1] != o.searched[0] || o.searched[2] != o.searched[0]) {
			t.Errorf("%s %s: reads %v: %s", tc.verb, tc.args, o.searched, got.stdout)
		}
	}
	for _, tc := range []struct {
		q        service.SeekQuery
		searches bool
	}{
		{service.SeekQuery{Label: "Save"}, true},
		{service.SeekQuery{Label: "Save", Wait: 30}, true},
		{service.SeekQuery{Label: "Save", Indexed: true}, false},
		{service.SeekQuery{Label: "Save", Unique: true}, false},
	} {
		o := &fakeObserver{screens: aLongScreen()}
		found, failed := seek(t, o, tc.q)
		if failed != nil || (len(o.searched) == o.reads) != tc.searches || !tc.searches && (len(o.searched) != 0 || o.reads != 1) {
			t.Errorf("%+v: %d of %d reads searched, %v", tc.q, len(o.searched), o.reads, failed)
		}
		// the matches are nodes of the look that has them
		if tc.searches && (len(found.Hits) != 1 || found.Screen.Nodes[found.Hits[0]].Label != "Save" || !found.Screen.Cut.IsRest()) {
			t.Errorf("%+v: found %v in %+v", tc.q, found.Hits, found.Screen)
		}
	}
}

// What is wanted together must be there in one look: "Email" stood in the first look, then another screen came with "Welcome".
func TestTwoLabelsMustBeInOneLook(t *testing.T) {
	t.Parallel()
	email := cutScreen(&observe.TreeCut{Unfinished: true}, on(1, "9:41", 60, 20), on(2, "Email", 60, 60))
	welcome := cutScreen(&observe.TreeCut{Unfinished: true}, on(1, "9:41", 60, 20), on(2, "Welcome", 60, 60))
	const both = `{"visible":["Email","Welcome"],"timeout":5}`
	got := serve(t, &fakeObserver{screens: []ports.Screen{email, welcome}}, "expect", both)
	if got.flag("ok") || !strings.Contains(got.str("message"), "part of the app was not read") {
		t.Errorf("two screens: %s", got.stdout)
	}
	together := screenOf(on(1, "Email", 60, 20), on(2, "Welcome", 60, 60))
	if got = serve(t, &fakeObserver{screens: []ports.Screen{email, welcome, together}}, "expect", both); !got.flag("ok") {
		t.Errorf("one screen: %s", got.stdout)
	}
}

// The rest of a screen is searched and nothing else is said of it: what is visible, what came and what is missing is said of the look
// from the top. A label that no look of a whole pass has is not on the screen; one that a pass had no time to look for may be.
func TestWhatIsSaidAfterASearchInVain(t *testing.T) {
	t.Parallel()
	const unread = "part of the app was not read"
	for name, tc := range map[string]struct {
		screens []ports.Screen
		unread  bool
	}{
		"the whole screen was read":  {aLongScreen(), false},
		"it never came to the end":   {aLongScreen()[:2], true},
		"a part of it was too slow":  {append(aLongScreen()[:2], cutScreen(&observe.TreeCut{Rest: true, Slow: true}, on(1, "Save", 60, 800))), true},
		"the slow part was above it": {append([]ports.Screen{cutScreen(&observe.TreeCut{Unfinished: true, Slow: true}, on(1, "9:41", 60, 20), on(2, "Loading", 60, 60))}, aLongScreen()[1:]...), true},
	} {
		for verb, args := range map[string]string{"wait-for": `{"label":"Nope","timeout":5}`, "expect": `{"visible":["Nope"],"timeout":5}`} {
			got := serve(t, &fakeObserver{screens: tc.screens}, verb, args)
			var visible []string
			_ = json.Unmarshal(got.body["visible"], &visible)
			if got.flag("ok") || strings.Contains(got.str("message"), unread) != tc.unread || len(visible) != 2 || got.body["appeared"] != nil {
				t.Errorf("%s, %s: %s", name, verb, got.stdout)
			}
		}
		found, failed := seek(t, &fakeObserver{screens: tc.screens}, service.SeekQuery{Label: "Nope"})
		if failed != nil || len(found.Hits) != 0 || len(found.Screen.Nodes) != 2 || strings.Contains(found.Screen.Cut.Unread(), unread) != tc.unread {
			t.Errorf("%s: a search found %v, cut %+v, %v", name, found.Hits, found.Screen.Cut, failed)
		}
	}
}

// A look that took two seconds held the app's main thread for as long. The next one leaves the app the same time for itself, whoever
// polls; and an observer that knows no search is not asked over and over for the rest of the screen.
func TestALongLookIsFollowedByARestAsLong(t *testing.T) {
	t.Parallel()
	for verb, args := range map[string]string{
		"wait-for": `{"label":"Nope","timeout":20}`,
		"expect":   `{"gone":["9:41"],"timeout":20}`,
	} {
		o := &fakeObserver{screens: aLongScreen()[:1], readTakes: 2 * time.Second, presents: 16 * time.Millisecond}
		if serve(t, o, verb, args); o.reads != 5 {
			t.Errorf("%s: %d looks of 2 s in 20 s, want 5", verb, o.reads)
		}
	}
	o := &fakeObserver{screens: aLongScreen()[:1], readTakes: 2 * time.Second}
	if _, failed := seek(t, o, service.SeekQuery{Label: "Nope"}); failed != nil || o.reads != 2 {
		t.Errorf("%d reads, %v", o.reads, failed)
	}
	o = &fakeObserver{screens: aLongScreen()[:2], readTakes: 2 * time.Second} // it never comes to the end of its screen
	if _, failed := seek(t, o, service.SeekQuery{Label: "Nope"}); failed != nil || o.reads < 3 || o.clock.now.Sub(time.Unix(1000, 0)) > restTime+5*time.Second {
		t.Errorf("%d reads in %s, %v", o.reads, o.clock.now.Sub(time.Unix(1000, 0)), failed)
	}
}

// The rest of a still screen is there to be read: a search does not wait for a new picture. An input asks for quick looks after it, and
// also they leave the app its main thread for as long as the last look took.
func TestWhenTheNextLookIsDue(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct { //nolint:govet // read order
		runMS  float64
		reader uint32
		quick  int
		drawn  bool
		after  time.Duration
	}{
		"a search on a still screen":               {30, 7, 0, false, 500 * time.Millisecond},
		"a wait on a still screen":                 {30, 0, 0, false, treeWaitForce},
		"a wait when the screen draws":             {30, 0, 0, true, 500 * time.Millisecond},
		"a quick look after an input":              {100, 0, 3, true, 10 * time.Millisecond},
		"a quick look after one of two seconds":    {1900, 0, 3, true, 1900 * time.Millisecond},
		"a search after a look of nearly all of 2": {1900, 7, 0, false, 1900 * time.Millisecond},
	} {
		first := cutScreen(&observe.TreeCut{Unfinished: true}, on(1, "9:41", 60, 20))
		first.RunMS = tc.runMS
		o := &fakeObserver{screens: []ports.Screen{first}, clock: &fakeClock{now: time.Unix(1000, 0)}}
		tw := newTreeWait(o, o.clock.Clock(), 300*time.Millisecond)
		tw.reader, tw.quick = tc.reader, tc.quick
		if _, err := tw.read(t.Context(), false, false); err != nil {
			t.Fatal(err)
		}
		if !tc.drawn {
			o.count-- // the fake counts a read as a new picture
		}
		began, passed := o.clock.now, time.Duration(0)
		for ; passed < 3*time.Second && o.reads == 1; passed += 10 * time.Millisecond {
			o.clock.now = began.Add(passed)
			if _, err := tw.read(t.Context(), false, false); err != nil {
				t.Fatal(err)
			}
		}
		if passed -= 10 * time.Millisecond; passed < tc.after-10*time.Millisecond || passed > tc.after {
			t.Errorf("%s: the next look came after %s, want %s", name, passed, tc.after)
		}
	}
}

// What was just typed is no answer to a wait for that text. The field it stands in may be in the rest of the screen, too.
func TestATypedTextInTheRestOfAScreenIsItsEcho(t *testing.T) {
	t.Parallel()
	field := on(5, "Berlin", 60, 800)
	field.Class, field.Field = "UITextField", true
	typed := []byte(fmt.Sprintf(`{"kind":"type","salt":"s","echo":[6,%q],"typed_scope":{"f":[40,790,40,20]}}`, observe.EvidenceDigest("s", observe.FoldLabel("Berlin"))))
	screens := aLongScreen()
	screens[2] = cutScreen(&observe.TreeCut{Rest: true}, field)
	if got := serve(t, &fakeObserver{screens: screens, lastAction: typed}, "wait-for", `{"label":"Berlin","timeout":5}`); got.flag("ok") || string(got.body["typed_echo_only"]) != "true" {
		t.Errorf("the echo was taken for an answer: %s", got.stdout)
	}
	if got := serve(t, &fakeObserver{screens: screens}, "wait-for", `{"label":"Berlin","timeout":5}`); !got.flag("ok") {
		t.Errorf("nothing was typed: %s", got.stdout)
	}
}

// failing answers its first read and no other.
type failing struct{ *fakeObserver }

func (o failing) Search(ctx context.Context, reader uint32) (ports.Screen, error) {
	if o.reads > 0 {
		return ports.Screen{}, &ports.ReadError{Kind: ports.ReadStalled}
	}
	return o.fakeObserver.Search(ctx, reader)
}

// The rest of a screen that cannot be read any more leaves the answer of the look from the top.
func TestASearchKeepsWhatItHasReadWhenTheNextLookFails(t *testing.T) {
	t.Parallel()
	clock := &fakeClock{now: time.Unix(1000, 0)}
	o := failing{&fakeObserver{screens: aLongScreen(), clock: clock}}
	found, failed := (&Verbs{Clock: clock.Clock()}).Seek(t.Context(), &service.Request{Verb: wire.VerbName("tap")}, o, service.SeekQuery{Label: "Save"})
	if failed != nil || len(found.Hits) != 0 || len(found.Screen.Nodes) != 2 || !found.Screen.Cut.Unfinished {
		t.Errorf("found %+v, %v", found, failed)
	}
}
