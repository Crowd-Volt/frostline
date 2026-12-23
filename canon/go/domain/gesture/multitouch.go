package gesture

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"math"
	"slices"
	"strings"
)

// The planners of `multitouch`: the injector steps Python's plan_multitouch, plan_multitouch_fit and plan_xctest_paths write.

const (
	// MaxFingers is how many fingers one gesture has.
	MaxFingers = 5
	// minFrameMS is the shortest frame period a gesture is resampled to.
	minFrameMS = 4
	// DefaultFrameMS is the frame period of a gesture that is drawn from a formula, not from samples of its own.
	DefaultFrameMS = 16
	// touchFrameMS is a phone's time between two touches of a finger that is down: sixty a second.
	touchFrameMS = 1000.0 / 60
	// XCTestHz is the touch-scan rate XCTest's pointer paths are played at.
	XCTestHz = 60.0
)

// xctestCurve is Recap's touch curve, cubic-bezier(0.2621, 0.1795, 0.7583, 0.8902).
var xctestCurve = bezierCurve([4]float64{0.2621, 0.1795, 0.7583, 0.8902})

func fingerChecks(paths [][]Sample) error {
	if len(paths) == 0 || len(paths) > MaxFingers {
		return usagef("multitouch: 1..5 fingers")
	}
	first, last := math.Inf(1), math.Inf(-1)
	for _, f := range paths {
		if len(f) < 2 {
			return usagef("multitouch: each finger needs >= 2 samples in time order")
		}
		for i := range len(f) - 1 {
			if f[i+1].TMS < f[i].TMS {
				return usagef("multitouch: each finger needs >= 2 samples in time order")
			}
		}
		first, last = min(first, f[0].TMS), max(last, f[len(f)-1].TMS)
	}
	if !(last-first <= maxTimeMS) { // a plan is laid out touch by touch before its length is known: this bounds its memory
		return usagef("multitouch: a gesture lasts at most %d s", maxTimeMS/1000)
	}
	return nil
}

func clamp(x, y, width, height float64) (float64, float64) {
	return min(max(x, 0.0), width-0.5), min(max(y, 0.0), height-0.5)
}

// PlanFingers is fingers' paths as touch frames every frameMS from the first down to the last up: positions interpolated
// linearly, every finger in contact in every frame (moved or stationary), as a device reports it. Frames in which every finger
// rests merge into the frame before, but for one keep-alive frame every holdFrameMS.
func PlanFingers(paths [][]Sample, frameMS int64, width, height float64) ([]Step, error) {
	if err := fingerChecks(paths); err != nil {
		return nil, err
	}
	return planFingers(paths, frameMS, width, height), nil
}

func planFingers(paths [][]Sample, frameMS int64, width, height float64) []Step {
	t0, t1 := math.Inf(1), math.Inf(-1)
	for _, f := range paths {
		t0, t1 = min(t0, f[0].TMS), max(t1, f[len(f)-1].TMS)
	}
	var ticks []float64
	for k := range int64(math.Floor((t1-t0)/float64(frameMS))) + 1 {
		ticks = append(ticks, t0+float64(k*frameMS))
	}
	for _, f := range paths {
		ticks = append(ticks, f[0].TMS, f[len(f)-1].TMS)
	}
	slices.Sort(ticks)
	ticks = slices.Compact(ticks)
	moments := make([]moment, len(ticks))
	for i, t := range ticks {
		moments[i] = moment{t: t, lift: true}
		if i+1 < len(ticks) {
			moments[i].delay = int64(math.RoundToEven(ticks[i+1] - t))
		}
	}
	return playFingers(paths, moments, width, height)
}

// moment is one instant of a plan: when it is, how long until the next, and whether a finger that ends here lifts (false: it
// makes its last move, and lifts in the next moment, at the same time).
type moment struct {
	t     float64
	delay int64
	lift  bool
}

