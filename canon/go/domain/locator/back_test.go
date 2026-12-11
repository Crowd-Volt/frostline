package locator

import (
	"reflect"
	"testing"
)

// BackTargets keeps backGroups' order with each group's buttons, then its other members, topmost first; a node in two groups is
// listed once, under the first; and a bar button that only sits where a back item would is no choice beside a named one.
func TestBackTargetsOrderGroupsAndKeepsNonButtonsLast(t *testing.T) {
	nodes := []Node{
		navNode("Back", 40, 80, nil),                // 0: named and labelled, no button role
		navNode("chevron.backward", 40, 82, button), // 1: named, a button
		navNode("Go back", 200, 500, button),        // 2: labelled, outside the bar
		navNode("", 50, 90, backItem),               // 3: an unnamed bar button
	}
	want := []BackChoice{{NavBack, 1}, {NavBack, 0}, {BackLabel, 2}}
	if got := BackTargets(nodes); !reflect.DeepEqual(got, want) {
		t.Fatalf("got %+v, want %+v", got, want)
	}
	// With no named or labelled control, the bar buttons are the choices.
	if got := BackTargets(nodes[3:]); !reflect.DeepEqual(got, []BackChoice{{NavBarButton, 0}}) {
		t.Fatalf("bar only: %+v", got)
	}
	if got := BackTargets([]Node{}); len(got) != 0 {
		t.Fatalf("empty: %+v", got)
	}
}
