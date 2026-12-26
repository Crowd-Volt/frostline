package review_test

import (
	"bytes"
	"encoding/json"
	"errors"
	"image/color"
	"slices"
	"strings"
	"testing"

	"frostline/review"
	. "frostline/review/reviewtest" //nolint:revive // the tests read as a list of screens
)

func shop() Shown {
	return Shown{Title("Shop"), Text("Two pears", 20, 100), Text("Bread", 20, 124), Button("Cart", 40, 300, Blue())}
}

func cart() Shown {
	return Shown{Title("Your cart"), Text("Two pears, 3 €", 20, 100), Text("Delivery is free", 20, 130), Button("Pay", 40, 300, Green())}
}

func read(t *testing.T, r *Recording) *review.Take {
	t.Helper()
	take, err := review.ReadTake(bytes.NewReader(r.Tar()))
	if err != nil {
		t.Fatal(err)
	}
	return take
}

// play is one play of the steps "tap Cart": the shop, the tap, the cart.
func play(t *testing.T, first, second Shown) *review.Played {
	t.Helper()
	return &review.Played{Takes: []*review.Take{read(t, Still(first)), read(t, To(first, second)), read(t, Still(second))},
		Inputs: []review.Input{{Verb: "tap", Target: "Cart"}}, Effect: []float64{40}}
}

func judge(t *testing.T, meant []string, rounds ...*review.Round) (*review.Answer, []review.Want) {
	t.Helper()
	a, wants, err := review.Judge(meant, rounds)
	if err != nil {
		t.Fatal(err)
	}
	return a, wants
}

// said are the differences of a group, as "kind what".
func said(a *review.Answer, g review.Group) []string {
	out := []string{}
	for i := range a.Differences {
		if d := &a.Differences[i]; d.Group == g {
			out = append(out, string(d.Kind)+" "+d.What)
		}
	}
	return out
}

func TestTheSameBuildHasNothingToSay(t *testing.T) {
	a, wants := judge(t, nil, &review.Round{Before: []*review.Played{play(t, shop(), cart())}, After: []*review.Played{play(t, shop(), cart())}})
	if len(a.Differences) != 0 || len(wants) != 0 || a.Stopped != nil {
		t.Fatalf("%+v %v", a.Differences, wants)
	}
	if got := []string{a.Screens[0].Title, a.Screens[0].Into, a.Screens[1].Title, a.Screens[1].Into}; !slices.Equal(got, []string{"Shop", "", "Your cart", "tap Cart"}) {
		t.Errorf("screens %q", got)
	}
}

func TestWhatDiffersIsSortedByWhatWasMeant(t *testing.T) {
	after := cart().Change("Delivery is free", func(q *Thing) { q.Label = "Delivery costs 2 €" }).Change("Pay", func(q *Thing) { q.Colour = Red() })
	rounds := func() *review.Round {
		return &review.Round{Before: []*review.Played{play(t, shop(), cart()), play(t, shop(), cart())}, After: []*review.Played{play(t, shop(), after), play(t, shop(), after)}}
	}
	a, _ := judge(t, []string{"Pay", "Shipping"}, rounds())
	if asked := said(a, review.Asked); !slices.Equal(asked, []string{"look Pay button"}) {
		t.Errorf("asked for: %q", asked)
	}
	surprises := said(a, review.Surprise)
	if len(surprises) != 1 || !strings.HasPrefix(surprises[0], "text Delivery") {
		t.Errorf("surprises: %q", surprises)
	}
	if !slices.Equal(a.Unchanged, []string{"Shipping"}) {
		t.Errorf("unchanged %q", a.Unchanged)
	}
	for i := range a.Differences {
		if d := &a.Differences[i]; d.Screen != 1 || d.Before == nil || d.After == nil || len(d.Names) == 0 {
			t.Errorf("no place or name: %+v", d)
		}
	}
}

func TestWhatComesAndGoesOnTheOldSideIsNoSurprise(t *testing.T) {
	other := cart().Change("Delivery is free", func(q *Thing) { q.Label = "It rains today" })
	a, _ := judge(t, nil, &review.Round{Before: []*review.Played{play(t, shop(), cart()), play(t, shop(), other)}, After: []*review.Played{play(t, shop(), other), play(t, shop(), cart())}})
	if got := said(a, review.Surprise); len(got) != 0 {
		t.Errorf("surprises %q", got)
	}
}

