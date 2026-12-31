package observeverbs

import (
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/ports"
)

// duoTypes are the kit's two iPhone Duo profiles beside a phone with one screen, as stack/devices has them.
func duoTypes() []lifecycle.DeviceType {
	word := func(s string) json.RawMessage { return json.RawMessage(`"` + s + `"`) }
	outer, inner := [2]int{466, 678}, [2]int{669, 951}
	postures := []lifecycle.Posture{
		{Name: "closed", Panel: 1, Points: outer, Hinge: 1},
		{Name: "half", Panel: 3, Points: inner, Hinge: 2, Angle: 2.33504, Regions: "surface:0,0,669,951:inner;division:0,455.5,669,40,20,0,20,0:fold"},
		{Name: "open", Panel: 3, Points: inner, Hinge: 3, Angle: 3.14159, Regions: "surface:0,0,669,951:inner;division:0,455.5,669,40,20,0,20,0:-fold"},
	}
	return []lifecycle.DeviceType{
		{ID: "iphone-17-pro", Points: []int{402, 874}},
		{ID: "iphone-duo", Family: word("dual-panel"), Posture: word("open"), Points: inner[:], Postures: postures},
		{ID: "iphone-duo-closed", Family: word("dual-panel"), Posture: word("closed"), Points: outer[:], Postures: postures},
	}
}

func postureRig(deviceType string) (*netRig, *fakeDevice) {
	device := toolDevice(nil)
	device.session.DeviceType = deviceType
	device.folded = ports.PostureState{Scenes: 1, Sent: 1, Applied: 1, Shown: true, Took: 90 * time.Millisecond}
	rig := newRig(device)
	rig.types = duoTypes()
	return rig, device
}

// Every posture goes to a phone with two screens, however it was started: the answer names the screen that is lit now.
func TestPostureFoldsAPhoneThatRunsWhicheverScreenItStartedOn(t *testing.T) {
	t.Parallel()
	for _, started := range []string{"iphone-duo", "iphone-duo-closed"} {
		// the screen and the fold are the app's: the opened screen lies in the phone on its side, so an upright app is wider than high there
		for _, c := range []struct {
			state, screen, regions string
			stands                 model.Orientation
		}{
			{"closed", "[466,678]", "", model.Portrait},
			{"closed", "[678,466]", "", model.LandscapeRight},
			{"half", "[951,669]", "division:455.5,0,40,669", model.LandscapeLeft},
			{"half", "[669,951]", "division:0,455.5,669,40", model.Portrait},
			{"OPEN", "[951,669]", "", model.LandscapeLeft},
		} {
			rig, device := postureRig(started)
			device.folded.Orientation = c.stands
			got := rig.serve(t, "device posture", `{"state":"`+c.state+`"}`)
			name := strings.ToLower(c.state)
			if !got.flag("ok") || len(device.postures) != 1 || device.postures[0].Name != name || got.str("posture") != name ||
				string(got.body["screen"]) != c.screen || got.str("regions") != c.regions || string(got.body["scenes"]) != "1" {
				t.Errorf("%s %s: %s, asked %+v", started, c.state, got.stdout, device.postures)
			}
		}
	}
}

// The fold is shown to who watches: asked for with --motion, and while a recording of this very phone runs. Everybody else gets the end at once.
func TestPostureIsSeenToFoldOnlyWhereSomebodyWatches(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		args     string
		recorded model.DeviceID
		motion   bool
	}{
		{`{"state":"open"}`, "", false},
		{`{"state":"open","motion":false}`, "another", false},
		{`{"state":"open","motion":true}`, "", true},
		{`{"state":"open"}`, "d1", true},
	} {
		rig, device := postureRig("iphone-duo")
		rig.recorded = c.recorded
		got := rig.serve(t, "device posture", c.args)
		if !got.flag("ok") || len(device.postures) != 1 || device.postures[0].Motion != c.motion {
			t.Errorf("%s, recorded %q: %s, asked %+v", c.args, c.recorded, got.stdout, device.postures)
		}
	}
}

