package inputverbs_test

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"

	"frostline/domain/observe"
)

// form is a screen with a slider, a toggle and a picker with two wheels, as iOS 26.5 puts them into the tree.
func form(volume string, thumb float64, wifi, hour, half string) []observe.Node {
	node := func(id, parent int32, class, label, value string, x, y, w, h float64) observe.Node {
		return observe.Node{ID: observe.NodeID(id), Parent: observe.NodeID(parent), Class: class, Label: label, Value: value, Visible: yes(),
			Frame: []float64{x, y, w, h}, Center: []float64{x + w/2, y + h/2}}
	}
	out := []observe.Node{
		node(1, 0, "UIWindow", "", "", 0, 0, 402, 874),
		node(2, 1, "UISlider", "Volume", volume, 16, 231, 370, 31),
		node(3, 2, "_UILiquidLensView", "", "", thumb-18.5, 235, 37, 24),
		node(4, 1, "SwiftUI.AccessibilityNode", "Wifi", wifi, 16, 309, 370, 28),
		node(5, 1, "UIDatePicker", "", "", 66, 573, 320, 216),
		node(6, 5, "UIAccessibilityPickerComponent", "", hour, 218, 535, 45, 291),
		node(7, 5, "UIAccessibilityPickerComponent", "", half, 323, 535, 51, 291),
		node(8, 1, "UILabel", "Title", "", 16, 100, 100, 20),
	}
	out[3].Center = []float64{356.5, 323}
	now := float64(hour[0] - '0')
	out = append(out, node(10, 5, "UILabel", "7 o’clock", "", 218, 665+32*(7-now), 45, 32), node(11, 5, "UILabel", "8 o’clock", "", 218, 665+32*(8-now), 45, 32),
		node(12, 5, "UILabel", "9 o’clock", "", 218, 665+32*(9-now), 45, 32))
	return append(out, node(20, 5, "UILabel", "AM", "", 323, 665, 51, 32), node(21, 5, "UILabel", "PM", "", 323, 697, 51, 32))
}

func TestTapSetBringsAControlToItsValueAndReadsItBack(t *testing.T) {
	first := form("30%", 134.5, "0", "8 o’clock", "AM")
	b, _ := labelBox(t, first, form("30%", 134.5, "1", "8 o’clock", "AM"))
	got := b.run("a", "tap", "Wifi", "--set", "on")
	has(t, got, `{"ok":true,"label":"Wifi","control":"switch","value":["on"],"was":["off"],"frame":[16,309,370,28],"touches":1,"cmd":"tap"`)
	if got.outcome.Code != 0 || len(b.sent) != 1 || strings.Join(b.points(0), " ") != "1@356.5,323 3@356.5,323" {
		t.Fatalf("outcome %+v, sent %d: %v", got.outcome, len(b.sent), b.points(0))
	}
	if len(b.records.kept) != 1 || !strings.Contains(string(b.records.kept[0]), `"target": [356.5, 323.0], "kind": "tap"`) {
		t.Errorf("last action %s", b.records.kept)
	}
	has(t, b.run("b", "tap", "Wifi", "--set", "on"), `"value":["on"],"was":["on"],"frame":[16,309,370,28],"touches":0`)
	if len(b.sent) != 1 {
		t.Errorf("a switch that was on got %d more touches", len(b.sent)-1)
	}

	b, _ = labelBox(t, first, form("78%", 294.5, "0", "8 o’clock", "AM"), form("80%", 301, "0", "8 o’clock", "AM"))
	got = b.run("a", "tap", "Volume", "--set", "80%")
	has(t, got, `"control":"slider","value":["80%"],"was":["30%"],"frame":[16,231,370,31],"touches":2`)
	for i, from := range []string{"@134.5,246.5", "@294.5,246.5"} { // the second touch takes the thumb where the first one left it
		if points := strings.Join(b.points(i), " "); !strings.Contains(strings.Join(strings.Fields(points)[:2], " ")+" ", from+" ") {
			t.Errorf("drag %d starts not at %s: %s", i, from, points)
		}
	}

	b, _ = labelBox(t, first, form("30%", 134.5, "0", "9 o’clock", "AM"), form("30%", 134.5, "0", "9 o’clock", "PM"))
	has(t, b.run("a", "tap", "--text", "8 o’clock", "--set", "9", "--set", "PM"), `"label":"8 o’clock","control":"picker","value":["9 o’clock","PM"],"was":["8 o’clock","AM"]`)
}

func TestTapSetSaysWhyAControlDidNotGetThere(t *testing.T) {
	first := form("30%", 134.5, "0", "8 o’clock", "AM")
	for _, c := range []struct {
		says string
		argv []string
		sent int
	}{
		{`'Wifi' is off after 2 touches, not on: the switch did not take it: two taps, and it still is off`, []string{"Wifi", "--set", "on"}, 2},
		{`'Title' is no switch, slider, stepper or picker that shows its wheels: it takes no --set`, []string{"Title", "--set", "on"}, 0},
		{`'Volume' takes no --set loud: a slider takes a number or a percentage, not \"loud\"`, []string{"Volume", "--set", "loud"}, 0},
		{`'8 o’clock' takes no --set 9 --set 10 --set 11: it has 2 wheels, now \"8 o’clock\", \"AM\"`, []string{"8 o’clock", "--set", "9", "--set", "10", "--set", "11"}, 0},
		{`tap --set takes the LABEL of a control`, []string{"200", "400", "--set", "on"}, 0},
		{`it takes no --hold-ms, --frames or --strict`, []string{"Wifi", "--set", "on", "--hold-ms", "600"}, 0},
	} {
		b, _ := labelBox(t, first)
		got := b.run("a", append([]string{"tap"}, c.argv...)...)
		has(t, got, c.says)
		if got.outcome.Code == 0 || len(b.sent) != c.sent {
			t.Errorf("%v: code %d after %d touches", c.argv, got.outcome.Code, len(b.sent))
		}
	}
}

// Between two touches the control is read again: when that fails, the answer says with what, and not that the control is gone.
func TestTapSetSaysWhatStoppedItBetweenTwoTouches(t *testing.T) {
	first := form("30%", 134.5, "0", "8 o’clock", "AM")
	for says, err := range map[string]error{
		"the call's time was up":                  fmt.Errorf("observer: %w", context.DeadlineExceeded),
		"the screen could not be read: no answer": errors.New("no answer"),
		"it was gone from the screen":             nil,
	} {
		b, screens := labelBox(t, first, first[:1])
		screens.readErr = func(sent int) error {
			if sent == 0 {
				return nil
			}
			return err
		}
		got := b.run("a", "tap", "Volume", "--set", "80%")
		has(t, got, "'Volume' is 30% after 1 touches, not 80%: "+says)
	}
}