// A list that draws a picture by chance for each row: two plays of each side agree on one of them now and then.
func TestWhatAListDrawsByChanceIsNoSurprise(t *testing.T) {
	colours := []color.RGBA{Red(), Green(), Blue()}
	rows := func(first, second, third int) Shown {
		s := Shown{Title("Episodes")}
		for i, c := range []int{first, second, third} {
			s = append(s, Thing{ID: "row-picture", Class: "UIImageView", X: 20, Y: 110 + 70*i, W: 60, H: 60, Colour: colours[c]})
		}
		return s
	}
	list := func(first, second, third int) *review.Played { return play(t, shop(), rows(first, second, third)) }
	a, _ := judge(t, nil, &review.Round{Before: []*review.Played{list(0, 1, 2), list(0, 2, 2)}, After: []*review.Played{list(1, 1, 0), list(1, 0, 2)}})
	if got := said(a, review.Surprise); len(got) != 0 {
		t.Errorf("%q", got)
	}
	// The next screen has one of them, and there two plays agree.
	one := func(s Shown, colour color.RGBA) *review.Played {
		p := play(t, shop(), s)
		left := Shown{Title("Favorites"), Thing{ID: "row-picture", Class: "UIImageView", X: 20, Y: 110, W: 60, H: 60, Colour: colour}}
		p.Takes = append(p.Takes[:2], read(t, To(s, left)), read(t, Still(left)))
		p.Inputs, p.Effect = append(p.Inputs, review.Input{Verb: "tap", Target: "Favorites"}), append(p.Effect, 40)
		return p
	}
	a, _ = judge(t, nil, &review.Round{Before: []*review.Played{one(rows(0, 1, 2), Red()), one(rows(0, 2, 2), Red())},
		After: []*review.Played{one(rows(1, 1, 0), Blue()), one(rows(1, 0, 2), Blue())}})
	if got := said(a, review.Surprise); len(got) != 0 {
		t.Errorf("%q", got)
	}
	a, _ = judge(t, nil, &review.Round{Before: []*review.Played{list(0, 1, 2), list(0, 1, 2)}, After: []*review.Played{list(1, 1, 2), list(1, 1, 2)}})
	if got := said(a, review.Surprise); len(got) != 1 {
		t.Errorf("a list that does not change by itself: %q", got)
	}
}

func TestManyThingsGoneAreOneLine(t *testing.T) {
	long := cart()
	for i, name := range []string{"Apples", "Milk", "Eggs", "Rice", "Salt"} {
		long = append(long, Text(name, 20, 160+i*24))
	}
	a, _ := judge(t, nil, &review.Round{Before: []*review.Played{play(t, shop(), long), play(t, shop(), long)}, After: []*review.Played{play(t, shop(), cart()), play(t, shop(), cart())}})
	got := said(a, review.Surprise)
	if len(got) != 1 || got[0] != "gone 5 things" {
		t.Fatalf("%q", got)
	}
	for _, name := range []string{"Apples", "Salt"} {
		if !slices.Contains(a.Differences[0].Names, name) {
			t.Errorf("%s is not among its names %q", name, a.Differences[0].Names)
		}
	}
}

func TestATapWithoutEffectIsSaidOnce(t *testing.T) {
	a, _ := judge(t, []string{"Cart"}, &review.Round{Before: []*review.Played{play(t, shop(), cart()), play(t, shop(), cart())}, After: []*review.Played{play(t, shop(), shop()), play(t, shop(), shop())}})
	if got := said(a, review.Surprise); !slices.Equal(got, []string{"noeffect Cart"}) {
		t.Fatalf("%q", got)
	}
	if d := a.Differences[0]; !strings.Contains(d.Says, "Your cart") || d.Before == nil {
		t.Errorf("%+v", d)
	}
	if len(said(a, review.Asked)) != 0 {
		t.Errorf("called asked for: %q", said(a, review.Asked))
	}
}

func TestAnAppThatEndsAndAnErrorAreSurprises(t *testing.T) {
	ends := play(t, shop(), shop())
	ends.Takes = ends.Takes[:2]
	ends.Stopped = &review.Stop{Step: "tap Cart", Why: "crash", Says: "The app ended by itself.", OnScreen: []string{}}
	ends.Troubles = []review.Trouble{{Kind: review.Crash, Says: "The app ended by itself after tap Cart."}}
	a, _ := judge(t, []string{"Cart"}, &review.Round{Before: []*review.Played{play(t, shop(), cart())}, After: []*review.Played{ends}})
	if got := said(a, review.Surprise); !slices.Equal(got, []string{"crash The app ends by itself"}) {
		t.Errorf("a crash: %q", got)
	}
	if a.Stopped == nil || a.Stopped.Side != "after" || a.Stopped.Why != "crash" {
		t.Errorf("stopped %+v", a.Stopped)
	}
	error1, error2 := play(t, shop(), cart()), play(t, shop(), cart())
	new1, other := review.Trouble{Kind: review.Failed, Says: "undefined is not a function"}, review.Trouble{Kind: review.Failed, Says: "Request 17 failed"}
	error1.Troubles, error2.Troubles = []review.Trouble{new1}, []review.Trouble{other, new1}
	old := play(t, shop(), cart())
	old.Troubles = []review.Trouble{{Kind: review.Failed, Says: "Request 4 failed"}}
	a, _ = judge(t, nil, &review.Round{Before: []*review.Played{old}, After: []*review.Played{error1, error2}})
	if got := said(a, review.Surprise); len(got) != 1 || !strings.Contains(a.Differences[0].Says, "undefined is not") {
		t.Errorf("an error the old side has too is no surprise: %q", got)
	}
}

