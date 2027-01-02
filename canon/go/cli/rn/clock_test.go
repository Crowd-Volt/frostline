package rn

import (
	"fmt"
	"strings"
	"testing"
)

// The same moment and the minute after it, as status bars write them.
var clocks = []struct{ now, later string }{
	{"6:13", "6:14"},
	{"06:59", "07:00"},
	{"6:13 AM", "6:14 AM"},
	{"11:59\u202fAM", "12:00\u202fPM"},
	{"6:13 p.\u00a0m.", "6:14 p.\u00a0m."},
	{"6:13 a.m.", "6:14 a.m."},
	{"\u200f6:13 \u05d0\u05d7\u05d4\u05f4\u05e6\u200f", "\u200f6:14 \u05d0\u05d7\u05d4\u05f4\u05e6\u200f"}, // Hebrew
	{"\u200e6:13", "\u200e6:14"},                                                 // a mark of direction alone
	{"\u0666:\u0661\u0663 \u0635", "\u0666:\u0661\u0664 \u0635"},                 // Arabic, its own digits
	{"\u061c6:13 \u0645", "\u061c6:14 \u0645"},                                   // Arabic, other digits
	{"\u06f6:\u06f1\u06f3", "\u06f6:\u06f1\u06f4"},                               // Persian
	{"\u06f6:\u06f1\u06f3 \u0642.\u0638.", "\u06f6:\u06f1\u06f4 \u0642.\u0638."}, // Persian, half of the day
	{"\u4e0a\u53486:13", "\u4e0a\u53486:14"},                                     // Chinese
	{"\u5348\u5f8c6:13", "\u5348\u5f8c6:14"},                                     // Japanese
	{"\uc624\uc804 6:13", "\uc624\uc804 6:14"},                                   // Korean
	{"6 h 13", "6 h 14"},                                                         // French in Canada
	{"\u03c0.\u03bc. 6:13", "\u03c0.\u03bc. 6:14"},                               // Greek
	{"6.13", "6.14"},                           // Finnish
	{"6.13 ip.", "6.14 ip."},                   // Finnish, half of the day
	{"6:13 CH", "6:14 CH"},                     // Vietnamese
	{"\u00d6\u00d6 6:13", "\u00d6\u00d6 6:14"}, // Turkish
	{"\u0967\u0968:\u0967\u0969 AM", "\u0967\u0968:\u0967\u096a AM"},                                                                           // Marathi
	{"6:13 \u0e01\u0e48\u0e2d\u0e19\u0e40\u0e17\u0e35\u0e48\u0e22\u0e07", "6:14 \u0e01\u0e48\u0e2d\u0e19\u0e40\u0e17\u0e35\u0e48\u0e22\u0e07"}, // Thai
}

// MEASURED 2026-12-25: a wait of 10 s took 19.7, as 6:13 became 6:14 in it. The status bar's clock is no movement, however it is written.
func TestTheClockIsNoMovement(t *testing.T) {
	quick(t)
	for _, c := range clocks {
		if !sameScreen([]string{c.now, "Fern", "Continue"}, []string{c.later, "Fern", "Continue"}) {
			t.Errorf("%q and %q are two screens", c.now, c.later)
		}
		if sameScreen([]string{c.now, "Fern"}, []string{c.now, "Fern", "Continue"}) {
			t.Errorf("beside %q nothing is compared", c.now)
		}
	}
	for _, c := range []struct{ now, later string }{{"6:13", "6:14"}, {"\u0666:\u0661\u0663 \u0635", "\u0666:\u0661\u0664 \u0635"}} {
		box := newFakeBox(t, false)
		box.put(t, "wait-miss", `{"ok":false,"error":"timeout"}`)
		var looks []string
		for i := range 40 { // the minute ends between every two looks
			looks = append(looks, fmt.Sprintf(`{"ok":true,"labels":[{"label":%q},{"label":"Fern"}]}`, []string{c.now, c.later}[i%2]))
		}
		// Five looks are enough for a screen that stands still. Where the clock is a movement none ever is, and the looks go on to this last one,
		// which says that more is to come. How long a look takes plays no part, so a busy machine changes nothing.
		box.put(t, "looks", strings.Join(append(looks, `{"ok":true,"labels":[{"label":"Loading"}]}`), "\n"))
		if !box.env.stoodStill(t.Context(), &labelAsk{label: "Sign in"}) {
			t.Errorf("%q and %q: only the clock went on, and the screen did not stand still", c.now, c.later)
		}
	}
}

// The battery is none either, by its words, and in every language by its place.
func TestTheBatteryIsNoMovement(t *testing.T) {
	for _, b := range [][2]string{{"Battery, 85%", "Battery, 84%"}, {"85% battery power", "84% battery power"}, {"Battery, 85%, charging", "Battery, 86%, charging"}} {
		if !sameScreen([]string{b[0], "Fern"}, []string{b[1], "Fern"}) {
			t.Errorf("%q and %q are two screens", b[0], b[1])
		}
	}
	box := newFakeBox(t, false)
	box.put(t, "look", `{"ok":true,"labels":[{"label":"klokken 6 og 13","x":73,"y":32},{"label":"\u0634\u062d\u0646 \u0668\u0665\u066a","x":350,"y":32},`+
		`{"label":"Shop","x":60,"y":32},{"label":"Order 7","x":201,"y":62},{"label":"85%","x":201,"y":400}]}`)
	labels, err := box.env.labels(t.Context())
	if got := strings.Join(labels, "|"); err != nil || got != "Shop|Order 7|85%" {
		t.Errorf("%q, %v", got, err)
	}
}

// Words and numbers of the app are compared, and a clock is told from them.
func TestWhatIsNoClock(t *testing.T) {
	for _, c := range [][2]string{
		{"Loading 41%", "Loading 42%"}, {"41%", "42%"}, {"6:13 left", "6:14 left"}, {"Lunch 12:30", "Lunch 13:30"}, {"3 of 7", "4 of 7"}, {"$4.99", "$5.99"},
		{"6:13:05", "6:13:06"}, {"16", "17"}, {"Room 6:13", "Room 6:14"}, {"", "6 13"},
	} {
		if sameScreen([]string{c[0]}, []string{c[1]}) {
			t.Errorf("%q and %q are one screen", c[0], c[1])
		}
	}
	for _, c := range clocks {
		if dotted := clockDotRx.MatchString(c.now); isClock(c.now) == dotted {
			t.Errorf("%q: a clock %v", c.now, isClock(c.now))
		}
	}
	if !goesOn([]string{"\u0666:\u0661\u0663 \u0635"}) || goesOn([]string{"4.50"}) || sayLabels([]string{"\u5348\u5f8c6:13", "4.50"}) != "4.50" {
		t.Error("a screen with only a clock has no words, and a price is one")
	}
}