// sampleMoments are the instants of fingers that bring their own samples: every sample at its own time, and a stretch without
// one filled with a touch every sixtieth of a second. Samples closer than minFrameMS to the one before are left out, but for a
// finger's first and last. Delays are rounded on the whole schedule, so a long gesture does not drift.
func sampleMoments(paths [][]Sample) []moment {
	ends := map[float64]bool{}
	var times []float64
	for _, f := range paths {
		for _, s := range f {
			times = append(times, s.TMS)
		}
		ends[f[0].TMS], ends[f[len(f)-1].TMS] = true, true
	}
	slices.Sort(times)
	times = slices.Compact(times)
	var out []moment
	for _, t := range times {
		if len(out) != 0 {
			before := out[len(out)-1].t
			gap := t - before
			if gap < minFrameMS && !ends[t] {
				continue
			}
			for n, k := math.Round(gap/touchFrameMS), 1.0; k < n; k++ {
				out = append(out, moment{t: before + gap*k/n, lift: true})
			}
		}
		if slices.ContainsFunc(paths, func(f []Sample) bool { return len(f) > 2 && f[len(f)-1].TMS == t && f[len(f)-2].TMS == t }) {
			out = append(out, moment{t: t})
		}
		out = append(out, moment{t: t, lift: true})
	}
	if len(out) == 0 { // no samples, no moments: nothing to delay
		return nil
	}
	since := func(m moment) int64 { return int64(math.RoundToEven(m.t - out[0].t)) }
	for i := range len(out) - 1 {
		out[i].delay = since(out[i+1]) - since(out[i])
	}
	return out
}

// FitSamples is the plan of fingers that bring their own samples, as a recording of a person or of another phone does: the app
// gets them when the finger made them, not on a grid of our own. A cut onto another grid changes the speed a finger has when it
// lifts, and so how far a list flies. A gesture with too many samples for one plan falls back to FitFingers; its frame period is
// returned then, zero otherwise.
func FitSamples(paths [][]Sample, width, height float64) ([]Step, int64, error) {
	if err := fingerChecks(paths); err != nil {
		return nil, 0, err
	}
	if out := playFingers(paths, sampleMoments(paths), width, height); len(out) <= MaxSteps {
		return out, 0, nil
	}
	return FitFingers(paths, DefaultFrameMS, width, height)
}

func playFingers(paths [][]Sample, moments []moment, width, height float64) []Step {
	type place struct {
		x, y   float64
		lifted bool
	}
	last := map[int]place{}
	var out []Step
	held, heldSince := false, 0.0
	frameAt := -1
	for _, now := range moments {
		t := now.t
		var fingers []Step
		allStay := true
		for slot, f := range paths {
			if t < f[0].TMS || t > f[len(f)-1].TMS {
				continue
			}
			if p, seen := last[slot]; seen && p.lifted {
				continue
			}
			x, y := at(f, t)
			phase := uint32(phaseDown)
			if p, seen := last[slot]; seen {
				switch {
				case t >= f[len(f)-1].TMS && now.lift:
					phase = phaseUp
				case x != p.x || y != p.y:
					phase = phaseMove
				default:
					phase = phaseStay
				}
			}
			last[slot] = place{x: x, y: y, lifted: phase == phaseUp}
			allStay = allStay && phase == phaseStay
			cx, cy := clamp(x, y, width, height)
			fingers = append(fingers, Step{Kind: Finger, X: cx, Y: cy, Arg: uint32(slot), Reserved: phase}) //nolint:gosec // at most 5
		}
		if len(fingers) == 0 {
			continue
		}
		delay := now.delay
		if allStay && len(out) != 0 && held && t-heldSince < holdFrameMS {
			out[frameAt].Delay += ms(delay)
			continue
		}
		held = allStay
		if allStay {
			heldSince = t
		}
		frameAt = len(out)
		out = append(out, Step{Kind: TouchFrame, Delay: ms(delay), Arg: uint32(len(fingers))}) //nolint:gosec // at most 5
		out = append(out, fingers...)
	}
	return out
}