// An app that ends in one play of two ended by itself: it is told, and it is no surprise. A slow machine does that at a start.
func TestACrashThatCameOnceIsNoSurprise(t *testing.T) {
	crashed := func() *review.Played {
		p := play(t, shop(), shop())
		p.Takes = p.Takes[:2]
		p.Stopped = &review.Stop{Step: "relaunch the app", Why: "crash", Says: "The app ended by itself.", OnScreen: []string{}}
		p.Troubles = []review.Trouble{{Kind: review.Crash, Says: "The app ended by itself after relaunch the app."}}
		return p
	}
	good := func() *review.Played { return play(t, shop(), cart()) }
	a, wants := judge(t, nil, &review.Round{Before: []*review.Played{good(), good()}, After: []*review.Played{crashed(), good()}})
	if got := said(a, review.Surprise); len(got) != 0 || a.Stopped != nil {
		t.Errorf("%q %+v", got, a.Stopped)
	}
	if got := said(a, review.Restless); len(got) != 1 || len(a.Unsure) != 1 {
		t.Errorf("it is not told: %q %q", got, a.Unsure)
	}
	if !slices.Contains(wants, review.Want{}) {
		t.Errorf("one good play is left, and nothing wants another: %v", wants)
	}
	a, wants = judge(t, nil, &review.Round{Before: []*review.Played{crashed(), good(), good()}, After: []*review.Played{good(), good()}})
	if len(a.Differences) != 0 || a.Stopped != nil || len(wants) != 0 {
		t.Errorf("the old version ended once: %+v %+v %v", a.Differences, a.Stopped, wants)
	}
	a, _ = judge(t, nil, &review.Round{Before: []*review.Played{good(), good()}, After: []*review.Played{crashed(), crashed()}})
	if got := said(a, review.Surprise); len(got) != 1 || a.Stopped == nil {
		t.Errorf("it ends every time: %q", got)
	}
}

// The phone's clock says nothing about the app. A view of the app that is called like it, and lies over the page, hides nothing.
func TestOnlyThePhonesOwnStatusBarIsLeftOut(t *testing.T) {
	over := func(s Shown, h int, c color.RGBA) Shown {
		return append(slices.Clone(s), Thing{Class: "_UIStatusBarStringView", W: W, H: h, Colour: c, Clear: h > 40})
	}
	one := func(s Shown) []*review.Played { return []*review.Played{play(t, shop(), s), play(t, shop(), s)} }
	red := cart().Change("Pay", func(q *Thing) { q.Colour = Red() })
	a, _ := judge(t, nil, &review.Round{Before: one(over(cart(), H, Blue())), After: one(over(red, H, Blue()))})
	if got := said(a, review.Surprise); len(got) != 1 {
		t.Errorf("a view over the whole page: %q", got)
	}
	a, _ = judge(t, nil, &review.Round{Before: one(over(cart(), 20, Blue())), After: one(over(cart(), 20, Green()))})
	if len(a.Differences) != 0 {
		t.Errorf("the phone's own bar: %+v", a.Differences)
	}
}

// What the new version does in one play of two, and the old one never, is no surprise and no secret.
func TestWhatTheNewVersionDoesNowAndThenIsSaid(t *testing.T) {
	good := func() *review.Played { return play(t, shop(), cart()) }
	empty := func() *review.Played { return play(t, shop(), cart().Without("Two pears, 3 €")) }
	two := func(p, q *review.Played) []*review.Played { return []*review.Played{p, q} }
	for _, after := range [][]*review.Played{two(good(), empty()), two(empty(), good())} {
		a, _ := judge(t, nil, &review.Round{Before: two(good(), good()), After: after})
		if len(said(a, review.Surprise)) != 0 || len(a.Unsure) != 1 || !strings.Contains(a.Unsure[0], "“Two pears, 3 €”") || !strings.Contains(a.Unsure[0], "On “Your cart”") {
			t.Errorf("%q %q", said(a, review.Surprise), a.Unsure)
		}
	}
	for name, r := range map[string]*review.Round{
		"the old one does it too": {Before: two(good(), empty()), After: two(empty(), good())},
		"every time":              {Before: two(good(), good()), After: two(empty(), empty())},
		"never":                   {Before: two(good(), good()), After: two(good(), good())},
	} {
		if a, _ := judge(t, nil, r); len(a.Unsure) != 0 {
			t.Errorf("%s: %q", name, a.Unsure)
		}
	}
	short := &review.Played{Takes: []*review.Take{read(t, Still(shop())), read(t, Still(shop()))}, Inputs: []review.Input{}, Effect: []float64{}}
	if a, _ := judge(t, nil, &review.Round{Before: two(good(), good()), After: two(short, short)}); len(a.Unsure) != 1 || !strings.Contains(a.Unsure[0], "by 2 screens and the new one by 1") {
		t.Errorf("a page that only the old version came to: %q", a.Unsure)
	}
}

