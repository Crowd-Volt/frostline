package observeverbs

import (
	"strings"
	"testing"
)

func TestWhatWouldHaveBeenFelt(t *testing.T) {
	t.Parallel()
	device := &fakeDevice{answers: map[string]string{"haptics-list": `{"status":"ok","began":false,"count":5,"felt":[{"kind":"impact","style":"rigid","intensity":0.5,"ago_ms":900},
		{"kind":"notification","style":"success","ago_ms":212.4},{"kind":"vibration","ago_ms":-1},{"kind":"\u001b[2J","ago_ms":1},{"kind":"impact","style":"evil\n","ago_ms":1}]}`}}
	got := newRig(device).serve(t, "device haptics", `{}`)
	if !got.flag("ok") || !strings.Contains(got.stdout, `"count":5,"felt":[{"intensity":0.5,"kind":"impact","style":"rigid","ago_ms":900},{"kind":"notification","style":"success","ago_ms":212},{"kind":"vibration","ago_ms":0}]`) {
		t.Error(got.stdout)
	}
	half, full := .5, 1.0
	reply := newObject().set("count", 9).set("felt", []feltOne{{Kind: "impact", Style: "rigid", Intensity: &half, AgoMS: 900}, {Kind: "impact", Style: "heavy", Intensity: &full, AgoMS: 3}, {Kind: "selection", AgoMS: 1}})
	if text := hapticsHuman(reply); text != "(6 older ones are not kept)\nimpact rigid at 50 %, 900 ms ago\nimpact heavy, 3 ms ago\nselection, 1 ms ago" {
		t.Errorf("in words: %q", text)
	}
	if text := hapticsHuman(newObject().set("count", 0)); !strings.HasPrefix(text, "nothing to feel") {
		t.Error(text)
	}
}

func TestTheFirstQuestionAboutHapticsSaysSo(t *testing.T) {
	t.Parallel()
	for answer, want := range map[string]string{
		`{"status":"ok","began":true,"count":0,"felt":[]}`: "", `{"status":"timeout"}`: "timeout", `{"status":"unknown-command"}`: "unsupported", `[]`: "device-failed",
	} {
		got := newRig(&fakeDevice{answers: map[string]string{"haptics-list": answer}}).serve(t, "device haptics", `{}`)
		if want == "" && (!got.flag("began") || !strings.Contains(got.str("hint"), "ask again") || !strings.Contains(got.stdout, `"felt":[]`)) || got.str("error") != want {
			t.Errorf("%s: %s", answer, got.stdout)
		}
	}
}
