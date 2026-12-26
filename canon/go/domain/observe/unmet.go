package observe

import (
	"fmt"
	"math"
	"slices"
	"strings"
	"unicode/utf8"
)

// Unmet is an expectation whose time ran out, for its message.
type Unmet struct {
	Cut     *TreeCut // what of the screen was not read
	Step    string   // the name of the step
	Wanted  []string // every condition: "visible 'A'", "gone 'B'", "pixel ...", or words of its own
	Items   []string // the conditions that did not hold, in the same words
	Visible []string // the labels among Wanted that had to be there
	Labels  []string // what the screen says
	WaitedS float64  // app seconds
	StillS  float64  // app seconds for which nothing on the screen had moved at the end; 0 when that is not known
	Scale   int64    // host seconds in one of the app's
}

// The two conditions of an expectation that name no label.
const (
	WantsChange    = "the screen changes"
	WantsNavigated = "another screen (navigated)"
)

// defaultSteps are the names of a step that nobody named.
var defaultSteps = []string{"", "step", "expect"} //nolint:gochecknoglobals // a constant list

// Message says what was expected and what the screen says instead, first and once; then how long that took, and the screen.
func (u *Unmet) Message() string {
	return u.named() + "expected " + u.expected() + u.found() + ". " + u.waited() + " Screen shows: " + u.screen()
}

// Ended is Message for an app that ended meanwhile: why says so.
func (u *Unmet) Ended(why string) string { return u.named() + "expected " + u.expected() + "; " + why }

func (u *Unmet) named() string {
	if slices.Contains(defaultSteps, u.Step) {
		return ""
	}
	return "step " + PyRepr(u.Step) + ": "
}

// Closest are the labels on the screen nearest to the ones that are missing.
func (u *Unmet) Closest() []string {
	out := []string{}
	for _, label := range u.Visible {
		if !slices.Contains(u.Items, "visible "+PyRepr(label)) {
			continue
		}
		for _, near := range u.near(label) {
			if !slices.Contains(out, near) {
				out = append(out, near)
			}
		}
	}
	return out
}

// near are the labels that may stand where label should. One of less than a third of its length is none: an initial, a badge or a day of
// the month is part of many a text, and it is not what the screen says instead.
func (u *Unmet) near(label string) []string {
	whole := utf8.RuneCountInString(label)
	near := slices.DeleteFunc(ClosestLabels(label, u.Labels, len(u.Labels)), func(name string) bool { return 3*utf8.RuneCountInString(name) < whole })
	return near[:min(len(near), 3)]
}

func (u *Unmet) expected() string {
	words := make([]string, len(u.Wanted))
	for i, item := range u.Wanted {
		words[i] = item
		if label, visible := strings.CutPrefix(item, "visible "); visible {
			words[i] = label
		} else if label, gone := strings.CutPrefix(item, "gone "); gone {
			words[i] = label + " to go"
		} else if item == WantsChange {
			words[i] = "the screen to change"
		} else if item == WantsNavigated {
			words[i] = "another screen"
		}
	}
	return strings.Join(words, " and ")
}

// found says what did not hold. An expectation of one condition does not name it a second time.
func (u *Unmet) found() string {
	if len(u.Wanted) == 1 && len(u.Items) != 0 {
		out := ", " + u.instead(u.Items[0], true)
		for _, more := range u.Items[1:] { // a forward that is down
			out += "; " + more
		}
		return out
	}
	words := make([]string, len(u.Items))
	for i, item := range u.Items {
		words[i] = u.instead(item, false)
	}
	return ": " + strings.Join(words, "; ")
}

func (u *Unmet) instead(item string, alone bool) string {
	unread := u.Cut.Unread()
	for _, label := range u.Visible {
		if item != "visible "+PyRepr(label) {
			continue
		}
		name := PyRepr(label)
		if alone {
			name = "it"
		}
		if near := u.near(label); len(near) != 0 {
			quoted := make([]string, len(near))
			for i := range near {
				quoted[i] = PyRepr(near[i])
			}
			says := "the screen says " + strings.Join(quoted, ", ")
			if !alone {
				says = name + " is not there, " + says
			}
			if unread != "" {
				says += "; " + unread
			}
			return says
		}
		if unread != "" {
			return name + " was not found, and " + unread
		}
		return "the screen has nothing like " + name
	}
	if label, gone := strings.CutPrefix(item, "gone "); gone {
		name, why, unsure := strings.Cut(label, notProven)
		switch {
		case unsure:
			return "nobody can say that " + name + " is gone: " + strings.TrimSuffix(why, ")")
		case alone:
			return "it is still there"
		}
		return name + " is still there"
	}
	switch why, unsure := strings.CutPrefix(item, WantsNavigated+notProven); {
	case item == WantsChange:
		return "it did not"
	case item == WantsNavigated:
		return "it is the same screen"
	case unsure:
		return "nobody can say that it is one: " + strings.TrimSuffix(why, ")")
	}
	return item
}

// restS is how long nothing must have moved to be worth a word.
const restS = 1

func (u *Unmet) waited() string {
	unit := " s"
	if u.Scale > 1 {
		unit = " s of app time"
	}
	said := fmt.Sprintf("Waited %g%s", u.WaitedS, unit)
	switch still := math.Floor(u.StillS*10) / 10; {
	case still < restS:
	case still >= u.WaitedS:
		said += ", and nothing on the screen moved"
	default:
		said += fmt.Sprintf(", for the last %g s nothing on the screen moved", still)
	}
	return said + "."
}

func (u *Unmet) screen() string {
	if len(u.Labels) == 0 {
		return "no readable labels"
	}
	shown := make([]string, 0, 8)
	for _, label := range u.Labels[:min(len(u.Labels), 8)] {
		shown = append(shown, truncateRunes(label, 60))
	}
	out := strings.Join(shown, " | ")
	if more := len(u.Labels) - 8; more > 0 {
		out += fmt.Sprintf(" (+%d more)", more)
	}
	return out
}