// FitFingers is PlanFingers within the injector's step limit: stationary stretches are merged (a hold of any length fits), and a
// gesture that still moves too long for its frame period is resampled at a coarser one, which is returned.
func FitFingers(paths [][]Sample, frameMS int64, width, height float64) ([]Step, int64, error) {
	if err := fingerChecks(paths); err != nil {
		return nil, 0, err
	}
	frame := max(minFrameMS, frameMS)
	for range 12 {
		out := planFingers(paths, frame, width, height)
		if len(out) <= MaxSteps {
			return out, frame, nil
		}
		frame = int64(math.Ceil(float64(frame) * float64(len(out)) / float64(MaxSteps-16)))
	}
	return nil, 0, usagef("multitouch: the gesture needs more than %d injector steps even at frame_ms %d; split it", MaxSteps, frame)
}

type contact struct {
	slot  int
	x, y  float64
	phase uint32
}

type pointerFrame struct {
	fingers []contact
	t       float64
}

// pointerFrames is XCTest's own pointer-path playback (testmanagerd and Recap, measured on runtime 23F77): a path of exactly down,
// move, up is ONE move from the down point to the lift point over the whole time; any other path is played state by state, at
// every distinct offset each finger in contact moving from its previous position to the new one over the time between the
// offsets, one sample per touch-scan interval eased by Recap's touch curve and then the destination. Every sample is a move event,
// also when the finger has not moved.
func pointerFrames(paths [][]Sample, hz float64) []pointerFrame {
	interval := 1000.0 / hz
	if !slices.ContainsFunc(paths, func(f []Sample) bool { return len(f) != 3 }) {
		short := make([][]Sample, len(paths))
		for i, f := range paths {
			short[i] = []Sample{f[0], f[2]}
		}
		paths = short
	}
	var offsets []float64
	for _, f := range paths {
		for _, s := range f {
			offsets = append(offsets, s.TMS)
		}
	}
	slices.Sort(offsets)
	offsets = slices.Compact(offsets)
	var frames []pointerFrame
	cur := map[int][2]float64{}
	now := offsets[0]
	sortedCur := func() []int {
		slots := make([]int, 0, len(cur))
		for slot := range cur {
			slots = append(slots, slot)
		}
		slices.Sort(slots)
		return slots
	}
	for k, t := range offsets {
		var downs, ups []int
		for i, f := range paths {
			if f[0].TMS == t {
				downs = append(downs, i)
			}
			if _, in := cur[i]; in && f[len(f)-1].TMS == t {
				ups = append(ups, i)
			}
		}
		movers := map[int][2]float64{}
		for i, f := range paths {
			if _, in := cur[i]; in {
				x, y := at(f, t)
				movers[i] = [2]float64{x, y}
			}
		}
		if len(movers) != 0 && k != 0 {
			d := t - offsets[k-1]
			start := maps(cur)
			n := 1
			for d > interval && float64(n)*interval <= d-interval+1e-6 {
				e := xctestCurve(float64(n) * interval / d)
				var fs []contact
				for _, i := range sortedCur() {
					x, y := cur[i][0], cur[i][1]
					if to, moving := movers[i]; moving {
						x, y = start[i][0]+(to[0]-start[i][0])*e, start[i][1]+(to[1]-start[i][1])*e
					}
					fs = append(fs, contact{i, x, y, phaseMove})
					cur[i] = [2]float64{x, y}
				}
				frames = append(frames, pointerFrame{t: now + float64(n)*interval, fingers: fs})
				n++
			}
			if d > interval {
				now += float64(n) * interval
			}
			var fs []contact
			for _, i := range sortedCur() {
				if slices.Contains(ups, i) {
					continue
				}
				p := cur[i]
				if to, moving := movers[i]; moving {
					p = to
				}
				fs = append(fs, contact{i, p[0], p[1], phaseMove})
				cur[i] = p
			}
			if len(fs) != 0 {
				frames = append(frames, pointerFrame{t: now, fingers: fs})
			}
		}
		if len(downs) != 0 || len(ups) != 0 {
			var fs []contact
			for _, i := range sortedCur() {
				if !slices.Contains(ups, i) {
					fs = append(fs, contact{i, cur[i][0], cur[i][1], phaseStay})
				}
			}
			for _, i := range ups {
				p := cur[i]
				if to, moving := movers[i]; moving {
					p = to
				}
				fs = append(fs, contact{i, p[0], p[1], phaseUp})
				delete(cur, i)
			}
			for _, i := range downs {
				cur[i] = [2]float64{paths[i][0].X, paths[i][0].Y}
				fs = append(fs, contact{i, cur[i][0], cur[i][1], phaseDown})
			}
			slices.SortFunc(fs, func(a, b contact) int { return a.slot - b.slot })
			frames = append(frames, pointerFrame{t: now, fingers: fs})
		}
	}
	return frames
}