// An empty cart stands there for a moment, and then the full one: nobody sees it on the pictures of the end.
func TestAPhraseThatWasMeantCoversTheWholeText(t *testing.T) {
	old, now := []*review.Played{play(t, shop(), cart()), play(t, shop(), cart())}, []*review.Played{}
	pears := cart().Change("Two pears, 3 €", func(q *Thing) { q.Label = "13 pears would like you." })
	now = append(now, play(t, shop(), pears), play(t, shop(), pears))
	for meant, want := range map[string]int{"pears would like you": 0, "would like": 0, "pears": 1, "like you": 1, "ears would like you": 1} {
		if a, _ := judge(t, []string{meant}, &review.Round{Before: old, After: now}); len(said(a, review.Surprise)) != want {
			t.Errorf("%q: %q", meant, said(a, review.Surprise))
		}
	}
}

// React Native writes one error three times, and when it ends the app, that is one thing and not four.
func TestAnErrorThatEndsTheAppIsSaidOnce(t *testing.T) {
	inner := "TypeError: Cannot read property 'name' of undefined"
	ends := func() *review.Played {
		p := play(t, shop(), cart())
		p.Troubles = []review.Trouble{{Kind: review.Failed, Says: "{ [" + inner + "]"}, {Kind: review.Failed, Says: inner},
			{Kind: review.Failed, Says: "Error: a manager raised an exception: Unhandled JS Exception: " + inner}}
		return p
	}
	round := func(more ...review.Trouble) *review.Round {
		r := &review.Round{Before: []*review.Played{play(t, shop(), cart()), play(t, shop(), cart())}, After: []*review.Played{ends(), ends()}}
		for _, p := range r.After {
			p.Troubles = append(p.Troubles, more...)
		}
		return r
	}
	a, _ := judge(t, nil, round())
	if got := said(a, review.Surprise); len(got) != 1 || a.Differences[0].Says != inner {
		t.Errorf("%q %+v", got, a.Differences)
	}
	a, _ = judge(t, nil, round(review.Trouble{Kind: review.Crash, Says: "The app ended by itself after tap Pay. Error: a manager raised an exception: " + inner}))
	if got := said(a, review.Surprise); len(got) != 1 || a.Differences[0].Kind != review.Crash || a.Differences[0].Says != "The app ended by itself after tap Pay. "+inner {
		t.Errorf("%q %+v", got, a.Differences)
	}
}

func TestAPageThatComesInEmpty(t *testing.T) {
	long := append(cart(), Thing{Label: "Bread", Class: "UILabel", X: 10, Y: 180, W: 180, H: 60, Colour: Red(), Ink: true})
	coming := func(between ...Shown) *review.Played {
		p, r := play(t, shop(), long), To(shop(), long)
		r.Between = between
		p.Takes[1] = read(t, r)
		return p
	}
	bare := Shown{Title("Your cart")}
	late := func() *review.Played { return coming(bare, bare, bare) }
	a, wants := judge(t, nil, &review.Round{Before: []*review.Played{coming()}, After: []*review.Played{late()}})
	if len(said(a, review.Surprise)) != 0 || !slices.Contains(wants, review.Want{Times: true, Inputs: "0"}) {
		t.Errorf("one play is not enough to say so: %v %q", wants, said(a, review.Surprise))
	}
	a, _ = judge(t, nil, &review.Round{Before: []*review.Played{coming(), coming()}, After: []*review.Played{late(), late()}})
	if got := said(a, review.Surprise); len(got) != 1 || got[0] != "flash “Bread” comes in empty" || a.Differences[0].Shown == nil {
		t.Fatalf("%q", got)
	}
	a, _ = judge(t, nil, &review.Round{Before: []*review.Played{coming(), late()}, After: []*review.Played{late(), late()}})
	if got := said(a, review.Surprise); len(got) != 0 {
		t.Errorf("the old version does it too: %q", got)
	}
	next := append(shop(), Text("Page two", 20, 400)) // the old page draws hardly anything that the shop did not have: nobody knows how long it was empty
	brief := func() *review.Played { return play(t, shop(), next) }
	a, _ = judge(t, nil, &review.Round{Before: []*review.Played{brief(), brief()}, After: []*review.Played{late(), late()}})
	if got := said(a, review.Surprise); slices.ContainsFunc(got, func(s string) bool { return strings.HasPrefix(s, "flash") }) {
		t.Errorf("the old page was not measured: %q", got)
	}
}

