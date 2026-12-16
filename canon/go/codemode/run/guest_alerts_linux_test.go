//go:build linux

package run

import (
	"slices"
	"testing"

	"frostline/codemode/runjson"
)

// fl's alert reading on the tree a real UIKit alert gives: each button holds a label view with the same text and center
// (stack/tools/tests/test_fl_alerts.py, ported). The guest is node running the real prelude against a real Broker
// (guest_bridge_linux_test.go); the device is guest_events_linux_test.go's queueDevice.

// alertsUIKit is the raw tree of a UIAlertController, measured on lab 9 (4.38.31): it lists "Allow" and "Don't Allow" twice
// each, same text and center.
func alertsUIKit() runjson.Object {
	return eventsTree(
		eventsNode(1, "Allow access?", runjson.Object{"cls": "UIAlertController"}),
		eventsNode(2, "Allow", runjson.Object{"p": 1, "button": true, "c": []any{275, 497}}),
		eventsNode(3, "Allow", runjson.Object{"p": 2, "button": true, "c": []any{275, 497}}),
		eventsNode(4, "Don't Allow", runjson.Object{"p": 1, "button": true, "c": []any{127, 497}}),
		eventsNode(5, "Don't Allow", runjson.Object{"p": 4, "button": true, "c": []any{127, 497}}),
	)
}

// newAlertsDevice answers the UIKit alert to the first raw tree read, then a plain screen; a look gives both buttons' rows and
// every other verb a bare ok.
func newAlertsDevice() *queueDevice {
	device := newQueueDevice(map[string][]runjson.Object{"look --raw": {alertsUIKit()}})
	device.defaults = map[string]runjson.Object{
		"look": {"ok": true, "rows": []any{
			runjson.Object{"ref": "e2~s9", "label": "Allow", "c": []any{275, 497}},
			runjson.Object{"ref": "e4~s9", "label": "Don't Allow", "c": []any{127, 497}},
		}},
		"tap": {"ok": true},
	}
	return device
}

func TestGuestAlertsEachUIKitButtonIsOneAction(t *testing.T) {
	eventsWant(t, "const a = fl.snapshot().alerts()[0]; return [a.actions.map(x => x.label), a.action('Allow').label]",
		newAlertsDevice(), []any{[]any{"Allow", "Don't Allow"}, "Allow"})
}

func TestGuestAlertsDismissAlertsTapsTheButton(t *testing.T) {
	device := newAlertsDevice()
	eventsWant(t, "return fl.dismiss_alerts(['Allow'])", device, []any{"Allow"})
	tapped := slices.ContainsFunc(device.calls(), func(argv []string) bool {
		return argv[0] == "tap" && argv[len(argv)-1] == "@e2~s9"
	})
	if !tapped {
		t.Fatalf("no tap on @e2~s9 in %q", device.calls())
	}
}
