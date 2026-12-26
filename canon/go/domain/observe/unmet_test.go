package observe

import (
	"slices"
	"strings"
	"testing"
)

// An expectation says what it wanted and what is there instead, each once, then how long that took.
func TestAnUnmetExpectationSaysWhatIsThereInstead(t *testing.T) {
	t.Parallel()
	slow := &TreeCut{Slow: true}
	for _, c := range []struct {
		want string
		said Unmet
	}{
		{"expected 'Sent to Ada', the screen says 'Sent to undefined'. Waited 10 s, for the last 9.6 s nothing on the screen moved. Screen shows: Sent to undefined | Friday",
			Unmet{Step: "step", Wanted: []string{"visible 'Sent to Ada'"}, Items: []string{"visible 'Sent to Ada'"}, Visible: []string{"Sent to Ada"},
				Labels: []string{"Sent to undefined", "Friday"}, WaitedS: 10, StillS: 9.68, Scale: 1}},
		{"expected 'Done', the screen has nothing like it. Waited 2 s of app time. Screen shows: no readable labels",
			Unmet{Step: "expect", Wanted: []string{"visible 'Done'"}, Items: []string{"visible 'Done'"}, Visible: []string{"Done"}, WaitedS: 2, StillS: 0.9, Scale: 4}},
		{"step 'save': expected 'Done', it was not found, and part of the app was not read: it answered too slowly; forward-down: api. Waited 2 s. Screen shows: Home",
			Unmet{Step: "save", Wanted: []string{"visible 'Done'"}, Items: []string{"visible 'Done'", "forward-down: api"}, Visible: []string{"Done"},
				Labels: []string{"Home"}, Cut: slow, WaitedS: 2, Scale: 1}},
		{"expected 'Home' to go, it is still there. Waited 3 s, and nothing on the screen moved. Screen shows: Home",
			Unmet{Wanted: []string{"gone 'Home'"}, Items: []string{"gone 'Home'"}, Labels: []string{"Home"}, WaitedS: 3, StillS: 12, Scale: 1}},
		{"expected the screen to change, it did not. Waited 1 s. Screen shows: Home",
			Unmet{Wanted: []string{WantsChange}, Items: []string{WantsChange}, Labels: []string{"Home"}, WaitedS: 1, Scale: 1}},
		{"expected another screen, it is the same screen. Waited 1 s. Screen shows: Home",
			Unmet{Wanted: []string{WantsNavigated}, Items: []string{WantsNavigated}, Labels: []string{"Home"}, WaitedS: 1, Scale: 1}},
		{"expected 'A' and 'Bee' and 'C' to go and another screen: 'Bee' is not there, the screen says 'Bees'; 'C' is still there; " +
			"nobody can say that it is one: x. Waited 1 s. Screen shows: A | Bees | C",
			Unmet{Wanted: []string{"visible 'A'", "visible 'Bee'", "gone 'C'", WantsNavigated}, Items: []string{"visible 'Bee'", "gone 'C'", WantsNavigated + " (not proven: x)"},
				Visible: []string{"A", "Bee"}, Labels: []string{"A", "Bees", "C"}, WaitedS: 1, Scale: 1}},
		{"expected pixel 1,2=#fff, pixel 1,2=#fff (#000000). Waited 1 s. Screen shows: a | b | c | d | e | f | g | h (+1 more)",
			Unmet{Wanted: []string{"pixel 1,2=#fff"}, Items: []string{"pixel 1,2=#fff (#000000)"}, Labels: []string{"a", "b", "c", "d", "e", "f", "g", "h", "i"}, WaitedS: 1, Scale: 1}},
	} {
		if got := c.said.Message(); got != c.want {
			t.Errorf("said\n%s\nwant\n%s", got, c.want)
		}
	}
	badges := Unmet{Wanted: []string{"visible 'Order 1234 placed'"}, Items: []string{"visible 'Order 1234 placed'"}, Visible: []string{"Order 1234 placed"},
		Labels: []string{"A", "3", "d", "Order 1234 is placed"}, WaitedS: 1, Scale: 1}
	if got := badges.Closest(); !slices.Equal(got, []string{"Order 1234 is placed"}) {
		t.Errorf("beside a badge and an initial: %q", got)
	}
	if badges.Labels = badges.Labels[:3]; len(badges.Closest()) != 0 || !strings.Contains(badges.Message(), "the screen has nothing like it") {
		t.Errorf("a badge is what the screen says instead: %s", badges.Message())
	}
	two := Unmet{Items: []string{"visible 'Bee'", "visible 'Been'"}, Visible: []string{"A", "Bee", "Been"}, Labels: []string{"Bees", "As"}}
	if got := two.Closest(); !slices.Equal(got, []string{"Bees"}) {
		t.Errorf("the closest labels: %q", got)
	}
}