// A phone with one screen and a profile the kit does not have are refused before anything is asked, with the launch that gets a phone
// that folds; a bad state is a usage error before the device is opened.
func TestPostureIsRefusedWhereNothingFolds(t *testing.T) {
	t.Parallel()
	for _, id := range []string{"iphone-17-pro", "", "iphone-duo-nope"} {
		rig, device := postureRig(id)
		device.session.Name = "Notes"
		got := rig.serve(t, "device posture", `{"state":"half"}`)
		if got.flag("ok") || got.str("error") != "unsupported" || got.str("next") != "frostline --device duo up Notes --device-type iphone-duo --runtime 27.2-duo" || len(device.postures) != 0 {
			t.Errorf("%s: %s, asked %+v", id, got.stdout, device.postures)
		}
	}
	rig, device := postureRig("iphone-17-pro")
	device.session.Name = ""
	if got := rig.serve(t, "device posture", `{"state":"half"}`); got.str("next") != "" || !strings.Contains(got.str("hint"), "--device-type iphone-duo") {
		t.Errorf("an app without a name: %s", got.stdout)
	}
	rig, device = postureRig("iphone-duo")
	if got := rig.serve(t, "device posture", `{"state":"flat"}`); got.str("error") != "usage" || rig.opened != 0 || len(device.postures) != 0 {
		t.Errorf("flat: %s, opened %d", got.stdout, rig.opened)
	}
}

// SEC-posture-d1 F1: the profile is the one the host's session record names. The device can rewrite its run's result.json and
// frames, so nothing there reaches the rule: the session's DeviceType is all the verb reads, and a phone with one screen stays one.
func TestPostureTakesTheProfileOnlyFromTheHostsSessionRecord(t *testing.T) {
	t.Parallel()
	rig, device := postureRig("iphone-17-pro")
	device.answers = map[string]string{"device-profile": `{"id":"iphone-duo"}`} // anything the guest can answer is not asked
	if got := rig.serve(t, "device posture", `{"state":"half"}`); got.flag("ok") || len(device.postures) != 0 || len(device.asked) != 0 {
		t.Fatalf("a phone with one screen folded: %s, asked %q %+v", got.stdout, device.asked, device.postures)
	}
}

// "ok" is said only when every scene of the app took the screen and the picture is that screen's. A phone without an app on it is folded:
// the next app starts there.
func TestPostureSaysWhatIsMissing(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		class, says, wants string
		answer             ports.PostureState
	}{
		{"", "", "", ports.PostureState{}},
		{"", "", "", ports.PostureState{Scenes: 2, Sent: 1, Applied: 1, Shown: true}}, // the other one is not up yet: it starts on the screen
		{"no-effect", "1 of the app's 2 scenes did not take the 669 x 951 screen", "frostline logs", ports.PostureState{Scenes: 2, Sent: 2, Applied: 1, Failed: 1, Shown: true}},
		{"timeout", "after 8s", "frostline look", ports.PostureState{Scenes: 1, Sent: 1, Error: "no-answer", Took: 8 * time.Second}},
		{"timeout", "no picture", "frostline look", ports.PostureState{Scenes: 1, Sent: 1, Applied: 1}},
		{"unsupported", "another build", "frostline version", ports.PostureState{Error: "malformed"}},
	} {
		rig, device := postureRig("iphone-duo-closed")
		device.folded = c.answer
		got := rig.serve(t, "device posture", `{"state":"half"}`)
		if got.flag("ok") != (c.class == "") || got.str("error") != c.class || !strings.Contains(got.str("message"), c.says) ||
			!strings.HasPrefix(strings.Replace(got.str("next"), " --device d1", "", 1), c.wants) {
			t.Errorf("%+v: %s", c.answer, got.stdout)
		}
	}
	rig, device := postureRig("iphone-duo")
	device.foldErr = &ports.ReadError{Kind: ports.ReadFailed, Cause: errors.New("publish the posture: is a directory")}
	if got := rig.serve(t, "device posture", `{"state":"half"}`); got.str("error") != "device-failed" ||
		!strings.Contains(got.str("message"), "is a directory") || !strings.Contains(got.str("next"), "frostline --device d1 status") {
		t.Errorf("a folder in the way: %s", got.stdout)
	}
	rig, device = postureRig("iphone-duo")
	device.foldErr = &ports.ReadError{Kind: ports.ReadTimedOut}
	if got := rig.serve(t, "device posture", `{"state":"open"}`); got.str("error") != "timeout" ||
		!strings.Contains(got.str("message"), "busy with an earlier fold") || got.str("next") != "frostline --device d1 look" {
		t.Errorf("no answer: %s", got.stdout)
	}
	rig, device = postureRig("iphone-duo") // an app that crashed on the fold is not busy
	device.foldErr = &ports.ReadError{Kind: ports.ReadAppEnded}
	if got := rig.serve(t, "device posture", `{"state":"open"}`); got.str("error") != "gone" || got.str("why") != "app-exited" ||
		!strings.Contains(got.str("message"), "is not running") || !strings.Contains(got.stdout, "relaunch") {
		t.Errorf("the app ended: %s", got.stdout)
	}
}