func TestAFlashOnTheWay(t *testing.T) {
	empty := cart().Without("Two pears, 3 €").Without("Delivery is free")
	empty = append(empty, Text("Your cart is empty", 20, 180))
	flashing := func(between ...Shown) *review.Played {
		p := play(t, shop(), cart())
		r := To(shop(), cart())
		r.Between = between
		p.Takes[1] = read(t, r)
		return p
	}
	plain := func() *review.Played { return flashing() }
	a, wants := judge(t, nil, &review.Round{Before: []*review.Played{plain(), plain()}, After: []*review.Played{flashing(empty)}})
	if !slices.Contains(wants, review.Want{Times: true, Inputs: "0"}) || len(said(a, review.Surprise)) != 0 {
		t.Errorf("one play is not enough to say so: %v %q", wants, said(a, review.Surprise))
	}
	before, after := []*review.Played{plain(), plain()}, []*review.Played{flashing(empty), flashing(empty, empty)}
	a, _ = judge(t, []string{"Cart", "Your cart"}, &review.Round{Before: before, After: after})
	if got := said(a, review.Surprise); len(got) != 1 || got[0] != "flash A flash on the way to “Your cart”" {
		t.Fatalf("%q", got)
	}
	d := a.Differences[0]
	if d.Shown == nil || !bytes.Equal(a.Pictures(before[0], after[0])[*d.Shown], PNG(empty)) || d.Says != "Another picture stands there for 0.10 s before the page does. The old version never shows it." {
		t.Errorf("%+v", d)
	}
	// An empty page: nothing is drawn there, but it is a large part of the screen.
	full := append(cart(), Thing{Label: "Bread", Class: "UIView", X: 10, Y: 180, W: 180, H: 110, Colour: Green()})
	from := append(shop(), full[4])
	loading := func(between ...Shown) *review.Played {
		p, r := play(t, from, full), To(from, full)
		r.Between = between
		p.Takes[1] = read(t, r)
		return p
	}
	bare := Shown{Title("Your cart")}
	if a, _ = judge(t, nil, &review.Round{Before: []*review.Played{loading(), loading()}, After: []*review.Played{loading(bare), loading(bare)}}); len(said(a, review.Surprise)) != 1 {
		t.Errorf("an empty page on the way: %q", said(a, review.Surprise))
	}
	// A tap that got lost ends a play. The others are still compared at every step.
	lost := plain()
	lost.Takes, lost.Inputs, lost.Effect, lost.Stopped = lost.Takes[:1], nil, nil, &review.Stop{Step: "tap Cart", Why: "step", Says: "the tap got lost"}
	if a, _ = judge(t, nil, &review.Round{Before: []*review.Played{lost, plain(), plain()}, After: after}); len(said(a, review.Surprise)) != 1 || len(a.Times) != 1 {
		t.Errorf("the first play got lost: %q %+v", said(a, review.Surprise), a.Times)
	}
	for name, r := range map[string]*review.Round{
		"the old version shows it too":     {Before: []*review.Played{plain(), flashing(empty)}, After: after},
		"it came once":                     {Before: before, After: []*review.Played{flashing(empty), plain()}},
		"the page comes in another order":  {Before: before, After: []*review.Played{flashing(cart().Without("Delivery is free")), flashing(cart().Without("Delivery is free"))}},
		"the old page stands a bit longer": {Before: before, After: []*review.Played{flashing(shop(), shop()), flashing(shop())}},
	} {
		if a, _ = judge(t, nil, r); len(said(a, review.Surprise)) != 0 {
			t.Errorf("%s: %q", name, said(a, review.Surprise))
		}
	}
}

func basil() Shown {
	return Shown{Title("Basil"), Text("Every 2 days", 20, 110), Text("Watered today", 20, 150), Text("Good to know", 60, 200), Text("Pinch the flowers", 20, 240), Button("Water now", 40, 300, Green())}
}

// coming is a play of the tap on Basil in the list, with these pictures on the way, each for so many ms.
func coming(t *testing.T, each int, between ...Shown) *review.Played {
	t.Helper()
	p, r := play(t, shop(), basil()), To(shop(), basil())
	r.Between, r.Each = between, each
	p.Takes[1] = read(t, r)
	return p
}

// A busy computer holds one picture of a page that slides in, and another one each time. It is the page itself and no flash.
func TestAPageThatIsHeldOnItsWayIsNoFlash(t *testing.T) {
	quick := func() *review.Played { return coming(t, 140, basil()) }
	for name, held := range map[string]Shown{
		"nearly there":   Off(shop(), basil(), 5, 0),
		"half way":       Off(shop(), basil(), 83, 0),
		"a sheet":        Off(shop(), basil(), 0, 37),
		"between points": Off(shop(), basil(), 1, 0),
	} {
		a, _ := judge(t, nil, &review.Round{Before: []*review.Played{quick(), quick()}, After: []*review.Played{coming(t, 140, held), coming(t, 140, held)}})
		if got := said(a, review.Surprise); len(got) != 0 {
			t.Errorf("%s: %q", name, got)
		}
	}
	// Read three points off its place, a page has strange edges where its button begins and ends. An edge is no picture.
	off := basil().Change("Water now", func(b *Thing) { b.Y -= 3 })
	edge := func() *review.Played { return coming(t, 140, Off(shop(), off, 0, 37)) }
	if a, _ := judge(t, nil, &review.Round{Before: []*review.Played{quick(), quick()}, After: []*review.Played{edge(), edge()}}); len(said(a, review.Surprise)) != 0 {
		t.Errorf("only an edge is off: %q", said(a, review.Surprise))
	}
	back := func(between ...Shown) *review.Played {
		p, r := play(t, basil(), shop()), To(basil(), shop())
		r.Between, r.Each = between, 140
		p.Takes[1] = read(t, r)
		return p
	}
	leaves := Off(shop(), basil(), 61, 0)
	a, _ := judge(t, nil, &review.Round{Before: []*review.Played{back(), back()}, After: []*review.Played{back(leaves), back(leaves)}})
	if got := said(a, review.Surprise); len(got) != 0 {
		t.Errorf("the page before slides away: %q", got)
	}
}

