package inputverbs_test

import (
	"bytes"
	"encoding/binary"
	"strings"
	"testing"

	"frostline/domain/gesture"
)

// An inline plan is the file's plan: the same bytes sent, from --plan-json and from stdin, with no file handed over.
func TestAnInlinePlanSendsWhatTheFileSends(t *testing.T) {
	file := gestureBox(t, pinch)
	file.run("f", "gesture", "multitouch", "/tmp/pinch.json", "--no-settle")
	arg := newBox(t)
	got := arg.run("a", "gesture", "multitouch", "--plan-json", pinch, "--no-settle")
	has(t, got, `"ok":true,"fingers":2,"duration_ms":360.0`)
	piped := newBox(t)
	piped.piped = strings.NewReader(pinch)
	has(t, piped.run("s", "gesture", "multitouch", "-", "--no-settle"), `"ok":true,"fingers":2`)
	for name, b := range map[string]*box{"--plan-json": arg, "stdin": piped} {
		if len(b.sent) != 1 || !bytes.Equal(b.sent[0], file.sent[0]) {
			t.Fatalf("%s: %d plans, or not the file's", name, len(b.sent))
		}
	}
}

func TestAnInlinePlanIsRefusedAsTheFileIs(t *testing.T) {
	six := `[` + strings.Repeat(`[[0,1,1],[1,2,2]],`, 5) + `[[0,1,1],[1,2,2]]]`
	huge := `[` + strings.Repeat(" ", 16<<20) + `[[0,1,1],[1,2,2]]]`
	for _, c := range []struct{ body, want string }{
		{six, "gesture multitouch: require 1–5 fingers"},
		{"not json", "gesture multitouch: require 1–5 fingers"},
		{huge, "input exceeds its size limit"},
	} {
		piped := newBox(t)
		piped.piped = strings.NewReader(c.body)
		runs := map[*box][]string{piped: {"gesture", "multitouch", "-"}, newBox(t): {"gesture", "multitouch", "--plan-json", c.body}}
		for b, argv := range runs {
			got := b.run("r", argv...)
			if got.outcome.Code != 2 || len(b.sent) != 0 || !strings.Contains(got.raw, c.want) {
				t.Errorf("%v %.20s: %d plans, %s", argv[:3], c.body, len(b.sent), got.raw)
			}
		}
	}
}

func TestAPlanComesFromOnePlaceAndOptionsBelongToTheirKind(t *testing.T) {
	for want, argv := range map[string][]string{
		"takes PATHS.json, - (stdin) or --plan-json JSON": {"gesture", "multitouch", "/tmp/a.json", "--plan-json", pinch},
		"--plan-json goes with gesture multitouch":        {"gesture", "rotate", "200", "400", "90", "--plan-json", pinch},
		"--distance goes with gesture rotate":             {"gesture", "drag", "1", "2", "3", "4", "--distance", "9"},
		"gesture rotate takes X Y DEGREES":                {"gesture", "rotate", "200", "400"},
		"DEGREES not 0":                                   {"gesture", "rotate", "200", "400", "0"},
		"--fingers is 2 or 3":                             {"swipe", "200", "600", "200", "300", "--fingers", "4"},
		"a drag after a hold has one finger":              {"swipe", "200", "600", "200", "300", "--fingers", "2", "--hold-ms", "500"},
	} {
		b := newBox(t)
		got := b.run("r", argv...)
		if got.outcome.Code != 2 || b.opened != 0 || !strings.Contains(got.raw, want) {
			t.Errorf("%v: opened %d, want %q: %s", argv, b.opened, want, got.raw)
		}
	}
}

func TestRotateAndMultiFingerSwipesRefuseAFingerOffTheScreen(t *testing.T) {
	for want, argv := range map[string][]string{
		"a finger would leave the 402x874 screen":    {"gesture", "rotate", "20", "400", "90"},
		"a finger would go down outside the 402x874": {"swipe", "10", "600", "10", "300", "--fingers", "3"},
	} {
		b := newBox(t)
		got := b.run("r", argv...)
		if got.outcome.Code != 2 || len(b.sent) != 0 || !strings.Contains(got.raw, want) {
			t.Errorf("%v: %d plans, want %q: %s", argv, len(b.sent), want, got.raw)
		}
	}
}

func TestRotateSendsTwoFingersTurningClockwise(t *testing.T) {
	b := newBox(t)
	got := b.run("r", "gesture", "rotate", "200", "400", "90", "--distance", "100", "--ms", "320", "--no-settle")
	has(t, got, `"ok":true,"center":[200.0,400.0],"degrees":90.0,"distance":100.0,"duration_ms":320`)
	want, err := gesture.FitPaths(gesture.RotatePaths(200, 400, 90, 100, 320), 402, 874)
	if err != nil || len(b.sent) != 1 || !bytes.Equal(b.sent[0], gesture.Encode(want)) {
		t.Fatalf("%v: %d plans, or not the planner's", err, len(b.sent))
	}
}

func TestAMultiFingerSwipePutsItsFingersDownTogether(t *testing.T) {
	b := newBox(t)
	got := b.run("r", "swipe", "200", "600", "200", "300", "--fingers", "3", "--no-settle")
	has(t, got, `"ok":true,"from":[200.0,600.0],"to":[200.0,300.0],"duration_ms":300,"ease":"linear","kick":null,"fingers":3`)
	if len(b.sent) != 1 || len(b.sent[0]) < 4*gesture.StepSize {
		t.Fatalf("%d plans", len(b.sent))
	}
	// A step is kind, delay, x, y, arg, phase in 32 bytes. The first one opens a frame; its fingers follow it.
	word := func(step, offset int) uint32 {
		return binary.LittleEndian.Uint32(b.sent[0][step*gesture.StepSize+offset:])
	}
	if kind, fingers := gesture.Kind(word(0, 0)), word(0, 24); kind != gesture.TouchFrame || fingers != 3 {
		t.Fatalf("first step: kind %d with %d fingers, want a touch frame with 3", kind, fingers)
	}
	for i := range 3 {
		kind, slot, phase := gesture.Kind(word(1+i, 0)), word(1+i, 24), word(1+i, 28)
		if kind != gesture.Finger || slot != uint32(i) || phase != 0 { //nolint:gosec // i < 3
			t.Fatalf("finger %d of the first frame: kind %d, slot %d, phase %d, want it going down", i, kind, slot, phase)
		}
	}
}
