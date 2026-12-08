package motion

import (
	"encoding/json"
	"io"
	"math"
	"strings"
	"testing"
)

// The curve fitter on synthetic moves: 60 Hz samples with the start between two frames, each a known timing curve, and the
// class, named curve, duration and spring parameters the fit must find. These are the cases the Python fitter's tests held
// (lab 4 L4-0196) before #2377 moved the analysis to Go; the oracle fixture in service/verbs/observe covers only real takes.

const fps = 60.0

type point struct{ t, v float64 }

// samples is v0 -> v1 along progress fn(t - tStart), sampled at fps with the start between two frames, pad seconds past the end
// (a negative pad stops the export before the move ends).
func samples(fn func(float64) float64, tStart, dur, v0, v1, pad float64) []point {
	out := []point{}
	for k := 0; ; k++ {
		t := (float64(k) + 0.37) / fps
		if t > tStart+dur+pad {
			return out
		}
		out = append(out, point{t, v0 + (v1-v0)*fn(t-tStart)})
	}
}

func jsonl(t *testing.T, lines []map[string]any) string {
	t.Helper()
	var b strings.Builder
	for _, line := range lines {
		raw, err := json.Marshal(line)
		if err != nil {
			t.Fatal(err)
		}
		b.Write(raw)
		b.WriteByte('\n')
	}
	return b.String()
}

func row(id int64, x, y, w, h, opacity float64) []any {
	return []any{id, x, y, w, h, opacity, opacity, 1, 1, 0, 0, 0, 0}
}

// boxExport is the observer's export of one view labelled Box (a UIView layer and its UILabel) whose cx follows track.
func boxExport(t *testing.T, track []point) *Export {
	t.Helper()
	lines := []map[string]any{
		{"k": "meta", "v": 1, "seg": 1, "screen": []int{402, 874}},
		{"k": "L", "id": 1, "p": 0, "c": "UIWindowLayer", "v": "UIWindow"},
		{"k": "L", "id": 2, "p": 1, "c": "CALayer", "v": "UIView", "ax": "Box"},
		{"k": "L", "id": 102, "p": 2, "c": "_UILabelLayer", "v": "UILabel", "ax": "Box"},
	}
	prev := math.NaN()
	for n, p := range track {
		ch := []any{}
		if n == 0 {
			ch = append(ch, row(1, 0, 0, 402, 874, 1))
		}
		if p.v != prev {
			ch = append(ch, row(2, p.v-40, 100, 80, 60, 1), row(102, p.v-36, 118, 76, 24, 1))
			prev = p.v
		}
		lines = append(lines, map[string]any{"k": "F", "n": n + 1, "t": 1000 + p.t, "m": 1000 + p.t, "ch": ch})
	}
	return load(t, jsonl(t, lines))
}

func load(t *testing.T, text string) *Export {
	t.Helper()
	mo, err := Load(&Source{Files: []io.Reader{strings.NewReader(text)}}, "test")
	if err != nil {
		t.Fatal(err)
	}
	return mo
}