// The page of the plant before slides in, and the right words come when it has arrived. No picture of it is held.
func TestAnotherItemsWordsOnAPageThatSlidesIn(t *testing.T) {
	aloe := basil().Without("Watered today").Without("Pinch the flowers")
	aloe = append(aloe, Text("Watered on Monday", 60, 176), Text("From grandma", 80, 262))
	slides := func(page Shown) []Shown {
		return []Shown{Off(shop(), page, 131, 0), Off(shop(), page, 62, 0), Off(shop(), page, 23, 0), Off(shop(), page, 7, 0), Off(shop(), page, 1, 0)}
	}
	right := func() *review.Played { return coming(t, 40, slides(basil())...) }
	wrong := func() *review.Played { return coming(t, 40, slides(aloe)...) }
	a, wants := judge(t, nil, &review.Round{Before: []*review.Played{right(), right()}, After: []*review.Played{wrong()}})
	if !slices.Contains(wants, review.Want{Times: true, Inputs: "0"}) || len(said(a, review.Surprise)) != 0 {
		t.Errorf("one play is not enough to say so: %v %q", wants, said(a, review.Surprise))
	}
	before, after := []*review.Played{right(), right()}, []*review.Played{wrong(), wrong()}
	a, _ = judge(t, nil, &review.Round{Before: before, After: after})
	if got := said(a, review.Surprise); len(got) != 1 || got[0] != "flash A flash on the way to “Basil”" {
		t.Fatalf("%q", got)
	}
	if d := a.Differences[0]; d.Shown == nil || !bytes.Equal(a.Pictures(before[0], after[0])[*d.Shown], PNG(Off(shop(), aloe, 1, 0))) || d.Says != "Something else stands on the page for 0.16 s while it slides in. The old version never shows it." {
		t.Errorf("%+v", d)
	}
	for name, r := range map[string]*review.Round{
		"the old version shows it too": {Before: []*review.Played{right(), wrong()}, After: []*review.Played{wrong(), wrong()}},
		"it came once":                 {Before: []*review.Played{right(), right()}, After: []*review.Played{wrong(), right()}},
		"the page itself slides":       {Before: []*review.Played{coming(t, 40), coming(t, 40)}, After: []*review.Played{right(), right()}},
	} {
		if a, _ = judge(t, nil, r); len(said(a, review.Surprise)) != 0 {
			t.Errorf("%s: %q", name, said(a, review.Surprise))
		}
	}
	held := func() *review.Played { return coming(t, 140, Off(shop(), aloe, 23, 0)) }
	if a, _ = judge(t, nil, &review.Round{Before: []*review.Played{right(), right()}, After: []*review.Played{held(), held()}}); len(said(a, review.Surprise)) != 1 {
		t.Errorf("a held picture of the wrong page: %q", said(a, review.Surprise))
	}
}

// The cursor of a field blinks: it stands in one picture and not in the other.
func TestABlinkingCursorIsNoDifference(t *testing.T) {
	field := Thing{Label: "Email", Class: "UITextField", X: 20, Y: 120, W: 160, H: 40, Colour: Green()}
	with := func() Shown { return Shown{Title("Sign in"), field} }
	differs := func(second Shown) int {
		a, _ := judge(t, nil, &review.Round{Before: []*review.Played{play(t, shop(), with())}, After: []*review.Played{play(t, shop(), second)}})
		return len(said(a, review.Surprise))
	}
	drawn := func(w, h int) Shown { // drawn into the field, as a cursor is: no element of its own
		s := with()
		s[1].Caret = [2]int{w, h}
		return s
	}
	if n := differs(drawn(2, 20)); n != 0 {
		t.Errorf("a cursor is %d differences", n)
	}
	if n := differs(drawn(14, 20)); n == 0 {
		t.Error("a mark that is no cursor was left out")
	}
}

func TestSlowerNeedsManyPlaysAndTheOldSidesOwnSpread(t *testing.T) {
	plays := func(effects ...float64) []*review.Played {
		var out []*review.Played
		for _, e := range effects {
			p := play(t, shop(), cart())
			p.Effect = []float64{e}
			out = append(out, p)
		}
		return out
	}
	a, wants := judge(t, nil, &review.Round{Before: plays(200, 210), After: plays(900, 40)})
	if len(said(a, review.Surprise)) != 0 {
		t.Error("two plays say that it is slower")
	}
	if !slices.Contains(wants, review.Want{Times: true, Inputs: "0"}) {
		t.Errorf("it seems slower and nothing wants more plays: %v", wants)
	}
	a, _ = judge(t, nil, &review.Round{Before: plays(200, 210, 190, 260, 220), After: plays(600, 640, 580, 700, 610)})
	if got := said(a, review.Surprise); !slices.Equal(got, []string{"slower Your cart comes later"}) || !a.Times[0].Slower {
		t.Errorf("%q %+v", got, a.Times)
	}
	a, _ = judge(t, nil, &review.Round{Before: plays(200, 210, 190, 900, 220), After: plays(600, 640, 580, 700, 610)})
	if got := said(a, review.Surprise); len(got) != 0 {
		t.Errorf("the old side is as slow now and then, and it is called slower: %q", got)
	}
}

