package observeverbs

import (
	"strings"
	"testing"
)

func TestWhatTheLockScreenIsTold(t *testing.T) {
	t.Parallel()
	device := &fakeDevice{answers: map[string]string{"playing-list": `{"status":"ok","playing":{"title":"Noon\u001b[2J","artist":"The Clocks","duration":180,"elapsed":72.9,"rate":0,"artwork":false},
		"buttons":[{"button":"forward","enabled":true,"seconds":15},{"button":"next","enabled":false}]}`}}
	got := newRig(device).serve(t, "device now-playing", `{}`)
	if !strings.Contains(got.stdout, `"duration":180,"elapsed":72.9,"rate":0,"title":"Noon\u001b[2J","artist":"The Clocks","artwork":false},"buttons":[{"seconds":15,"button":"forward","enabled":true},{"button":"next","enabled":false}]`) {
		t.Error(got.stdout)
	}
	long, at, rate := 180.0, 72.9, 0.0
	reply := newObject().set("playing", &playingInfo{Title: "Noon\x1b[2J", Artist: "The Clocks", Duration: &long, Elapsed: &at, Rate: &rate}).
		set("buttons", []playingButton{{Button: "forward", Enabled: true}, {Button: "next"}})
	if text := playingHuman(reply); strings.Contains(text, "\x1b") || !strings.HasSuffix(text, "The Clocks  1:12 of 3:00  (paused)\nbuttons: forward, next (off)") {
		t.Errorf("%q", text)
	}
	silent := newRig(&fakeDevice{answers: map[string]string{"playing-list": `{"status":"ok"}`}}).serve(t, "device now-playing", `{}`)
	if !strings.Contains(silent.stdout, `"buttons":[]`) || silent.str("hint") == "" {
		t.Error(silent.stdout)
	}
}

func TestAButtonIsPressedAndItsHandlerAnswers(t *testing.T) {
	t.Parallel()
	for answer, want := range map[string]string{
		`{"status":"ok","said":[0]}`: "success", `{"status":"ok","said":[0,100]}`: "no-such-content", `{"status":"ok","said":[200]}`: "failed", `{"status":"ok"}`: "no-answer", `{"status":"ok","said":[]}`: "no-answer",
	} {
		device := &fakeDevice{answers: map[string]string{"playing-press": answer}}
		if got := newRig(device).serve(t, "device now-playing", `{"button":"seek","to":42.5}`); got.str("said") != want {
			t.Errorf("%s: %s", answer, got.stdout)
		}
	}
	for status, want := range map[string]string{"no-target": "not-found", "disabled": "disabled", "not-linked": "not-found", "timeout": "timeout", "unknown-command": "unsupported"} {
		device := &fakeDevice{answers: map[string]string{"playing-press": `{"status":"` + status + `"}`}}
		if got := newRig(device).serve(t, "device now-playing", `{"button":"next"}`); got.str("error") != want {
			t.Errorf("%s: %s", status, got.stdout)
		}
	}
	late := newRig(&fakeDevice{answers: map[string]string{"playing-press": `{"status":"timeout"}`, "playing-list": `{"status":"timeout"}`}})
	if got := late.serve(t, "device now-playing", `{"button":"next"}`); !strings.Contains(got.str("message"), "may still reach it") {
		t.Error(got.stdout)
	}
	if got := late.serve(t, "device now-playing", `{}`); got.str("error") != "timeout" || strings.Contains(got.str("message"), "press") {
		t.Error(got.stdout)
	}
	for _, bad := range []string{`{"to":3}`, `{"button":"seek"}`, `{"button":"rate"}`, `{"button":"next","to":3}`, `{"button":"seek","to":-1}`} {
		if got := newRig(&fakeDevice{}).serve(t, "device now-playing", bad); got.str("error") != "usage" {
			t.Errorf("%s: %s", bad, got.stdout)
		}
	}
}
