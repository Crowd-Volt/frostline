package observeverbs

import (
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"frostline/domain/lifecycle"
	"frostline/ports"
)

// duoTypes are the kit's two iPhone Duo profiles beside a one-panel phone, as stack/devices has them.
func duoTypes() []lifecycle.DeviceType {
	word := func(s string) json.RawMessage { return json.RawMessage(`"` + s + `"`) }
	return []lifecycle.DeviceType{
		{ID: "iphone-17-pro", Points: []int{402, 874}},
		{ID: "iphone-duo", Family: word("dual-panel"), Posture: word("open"), Points: []int{669, 951}},
		{ID: "iphone-duo-closed", Family: word("dual-panel"), Posture: word("closed"), Points: []int{466, 678}},
	}
}

func postureRig(deviceType string) (*netRig, *fakeDevice) {
	device := toolDevice(nil)
	device.session.DeviceType = deviceType
	device.regions = ports.RegionsState{Scenes: 1, Sent: 1}
	rig := newRig(device)
	rig.types = duoTypes()
	return rig, device
}

// On the inner panel half grants one division region on the vertical centre line and open removes it; the outer panel takes
// closed, with no region.
func TestPostureSendsTheFoldOfTheLaunchedPanel(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ device, state, spec string }{
		{"iphone-duo", "half", "division:334.5,0,0,951"},
		{"iphone-duo", "HALF", "division:334.5,0,0,951"},
		{"iphone-duo", "open", ""},
		{"iphone-duo-closed", "closed", ""},
	} {
		rig, device := postureRig(c.device)
		got := rig.serve(t, "device posture", `{"state":"`+c.state+`"}`)
		if !got.flag("ok") || len(device.specs) != 1 || device.specs[0] != c.spec || got.str("regions") != c.spec ||
			got.str("posture") != strings.ToLower(c.state) || string(got.body["scenes"]) != "1" {
			t.Errorf("%s %s: %s, sent %q", c.device, c.state, got.stdout, device.specs)
		}
	}
}

// A one-panel device, an unknown profile, and a panel the posture is not on are refused before anything is sent, each with the
// launch that gets it; a bad state is a usage error before the device is opened.
func TestPostureRefusesWhatTheLaunchedPanelCannotTake(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ device, state, class, next string }{
		{"iphone-17-pro", "half", "unsupported", "--device-type iphone-duo"},
		{"", "half", "unsupported", "--device-type iphone-duo"},
		{"iphone-duo-nope", "half", "unsupported", "--device-type iphone-duo"},
		{"iphone-duo", "closed", "unsupported", "--device-type iphone-duo-closed"},
		{"iphone-duo-closed", "half", "unsupported", "--device-type iphone-duo --posture half"},
	} {
		rig, device := postureRig(c.device)
		got := rig.serve(t, "device posture", `{"state":"`+c.state+`"}`)
		if got.flag("ok") || got.str("error") != c.class || !strings.Contains(got.str("next")+got.str("hint"), c.next) || len(device.specs) != 0 {
			t.Errorf("%s %s: %s, sent %q", c.device, c.state, got.stdout, device.specs)
		}
	}
	rig, device := postureRig("iphone-duo")
	if got := rig.serve(t, "device posture", `{"state":"flat"}`); got.str("error") != "usage" || rig.opened != 0 || len(device.specs) != 0 {
		t.Errorf("flat: %s, opened %d", got.stdout, rig.opened)
	}
}

// SEC-posture-d1 F1: the profile is the one the host's session record names. The device can rewrite its run's result.json and
// frames, so nothing there reaches the rule: the session's DeviceType is all the verb reads, and a one-panel launch stays one.
func TestPostureTakesTheProfileOnlyFromTheHostsSessionRecord(t *testing.T) {
	t.Parallel()
	rig, device := postureRig("iphone-17-pro")
	device.answers = map[string]string{"device-profile": `{"id":"iphone-duo"}`} // anything the guest can answer is not asked
	if got := rig.serve(t, "device posture", `{"state":"half"}`); got.flag("ok") || len(device.specs) != 0 || len(device.asked) != 0 {
		t.Fatalf("a one-panel launch folded: %s, asked %q, sent %q", got.stdout, device.asked, device.specs)
	}
}

// A host that sends the spec to no scene is no effect; a device torn down mid-call or a folder at the request name is a
// device failure that names the way on; no answer is a kit without the follower.
func TestPostureSaysWhenTheHostDidNotTakeIt(t *testing.T) {
	t.Parallel()
	rig, device := postureRig("iphone-duo")
	device.regions = ports.RegionsState{Scenes: 2}
	if got := rig.serve(t, "device posture", `{"state":"half"}`); got.flag("ok") || got.str("error") != "no-effect" {
		t.Errorf("sent to none: %s", got.stdout)
	}
	rig, device = postureRig("iphone-duo")
	device.regionsErr = &ports.ReadError{Kind: ports.ReadFailed, Cause: errors.New("publish the scene regions: is a directory")}
	if got := rig.serve(t, "device posture", `{"state":"half"}`); got.str("error") != "device-failed" ||
		!strings.Contains(got.str("message"), "is a directory") || !strings.Contains(got.str("next"), "frostline --device d1 status") {
		t.Errorf("a folder in the way: %s", got.stdout)
	}
	rig, device = postureRig("iphone-duo")
	device.regionsErr = &ports.ReadError{Kind: ports.ReadTimedOut}
	if got := rig.serve(t, "device posture", `{"state":"open"}`); got.str("error") != "unsupported" || got.str("next") != "frostline version" {
		t.Errorf("no answer: %s", got.stdout)
	}
}