// A tap that shows nothing for a second has no time of its own: the phone stopped looking. The recording knows it.
func TestAnEffectAfterTheTapStoppedLookingIsReadFromTheRecording(t *testing.T) {
	plays := func(second float64, late int) []*review.Played {
		var out []*review.Played
		for range 5 {
			last := To(cart(), shop())
			last.Late = late
			out = append(out, &review.Played{Takes: []*review.Take{read(t, Still(shop())), read(t, To(shop(), cart())), read(t, last), read(t, Still(shop()))},
				Inputs: []review.Input{{Verb: "tap", Target: "Cart"}, {Verb: "tap", Target: "Pay"}}, Effect: []float64{40, second}})
		}
		return out
	}
	a, _ := judge(t, nil, &review.Round{Before: plays(90, 50), After: plays(-1, 1500)})
	if got := said(a, review.Surprise); !slices.Equal(got, []string{"slower Shop comes later"}) || a.Times[1].After.Middle != 1540 {
		t.Errorf("%q %+v", got, a.Times)
	}
}

func TestANewLineThatWasAskedForBringsItsValue(t *testing.T) {
	now := append(cart(), Text("Ready at", 20, 400), Text("Ten past nine", 200, 400), Button("Call", 320, 400, Blue()), Text("undefined", 20, 460))
	after := func() *review.Played { return play(t, shop(), now) }
	a, _ := judge(t, []string{"Ready at"}, &review.Round{Before: []*review.Played{play(t, shop(), cart()), play(t, shop(), cart())}, After: []*review.Played{after(), after()}})
	if got := said(a, review.Asked); !slices.Equal(got, []string{"new Ready at", "new Ten past nine"}) {
		t.Errorf("asked for: %q", got)
	}
	if got := said(a, review.Surprise); !slices.Equal(got, []string{"new Call button", "new undefined"}) {
		t.Errorf("surprises: %q", got)
	}
	for i := range a.Differences {
		if d := &a.Differences[i]; d.What == "Ten past nine" && d.Says != "It is new, beside “Ready at”." {
			t.Errorf("it says %q", d.Says)
		}
	}
}

func TestTextThatCannotBeReadIsNeverAskedFor(t *testing.T) {
	grey := func(v uint8) func(*Thing) { return func(q *Thing) { q.Colour.R, q.Colour.G, q.Colour.B = v, v, v } }
	for v, group := range map[uint8]review.Group{90: review.Asked, 215: review.Surprise} {
		now := func() *review.Played { return play(t, shop(), cart().Change("Delivery is free", grey(v))) }
		a, _ := judge(t, []string{"Delivery is free"}, &review.Round{Before: []*review.Played{play(t, shop(), cart()), play(t, shop(), cart())},
			After: []*review.Played{now(), now()}})
		if got := said(a, group); !slices.Equal(got, []string{"look Delivery is free"}) || len(a.Differences) != 1 {
			t.Errorf("a grey of %d is %+v", v, a.Differences)
		}
	}
}

// A sheet with a dark ground: a page that moved under it is no other page, and the ground is no other ground.
func TestAPageThatMovedUnderASheetIsTheSame(t *testing.T) {
	under := func(page Shown) Shown {
		dark := page.Change("Pay", func(q *Thing) { q.Colour = Red() })
		dark = append(dark, Thing{Label: "Close", Class: "RCTView", X: 0, Y: 90, W: W, H: H - 90, Clear: true})
		return append(dark, Thing{Label: "How much?", Class: "UILabel", X: 0, Y: 320, W: W, H: 80, Colour: Blue()})
	}
	lower := cart().Change("Pay", func(q *Thing) { q.Y += 20 }).Change("Delivery is free", func(q *Thing) { q.Y += 20 })
	lower = append(lower, Text("In two days", 20, 126))
	a, _ := judge(t, []string{"In two days"}, &review.Round{Before: []*review.Played{play(t, shop(), under(cart())), play(t, shop(), under(cart()))},
		After: []*review.Played{play(t, shop(), under(lower)), play(t, shop(), under(lower))}})
	if got := said(a, review.Surprise); len(got) != 0 {
		t.Errorf("%v: %+v", got, a.Differences)
	}
}