// moves is Analyze of the label's channels as JSON objects.
func moves(t *testing.T, mo *Export, label string, channels []string) []map[string]any {
	t.Helper()
	id, err := mo.Resolve(label)
	if err != nil {
		t.Fatal(err)
	}
	got, err := mo.Analyze(id, channels)
	if err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(got)
	if err != nil {
		t.Fatal(err)
	}
	var out []map[string]any
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func number(t *testing.T, m map[string]any, path ...string) float64 {
	t.Helper()
	var v any = m
	for _, key := range path {
		obj, ok := v.(map[string]any)
		if !ok {
			t.Fatalf("%v: no object at %q in %v", path, key, m)
		}
		v = obj[key]
	}
	f, ok := v.(float64)
	if !ok {
		t.Fatalf("%v: %v is not a number in %v", path, v, m)
	}
	return f
}

func near(t *testing.T, what string, got, want, delta float64) {
	t.Helper()
	if math.Abs(got-want) > delta {
		t.Errorf("%s = %v, want %v ± %v", what, got, want, delta)
	}
}

// fitOne fits the one cx move of a box that moves 60 -> 340 along fn, starting 0.2 s in, and checks its start.
func fitOne(t *testing.T, fn func(float64) float64, dur float64) map[string]any {
	t.Helper()
	track := samples(fn, 0.2, dur, 60, 340, 0.3)
	got := moves(t, boxExport(t, track), "Box", []string{"cx"})
	if len(got) != 1 {
		t.Fatalf("want one move, got %v", got)
	}
	near(t, "start_s", number(t, got[0], "start_s"), 0.2-track[0].t, 1/fps)
	return got[0]
}

func linear(dur float64) func(float64) float64 {
	return func(t float64) float64 { return clamp01(t / dur) }
}

func curve(dur, x1, y1, x2, y2 float64) func(float64) float64 {
	return func(t float64) float64 { return bezier(clamp01(t/dur), x1, y1, x2, y2) }
}

func TestFitLinear(t *testing.T) {
	m := fitOne(t, linear(0.6), 0.6)
	if m["class"] != "linear" {
		t.Errorf("class %v", m["class"])
	}
	near(t, "duration_s", number(t, m, "duration_s"), 0.6, 0.5/fps)
}

func TestFitNamedBeziers(t *testing.T) {
	for _, c := range []struct {
		name                string
		dur, x1, y1, x2, y2 float64
	}{
		{"ease-in-out", 0.8, 0.42, 0, 0.58, 1},
		{"ease-in", 0.4, 0.42, 0, 1, 1},
		{"ease-out", 0.5, 0, 0, 0.58, 1},
		{"ease (iOS default)", 0.35, 0.25, 0.1, 0.25, 1},
	} {
		t.Run(c.name, func(t *testing.T) {
			m := fitOne(t, curve(c.dur, c.x1, c.y1, c.x2, c.y2), c.dur)
			if m["class"] != "cubic-bezier" || m["curve"] != c.name {
				t.Errorf("class %v curve %v", m["class"], m["curve"])
			}
			near(t, "duration_s", number(t, m, "duration_s"), c.dur, 0.5/fps)
		})
	}
}

func TestFitCustomBezier(t *testing.T) {
	m := fitOne(t, curve(0.5, 0.2, 0.9, 0.1, 1.0), 0.5)
	if m["class"] != "cubic-bezier" || m["curve"] != "custom" {
		t.Fatalf("class %v curve %v", m["class"], m["curve"])
	}
	cp, ok := m["cubic_bezier"].([]any)
	if !ok || len(cp) != 4 {
		t.Fatalf("cubic_bezier %v", m["cubic_bezier"])
	}
	for i, want := range []float64{0.2, 0.9, 0.1, 1.0} {
		got, _ := cp[i].(float64)
		near(t, "cubic_bezier", got, want, 0.08)
	}
}

// CASpringAnimation mass 1, stiffness 100, damping 10: omega 10, damping ratio 0.5.
func TestFitUnderdampedSpring(t *testing.T) {
	m := fitOne(t, func(t float64) float64 { return spring(t, 10, 0.5) }, 1.5)
	if m["class"] != "spring" {
		t.Fatalf("class %v", m["class"])
	}
	near(t, "damping_ratio", number(t, m, "spring", "damping_ratio"), 0.5, 0.01)
	near(t, "stiffness", number(t, m, "spring", "stiffness"), 100, 2)
	near(t, "overshoot_pct", number(t, m, "overshoot_pct"), 16.3, 1.0)
	near(t, "overshoot_pct_model", number(t, m, "spring", "overshoot_pct_model"), 16.3, 0.5)
}

// iOS 17 springDuration 0.5 bounce 0.3: response 0.5 s, damping ratio 0.7.
func TestFitBounceSpring(t *testing.T) {
	m := fitOne(t, func(t float64) float64 { return spring(t, 2*math.Pi/0.5, 0.7) }, 1.0)
	if m["class"] != "spring" {
		t.Fatalf("class %v", m["class"])
	}
	near(t, "response_s", number(t, m, "spring", "response_s"), 0.5, 0.01)
	near(t, "bounce", number(t, m, "spring", "bounce"), 0.3, 0.02)
	near(t, "overshoot_pct", number(t, m, "overshoot_pct"), 4.6, 1.0)
}

func TestFitCriticallyDampedSpringIsNotALine(t *testing.T) {
	m := fitOne(t, func(t float64) float64 { return spring(t, 12, 1) }, 1.0)
	if m["class"] != "spring" && m["class"] != "cubic-bezier" {
		t.Errorf("class %v", m["class"])
	}
	if r := number(t, m, "residual_rms"); r >= 0.01 {
		t.Errorf("residual_rms %v", r)
	}
}

func TestFitMoveCutByTheEndIsTruncated(t *testing.T) {
	got := moves(t, boxExport(t, samples(linear(0.6), 0.2, 0.6, 60, 340, -0.3)), "Box", []string{"cx"})
	if len(got) == 0 || got[0]["truncated"] != true {
		t.Fatalf("want a truncated move, got %v", got)
	}
}

func TestFitOpacityFade(t *testing.T) {
	lines := []map[string]any{{"k": "L", "id": 2, "p": 0, "c": "CALayer", "v": "UIView", "ax": "Fade"}}
	for n, p := range samples(curve(0.5, 0, 0, 0.58, 1), 0.1, 0.5, 1.0, 0.2, 0.3) {
		lines = append(lines, map[string]any{"k": "F", "n": n + 1, "t": p.t, "ch": []any{row(2, 0, 0, 10, 10, p.v)}})
	}
	got := moves(t, load(t, jsonl(t, lines)), "fade", nil)
	if len(got) != 1 || got[0]["channel"] != "opacity" || got[0]["curve"] != "ease-out" {
		t.Fatalf("want one ease-out opacity move, got %v", got)
	}
	near(t, "duration_s", number(t, got[0], "duration_s"), 0.5, 0.5/fps)
}

// The main thread sleeps about 100 ms: 6 ticks lost, one 116.7 ms gap.
func TestStutterFindsTheLostTicks(t *testing.T) {
	ts := []float64{}
	for k := range 120 {
		switch {
		case k < 50:
			ts = append(ts, float64(k)/60)
		case k >= 56:
			ts = append(ts, float64(k)/60+0.1)
		}
	}
	lines := []map[string]any{}
	for n, v := range ts {
		lines = append(lines, map[string]any{"k": "F", "n": n + 1, "t": v, "ch": []any{}})
	}
	out, err := load(t, jsonl(t, lines)).Stutter(0, false, 0)
	if err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(out)
	if err != nil {
		t.Fatal(err)
	}
	var r struct {
		Hitches []struct {
			GapMs  float64 `json:"gap_ms"`
			Missed int64   `json:"missed"`
		} `json:"hitches"`
		PeriodMs float64 `json:"period_ms"`
	}
	if err := json.Unmarshal(raw, &r); err != nil {
		t.Fatal(err)
	}
	gap := ts[50] - ts[49]
	if len(r.Hitches) != 1 || r.Hitches[0].Missed != int64(math.Round(gap*60))-1 {
		t.Fatalf("hitches %+v", r.Hitches)
	}
	near(t, "gap_ms", r.Hitches[0].GapMs, 1000*gap, 0.01)
	near(t, "period_ms", r.PeriodMs, 16.667, 0.01)
}

// nameBezier names a curve only within 0.03 of a standard one: a fit 0.02 off ease-in-out keeps the name, 0.05 off is custom.
func TestNameBezierThreshold(t *testing.T) {
	if name, dist := nameBezier([4]float64{0.42, 0, 0.58, 1}); name != "ease-in-out" || dist != 0 {
		t.Errorf("exact: %q %v", name, dist)
	}
	for _, c := range []struct {
		want string
		y1   float64
	}{{"ease-in-out", 0.04}, {"", 0.1}} {
		name, dist := nameBezier([4]float64{0.42, c.y1, 0.58, 1})
		if name != c.want {
			t.Errorf("y1 %v: %q at distance %v, want %q", c.y1, name, dist, c.want)
		}
	}
}

// A spring that overshoots by under 2% (damping ratio 0.8) is still a spring, not an ease.
func TestFitLightlyDampedSpring(t *testing.T) {
	m := fitOne(t, func(t float64) float64 { return spring(t, 12, 0.8) }, 1.0)
	if m["class"] != "spring" {
		t.Errorf("class %v", m["class"])
	}
	near(t, "damping_ratio", number(t, m, "spring", "damping_ratio"), 0.8, 0.02)
}

// One frame lost (a 2-period gap) is a hitch: the threshold is 1.5 periods.
func TestStutterOneLostTick(t *testing.T) {
	lines := []map[string]any{}
	for n, k := range []int{0, 1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12} {
		lines = append(lines, map[string]any{"k": "F", "n": n + 1, "t": float64(k) / 60, "ch": []any{}})
	}
	out, err := load(t, jsonl(t, lines)).Stutter(0, false, 0)
	if err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(out)
	if err != nil {
		t.Fatal(err)
	}
	var r struct {
		Hitches []struct {
			Missed int64 `json:"missed"`
		} `json:"hitches"`
	}
	if err := json.Unmarshal(raw, &r); err != nil {
		t.Fatal(err)
	}
	if len(r.Hitches) != 1 || r.Hitches[0].Missed != 1 {
		t.Fatalf("hitches %+v", r.Hitches)
	}
}
