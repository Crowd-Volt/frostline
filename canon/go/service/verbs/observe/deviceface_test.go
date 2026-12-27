package observeverbs

import (
	"context"
	"slices"
	"strings"
	"testing"

	"frostline/ports"
)

func faceDevice(state ports.FaceState) *fakeDevice {
	device := toolDevice(nil)
	device.face = state
	return device
}

// The word goes to the display host as it is, with the time an app has to ask, and the reply is what the host said and what comes next.
func TestFaceIDSaysWhatTheDeviceSaid(t *testing.T) {
	t.Parallel()
	enrolled := ports.FaceState{Outcome: "done", Enrolled: true}
	asking := ports.FaceState{Outcome: "done", Enrolled: true, Asking: true}
	for args, want := range map[string]struct {
		asked, next string
		state       ports.FaceState
	}{
		`{"change":"enroll"}`:              {"enroll 10s", "device face-id match", enrolled},
		`{"change":"unenroll"}`:            {"unenroll 10s", "", ports.FaceState{Outcome: "done"}},
		`{"change":"status"}`:              {"status 10s", "device face-id match", asking},
		`{"change":"match"}`:               {"match 10s", "", enrolled},
		`{"change":"match","wait":0}`:      {"match 0s", "", enrolled},
		`{"change":"no-match","wait":0.5}`: {"no-match 500ms", "look", asking},
	} {
		device := faceDevice(want.state)
		got := newRig(device).serve(t, "device face-id", args)
		if !got.flag("ok") || got.flag("enrolled") != want.state.Enrolled || got.flag("asking") != want.state.Asking || !slices.Equal(device.faces, []string{want.asked}) ||
			!strings.HasSuffix(got.str("next"), want.next) || want.next == "" && got.str("next") != "" {
			t.Errorf("%s: %s asked %q", args, got.stdout, device.faces)
		}
	}
}

// Nobody asked: the call says how long it waited, or, with nobody enrolled, what iOS tells the app instead of a sheet.
func TestFaceIDFailsWhenNoAppAsks(t *testing.T) {
	t.Parallel()
	got := newRig(faceDevice(ports.FaceState{Outcome: "not-asked"})).serve(t, "device face-id", `{"change":"match"}`)
	if got.str("error") != "not-found" || !strings.Contains(got.str("message"), "LAError -7") || !strings.HasSuffix(got.str("next"), "device face-id enroll") {
		t.Errorf("nobody enrolled: %s", got.stdout)
	}
	got = newRig(faceDevice(ports.FaceState{Outcome: "not-asked", Enrolled: true})).serve(t, "device face-id", `{"change":"no-match","wait":0.5}`)
	if got.str("error") != "not-found" || !strings.Contains(got.str("message"), "within 0.5 s") || !strings.HasSuffix(got.str("next"), "look") {
		t.Errorf("nobody asks: %s", got.stdout)
	}
}

func TestFaceIDRefusals(t *testing.T) {
	t.Parallel()
	for name, args := range map[string]string{
		"no word": `{}`, "another word": `{"change":"touch"}`, "a wait that is not for it": `{"change":"enroll","wait":1}`, "a wait below 0": `{"change":"match","wait":-1}`,
		"a wait over 120": `{"change":"match","wait":121}`,
	} {
		device := faceDevice(ports.FaceState{Outcome: "done"})
		if got := newRig(device).serve(t, "device face-id", args); got.flag("ok") || got.str("error") != "usage" || len(device.faces) != 0 {
			t.Errorf("%s: %s asked %q", name, got.stdout, device.faces)
		}
	}
	for outcome, device := range map[string]*fakeDevice{"failed": faceDevice(ports.FaceState{Outcome: "failed"}), "malformed": faceDevice(ports.FaceState{Outcome: "malformed"})} {
		if got := newRig(device).serve(t, "device face-id", `{"change":"enroll"}`); got.str("error") != "device-failed" || !strings.Contains(got.str("message"), outcome) {
			t.Errorf("%s: %s", outcome, got.stdout)
		}
	}
	old := faceDevice(ports.FaceState{})
	old.faceErr = &ports.ReadError{Kind: ports.ReadTimedOut}
	if got := newRig(old).serve(t, "device face-id", `{"change":"enroll"}`); got.str("error") != "unsupported" {
		t.Errorf("a host that does not answer: %s", got.stdout)
	}
	gone := faceDevice(ports.FaceState{Outcome: "done"})
	gone.exited = true
	if got := newRig(gone).serve(t, "device face-id", `{"change":"match"}`); got.flag("ok") || len(gone.faces) != 0 {
		t.Errorf("an app that ended: %s asked %q", got.stdout, gone.faces)
	}
	cut := faceDevice(ports.FaceState{Outcome: "done"})
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if failure := faceFailure(ctx, ctx.Err()); failure == nil || len(cut.faces) != 0 {
		t.Error("a call that was cut off has no failure")
	}
}