func TestADifferenceInTheDarkIsLookedAtTwice(t *testing.T) {
	day := func() []*review.Played { return []*review.Played{play(t, shop(), cart()), play(t, shop(), cart())} }
	pale := cart().Change("Pay", func(q *Thing) { q.Colour = Red() })
	a, wants := judge(t, nil, &review.Round{Before: day(), After: day()},
		&review.Round{Name: review.Dark, Before: day()[:1], After: []*review.Played{play(t, shop(), pale)}})
	if !slices.Contains(wants, review.Want{Round: 1}) {
		t.Fatalf("wants %v", wants)
	}
	if d := a.Differences[0]; !slices.Equal(d.Rounds, []int{1}) || d.What != "Pay button" {
		t.Errorf("%+v", d)
	}
}

func TestOnlyMotionsThatDoNotAgreeNeedAPlayFrameByFrame(t *testing.T) {
	slide := func(frames int) *review.Played {
		p := play(t, shop(), cart())
		r := To(shop(), cart())
		for i := range frames {
			left := 1 - float64(i)/float64(frames)
			r.Slide = append(r.Slide, left*left)
		}
		if frames > 0 {
			r.Slide = append(r.Slide, 0, 0)
		}
		p.Takes[1] = read(t, r)
		return p
	}
	for _, c := range []struct {
		want     string
		old, now int
	}{{"", 0, 0}, {"", 20, 20}, {"", 20, 21}, {"0", 20, 30}, {"0", 20, 0}, {"0", 4, 4}} {
		if got, all := review.Unsettled(slide(c.old), slide(c.now)); got != c.want || all {
			t.Errorf("%d frames and %d: %q %v", c.old, c.now, got, all)
		}
	}
	if _, all := review.Unsettled(slide(20), &review.Played{}); !all {
		t.Error("sides with other inputs are settled")
	}
}

func TestAMotionThatTakesLongerIsAskedForAgainAndSaid(t *testing.T) {
	slide := func(frames int) *review.Played {
		p := play(t, shop(), cart())
		r := To(shop(), cart())
		for i := range frames + 1 {
			left := 1 - float64(i)/float64(frames)
			r.Slide = append(r.Slide, left*left)
		}
		r.Slide = append(r.Slide, 0, 0)
		p.Takes[1], p.Stepped = read(t, r), true
		return p
	}
	normal := func() *review.Played { return play(t, shop(), cart()) }
	a, wants := judge(t, nil, &review.Round{Before: []*review.Played{normal(), slide(20)}, After: []*review.Played{normal(), slide(45)}})
	if !slices.Contains(wants, review.Want{Inputs: "0"}) {
		t.Errorf("wants %v", wants)
	}
	if len(a.Motions) != 1 || a.Motions[0].Group != review.Surprise || a.Motions[0].After.Glide < a.Motions[0].Before.Glide*1.5 {
		t.Fatalf("%+v", a.Motions)
	}
	a, _ = judge(t, nil, &review.Round{Before: []*review.Played{normal(), slide(20)}, After: []*review.Played{normal(), slide(20)}})
	if len(a.Differences) != 0 || a.Motions[0].Group != review.SameGroup {
		t.Errorf("the same motion: %+v", a.Differences)
	}
}

func TestAScriptsOwnRecordings(t *testing.T) {
	side := func(second Shown) *review.Played {
		return &review.Played{Recorded: true, Takes: []*review.Take{read(t, To(shop(), second))}, Inputs: []review.Input{{Verb: "step", Target: "1"}}}
	}
	before, after := side(cart()), side(cart().Without("Delivery is free"))
	a, _ := judge(t, nil, &review.Round{Before: []*review.Played{before}, After: []*review.Played{after}})
	if got := said(a, review.Surprise); !slices.Equal(got, []string{"gone Delivery is free"}) {
		t.Fatalf("%q", got)
	}
	if pictures := a.Pictures(before, after); len(pictures) != 4 || !bytes.Equal(pictures["pictures/b1.png"], PNG(cart())) {
		t.Errorf("%d pictures", len(pictures))
	}
}

func TestNoPlayIsNoReview(t *testing.T) {
	if _, _, err := review.Judge(nil, []*review.Round{{}}); !errors.Is(err, review.ErrPlays) {
		t.Errorf("%v", err)
	}
	if _, err := review.ReadTake(strings.NewReader("not an archive")); !errors.Is(err, review.ErrTake) {
		t.Errorf("%v", err)
	}
}

func TestTextOfAnAppCannotReachTheTerminal(t *testing.T) {
	if got := review.Plain("a\x1b[31mb\u202ec\nd", 50); strings.ContainsAny(got, "\x1b\u202e\n") {
		t.Errorf("%q", got)
	}
}

func TestAPictureOfAMotionIsAPair(t *testing.T) {
	data, err := json.Marshal([]review.MotionFrame{{MS: 16.7, File: "pictures/m1b001.png"}})
	if err != nil || string(data) != `[[16.7,"pictures/m1b001.png"]]` {
		t.Fatalf("%s %v", data, err)
	}
	var back []review.MotionFrame
	if err := json.Unmarshal(data, &back); err != nil || len(back) != 1 || back[0].MS != 16.7 || back[0].File != "pictures/m1b001.png" {
		t.Errorf("%+v %v", back, err)
	}
}
