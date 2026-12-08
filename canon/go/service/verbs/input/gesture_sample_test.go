package inputverbs_test

import (
	"bytes"
	"strings"
	"testing"

	"frostline/domain/gesture"
)

// A sample is [t_ms, x, y] or {t, x, y}, mixed freely, and either way the same plan is sent from the argument, stdin and a file.
func TestAnObjectSampleSendsWhatATupleSends(t *testing.T) {
	tuples := `[[[0,100,300],[100,100,250],[300,100,200]],[[0,200,300],[300,200,200]]]`
	mixed := `[[{"t":0,"x":100,"y":300},[100,100,250],{"y":200,"x":100,"t":300}],[[0,200,300],{"t":300,"x":200,"y":200}]]`
	want := newBox(t)
	has(t, want.run("t", "gesture", "multitouch", "--plan-json", tuples, "--no-settle"), `"ok":true,"fingers":2`)
	arg, piped, file := newBox(t), newBox(t), gestureBox(t, mixed)
	piped.piped = strings.NewReader(mixed)
	has(t, arg.run("a", "gesture", "multitouch", "--plan-json", mixed, "--no-settle"), `"ok":true,"fingers":2`)
	has(t, piped.run("s", "gesture", "multitouch", "-", "--no-settle"), `"ok":true,"fingers":2`)
	has(t, file.run("f", "gesture", "multitouch", "/tmp/mixed.json", "--no-settle"), `"ok":true,"fingers":2`)
	for name, b := range map[string]*box{"--plan-json": arg, "stdin": piped, "file": file} {
		if len(b.sent) != 1 || !bytes.Equal(b.sent[0], want.sent[0]) {
			t.Errorf("%s: %d plans, or not the tuples' plan", name, len(b.sent))
		}
	}
}

// A refused sample is named by its finger and its place in it, and the limits are the tuple's.
func TestARefusedSampleIsNamedByFingerAndSample(t *testing.T) {
	good := `[[0,1,1],[9,2,2]]`
	for finger, want := range map[string]string{
		`[[0,1,1],{"t":9,"x":2}]`:             "(sample 2 of finger 2)",
		`[[0,1,1],{"t":9,"x":2,"y":2,"z":1}]`: "(sample 2 of finger 2)",
		`[[0,1,1],{"t":9,"x":2,"x":2,"y":2}]`: "(sample 2 of finger 2)",
		`[[0,1,1],{"t":9,"x":"2","y":2}]`:     "(sample 2 of finger 2)",
		`[[0,1,1],{"t":9,"x":1e500,"y":2}]`:   "(sample 2 of finger 2)",
		`[[0,1,1],{"T":9,"x":2,"y":2}]`:       "(sample 2 of finger 2)",
		`[[0,1,1],[9,2]]`:                     "(sample 2 of finger 2)",
		`[[0,1,1],9]`:                         "(sample 2 of finger 2)",
		`[{"t":9,"x":1,"y":1},[0,2,2]]`:       "(sample 2 of finger 2)",
		`[[0,1,1]]`:                           "(finger 2)",
		`{"t":0,"x":1,"y":1}`:                 "(finger 2)",
		`[` + strings.Repeat(`{"t":0,"x":1,"y":1},`, 4096) + `[9,2,2]]`: "(sample 4097 of finger 2)",
	} {
		b := newBox(t)
		b.piped = strings.NewReader("[" + good + "," + finger + "]")
		got := b.run("r", "gesture", "multitouch", "-")
		if got.outcome.Code != 2 || len(b.sent) != 0 || !strings.Contains(got.raw, "require 1–5 fingers") || !strings.Contains(got.raw, want) {
			t.Errorf("%.40s: want %q, %d plans: %.300s", finger, want, len(b.sent), got.raw)
		}
	}
}

func TestTheGestureShapeNamesBothSampleForms(t *testing.T) {
	shape := gesture.Shape
	for _, form := range []string{"[t_ms, x, y]", `{"t": t_ms, "x": x, "y": y}`} {
		if !strings.Contains(shape, form) {
			t.Errorf("shape lacks %s: %s", form, shape)
		}
	}
}

// A sample is one value: bytes after it are refused, as json.Valid would refuse them (REVIEW-1986b N2).
func TestASampleWithTrailingBytesIsRefused(t *testing.T) {
	for _, raw := range []string{`[0,1,2] trailing`, `{"t":0,"x":1,"y":2} trailing`, `[0,1,2][3,4,5]`, `[0,1,2]]`} {
		if _, ok := gesture.ParseSample([]byte(raw)); ok {
			t.Errorf("ParseSample(%s) = ok", raw)
		}
	}
	for _, raw := range []string{`[0,1,2]`, ` {"t":0,"x":1,"y":2} `} {
		if _, ok := gesture.ParseSample([]byte(raw)); !ok {
			t.Errorf("ParseSample(%s) refused", raw)
		}
	}
}