func maps(from map[int][2]float64) map[int][2]float64 {
	out := make(map[int][2]float64, len(from))
	for k, v := range from {
		out[k] = v
	}
	return out
}

// PlanXCTest is the paths as XCTest plays them, as an injector plan (frame delays rounded on the absolute schedule).
func PlanXCTest(paths [][]Sample, width, height float64) ([]Step, error) {
	if err := fingerChecks(paths); err != nil {
		return nil, err
	}
	frames := pointerFrames(paths, XCTestHz)
	if len(frames) == 0 {
		return nil, usagef("multitouch: no finger goes down")
	}
	first := frames[0].t
	var out []Step
	for j, f := range frames {
		delay := int64(0)
		if j+1 < len(frames) {
			delay = int64(math.RoundToEven(frames[j+1].t-first)) - int64(math.RoundToEven(f.t-first))
		}
		out = append(out, Step{Kind: TouchFrame, Delay: ms(max(0, delay)), Arg: uint32(len(f.fingers))}) //nolint:gosec // at most 5
		for _, c := range f.fingers {
			x, y := clamp(c.x, c.y, width, height)
			out = append(out, Step{Kind: Finger, X: x, Y: y, Arg: uint32(c.slot), Reserved: c.phase}) //nolint:gosec // at most 5
		}
	}
	if len(out) > MaxSteps {
		return nil, usagef("multitouch: %d injector steps at %d Hz exceed %d; split the gesture", len(out), int(XCTestHz), MaxSteps)
	}
	return out, nil
}

// Frames is how many touch frames a plan has.
func Frames(steps []Step) int {
	n := 0
	for _, s := range steps {
		if s.Kind == TouchFrame {
			n++
		}
	}
	return n
}

// MaxInline bounds a plan given inline (--plan-json, a watch step, Code Mode plan): it travels as an escaped string inside one
// 64 KiB call frame, which 32 KiB of plan leaves room for (the CLI also bounds the escaped size). A file, stdin or planFile take
// up to 16 MiB.
const MaxInline = 32 << 10

// InlineTooLarge is the refusal for a larger inline plan, the same words on every inline path.
const InlineTooLarge = "an inline plan is at most 32 KiB of JSON: pass a larger one as a file, - (stdin), or planFile in Code Mode"

// Shape is what a gesture file looks like, as every usage refusal about one says.
const Shape = `A gesture is {"fingers": [FINGER, ...], "frame_ms": 16} or just the list of fingers; a finger is its samples in time order, ` +
	`each [t_ms, x, y] or {"t": t_ms, "x": x, "y": y}: for example {"fingers": [[[0, 100, 300], [300, 100, 200]]]} is one finger moving up 100 points in 300 ms.`

// Gesture is a decoded gesture file.
type Gesture struct {
	// Semantics is "frames", "xctest", or "" when the file names none.
	Semantics string
	// Paths are the fingers' samples in interface points.
	Paths [][]Sample
	// FrameMS is the frame period the file asks for, zero for none.
	FrameMS int64
}

