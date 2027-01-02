package observeverbs

import (
	"slices"
	"strings"
	"testing"

	"frostline/ports"
)

const remembered = `{"status":"ok","program":"Demo","blocks":9,"bytes":2500000,"weak":true,"stood_ms":80,"classes":{"1":["Demo.Page","Demo",true,[["me",16]]]},
"held":[[1,2,64]],"lost":[[32,1,0,"",true]],"holds":[[0,0,16,0]],"rounds":{"1":[1,2,3]},"who":{"1":[[[[1,16,32]],["global","",0,"UIKitCore"]]]}}`

func looksAtMemory(status string) *fakeDevice {
	device := &fakeDevice{answers: map[string]string{"memory-look": remembered, "memory-note": `{"status":"ok"}`, "memory-end": `{"status":"ok"}`,
		"memory-warn": `{"status":"ok","bytes":9000000,"left":2500000}`}}
	if status != "" {
		for verb := range device.answers {
			device.answers[verb] = `{"status":"` + status + `"}`
		}
	}
	return device
}

func TestMemoryAsksTheAppAndKeepsNothingOfIt(t *testing.T) {
	t.Parallel()
	for args, asked := range map[string][]string{
		`{}`:                          {"memory-look "},
		`{"change":"start"}`:          {"memory-note ", "memory-look "},
		`{"change":"stop"}`:           {`memory-look {"rounds":true}`, "memory-end "},
		`{"change":"warn"}`:           {"memory-warn ", `memory-look {"aside":true}`},
		`{"who":["Page","Demo.Row"]}`: {`memory-look {"who":["Page","Demo.Row"]}`},
	} {
		device := looksAtMemory("")
		got := newRig(device).serve(t, "device memory", args)
		if !got.flag("ok") || !slices.Equal(device.asked, asked) || device.kept != 0 || !strings.Contains(got.stdout, `"ring":["Page.me"]`) {
			t.Errorf("%s: asked %q, %d answers stay in the device's folder: %s", args, device.asked, device.kept, got.stdout)
		}
		if strings.Contains(got.stdout, `"given_back":6500000`) != strings.Contains(args, "warn") {
			t.Errorf("%s: %s", args, got.stdout)
		}
		if strings.Contains(got.stdout, "holders") != strings.Contains(args, "who") {
			t.Errorf("%s: %s", args, got.stdout)
		}
	}
}

func TestMemoryRefusals(t *testing.T) {
	t.Parallel()
	for _, args := range []string{`{"change":"begin"}`, `{"change":"start","who":["A"]}`, `{"who":["1","2","3","4","5","6","7","8","9"]}`} {
		device := looksAtMemory("")
		if got := newRig(device).serve(t, "device memory", args); got.str("error") != "usage" || len(device.asked) != 0 {
			t.Errorf("%s: %s asked %q", args, got.stdout, device.asked)
		}
	}
	for status, want := range map[string]string{"too-long": "timeout", "not-running": "not-found", "no-memory": "device-failed", "unsupported": "unsupported"} {
		if got := newRig(looksAtMemory(status)).serve(t, "device memory", `{}`); got.str("error") != want {
			t.Errorf("%s: %s", status, got.stdout)
		}
	}
	none := looksAtMemory("not-running")
	if got := newRig(none).serve(t, "device memory", `{"change":"stop"}`); got.str("error") != "not-found" || !slices.Equal(none.asked, []string{`memory-look {"rounds":true}`}) {
		t.Errorf("stop without a start: %s asked %q", got.stdout, none.asked)
	}
	tested, gone := looksAtMemory(""), looksAtMemory("")
	tested.session, gone.exited = ports.URLSession{UnderTest: true}, true
	for name, device := range map[string]*fakeDevice{"a UI test's device": tested, "an app that ended": gone} {
		if got := newRig(device).serve(t, "device memory", `{}`); got.flag("ok") || len(device.asked) != 0 {
			t.Errorf("%s: %s asked %q", name, got.stdout, device.asked)
		}
	}
}

func TestMemoryInWords(t *testing.T) {
	t.Parallel()
	got := newRig(looksAtMemory("")).serveHuman(t, "device memory", `{"change":"stop","who":["Page"]}`)
	for _, want := range []string{"2.5 MB in 9 blocks (the app stood still for 80 ms)", "LOST 1 × Page, 32 bytes", "they hold each other: Page.me → …", "STAYS BEHIND Page: 1 → 2 → 3",
		"1 × Page held by\n      Page.me\n      a global of UIKitCore"} {
		if !strings.Contains(got, want) {
			t.Errorf("%q is not in\n%s", want, got)
		}
	}
}