// ParseGesture reads a gesture file: {"fingers": [...], "frame_ms": N, "semantics": S} or a bare list of fingers.
func ParseGesture(raw []byte) (Gesture, error) {
	var document json.RawMessage
	if err := json.Unmarshal(raw, &document); err != nil {
		return Gesture{}, usagef("%s", err.Error())
	}
	var out Gesture
	fingers := document
	var doc map[string]json.RawMessage
	if json.Unmarshal(document, &doc) == nil && doc != nil {
		fingers = doc["fingers"]
		if v, has := doc["frame_ms"]; has {
			var n float64
			if json.Unmarshal(v, &n) == nil {
				out.FrameMS = int64(n)
			}
		}
		if v, has := doc["semantics"]; has {
			var s string
			if json.Unmarshal(v, &s) == nil {
				out.Semantics = s
			}
		}
	}
	var list []json.RawMessage
	if json.Unmarshal(fingers, &list) != nil || len(list) == 0 {
		return Gesture{}, usagef("multitouch: no fingers. %s", Shape)
	}
	for n, f := range list {
		var samples []json.RawMessage
		if json.Unmarshal(f, &samples) != nil || len(samples) == 0 {
			return Gesture{}, usagef("multitouch: finger %d is not a list of samples. %s", n+1, Shape)
		}
		path := make([]Sample, 0, len(samples))
		for m, s := range samples {
			sample, ok := ParseSample(s)
			if !ok {
				return Gesture{}, usagef("multitouch: sample %d of finger %d is %s, not [t_ms, x, y] or {t, x, y} (three numbers). %s",
					m+1, n+1, clip(string(s)), Shape)
			}
			path = append(path, sample)
		}
		out.Paths = append(out.Paths, path)
	}
	return out, nil
}

// ParseSample reads one sample, [t_ms, x, y] or {"t": t_ms, "x": x, "y": y}: those three finite numbers and nothing else, each
// object key once. It is the one definition of a sample: the check before parsing and the parser both use it.
func ParseSample(raw []byte) (Sample, bool) {
	dec := json.NewDecoder(bytes.NewReader(raw))
	open, err := dec.Token()
	if err != nil || (open != json.Delim('[') && open != json.Delim('{')) {
		return Sample{}, false
	}
	var values [3]*float64
	for i := 0; dec.More(); i++ {
		slot := i
		if open == json.Delim('{') {
			key, err := dec.Token()
			name, ok := key.(string)
			if err != nil || !ok {
				return Sample{}, false
			}
			slot = slices.Index([]string{"t", "x", "y"}, name)
		}
		token, err := dec.Token()
		n, ok := token.(float64)
		if err != nil || !ok {
			return Sample{}, false
		}
		switch {
		case slot == 0 && values[0] == nil:
			values[0] = &n
		case slot == 1 && values[1] == nil:
			values[1] = &n
		case slot == 2 && values[2] == nil:
			values[2] = &n
		default:
			return Sample{}, false
		}
	}
	if _, err := dec.Token(); err != nil || values[0] == nil || values[1] == nil || values[2] == nil {
		return Sample{}, false
	}
	if _, err := dec.Token(); !errors.Is(err, io.EOF) { // one sample and nothing after it
		return Sample{}, false
	}
	return Sample{TMS: *values[0], X: *values[1], Y: *values[2]}, true
}

// clip is json.dumps(sample)[:60], the sample as Python prints it.
func clip(sample string) string {
	var values []any
	if json.Unmarshal([]byte(sample), &values) != nil {
		return sample
	}
	parts := make([]string, len(values))
	for i, v := range values {
		raw, _ := json.Marshal(v)
		parts[i] = string(raw)
	}
	text := "[" + strings.Join(parts, ", ") + "]"
	if len([]rune(text)) > 60 {
		text = string([]rune(text)[:60])
	}
	return text
}
