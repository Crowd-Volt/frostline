package review

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"strings"

	"frostline/domain/lazyre"
)

// Step is one point of a curve: ms, and the share of the way that is done.
type Step [2]float64

// Moving is how one input's screen moved, from the layers' own places at every tick of the app. No picture is involved.
type Moving struct {
	What      string `json:"what"` // the label of what moved most, or of what holds it
	take      TakeID
	Curve     []Step    `json:"curve"` // ms since the start, share of the way done
	From      []float64 `json:"from"`  // the part that travels furthest: x, y, width and height in points
	To        []float64 `json:"to"`    //
	Jumps     []float64 `json:"jumps"` // ms since the start where it leaps instead of gliding
	leaps     []float64 // how large each of them is, as a share of the way
	travel    []Step    // the part of the curve that travels, for comparing
	Start     float64   `json:"start_ms"` // on the take's clock
	Settled   float64   `json:"settled_ms"`
	Overshoot float64   `json:"overshoot"` // how far past its end it goes, as a share of its way
	// Glide is ms from 5% to 95% of the way. A late start and a late last picture are the computer's doing, and are not in it.
	Glide float64 `json:"glide_ms"`
}

// timeAt is when a curve first gets to a share of its way.
func timeAt(way []Step, share float64) (float64, bool) {
	i := slices.IndexFunc(way, func(s Step) bool { return s[1] >= share })
	if i < 0 {
		return 0, false
	}
	if i == 0 {
		return way[0][0], true
	}
	a, b := way[i-1], way[i]
	return a[0] + (share-a[1])/(b[1]-a[1])*(b[0]-a[0]), true
}

// glideOf is the part of a curve that travels: after its last fall back to nothing, from 5% to 95%.
func glideOf(curve []Step) (float64, []Step) {
	from := 0
	for i, s := range curve {
		if s[1] <= 0.02 {
			from = i
		}
	}
	way := curve[from:]
	// From nothing to all of it between two pictures is no travel at all.
	if len(way) < 3 || way[1][1] >= 0.95 {
		return 0, nil
	}
	last, _ := timeAt(way, 0.95)
	first, _ := timeAt(way, 0.05)
	return tenth(last - first), way
}

// A caret and a scroll bar move by themselves, and so does whatever sits in them.
var movesByItself = lazyre.New(`Cursor|Caret|ScrollIndicator|TextSelection|UITextLoupe`) //nolint:gochecknoglobals // a constant pattern

type layerPlace struct {
	v  []float64 // where it is, how large, how opaque and how scaled; empty while it is hidden
	id int
}

type tick struct {
	set []layerPlace
	t   float64
}

// byArrival is a map that remembers the order its keys came in, so sums over it are the same each time.
type byArrival[V any] struct {
	at   map[int]V
	keys []int
}

func (m *byArrival[V]) put(key int, v V) {
	if m.at == nil {
		m.at = map[int]V{}
	}
	if _, has := m.at[key]; !has {
		m.keys = append(m.keys, key)
	}
	m.at[key] = v
}

type layerWay struct {
	v []float64
	t float64
}

// away is how far a layer is from where it ends: points of travel, and a point for each hundredth of opacity, so a fade counts
// like a slide.
func away(a, b []float64) float64 {
	if len(a) == 0 || len(b) == 0 {
		return 0
	}
	return distance(a[0]-b[0], a[1]-b[1]) + math.Abs(a[2]-b[2]) + math.Abs(a[3]-b[3]) + 100*math.Abs(a[5]-b[5]) +
		100*(math.Abs(a[6]-b[6])+math.Abs(a[7]-b[7]))
}

func gone(a, b []float64) float64 { return distance(a[0]-b[0], a[1]-b[1], a[2]-b[2], a[3]-b[3]) }

// layers is a take's layer list, read once.
type layers struct {
	ends  byArrival[[]float64]
	born  map[int]float64
	ticks []tick
}

func readLayers(lines []byte) (*layers, error) {
	out := &layers{born: map[int]float64{}}
	restless := map[int]bool{}
	first := true
	for line := range bytes.SplitSeq(lines, []byte("\n")) {
		switch {
		case bytes.HasPrefix(line, []byte(`{"k":"L"`)):
			var q struct {
				View  string `json:"v"`
				Class string `json:"c"`
				ID    int    `json:"id"`
				Up    int    `json:"p"`
			}
			if err := json.Unmarshal(line, &q); err != nil {
				return nil, fmt.Errorf("%w: its list of layers is damaged: %w", ErrTake, err)
			}
			if restless[q.Up] || movesByItself.MatchString(q.View+" "+q.Class) {
				restless[q.ID] = true
			}
		case bytes.HasPrefix(line, []byte(`{"k":"F"`)):
			var f struct {
				Changes [][]float64 `json:"ch"`
				TS      float64     `json:"ts"`
			}
			if err := json.Unmarshal(line, &f); err != nil {
				return nil, fmt.Errorf("%w: its list of layers is damaged: %w", ErrTake, err)
			}
			var set []layerPlace
			for _, row := range f.Changes {
				if len(row) < 11 {
					return nil, broken("a layer has no place")
				}
				id := int(row[0])
				if restless[id] {
					continue
				}
				v := row[1:11]
				if len(row) > 12 && row[12] != 0 {
					v = nil
				}
				if _, has := out.ends.at[id]; !has && !first {
					out.born[id] = f.TS
				}
				out.ends.put(id, v)
				set = append(set, layerPlace{v, id})
			}
			out.ticks = append(out.ticks, tick{set, f.TS * 1000})
			first = false
		}
	}
	return out, nil
}

// readMotion reads how long the layers moved and which way. Nil when nothing did.
func readMotion(lines, summary []byte) (*Moving, error) {
	list, err := readLayers(lines)
	if err != nil {
		return nil, err
	}
	track := list.ticks
	if len(track) < 2 {
		return nil, nil //nolint:nilnil // no motion, and nothing wrong
	}
	left, changed := list.left()
	if len(changed) == 0 {
		return nil, nil //nolint:nilnil // no motion, and nothing wrong
	}
	most := slices.Max(left)
	settled := list.settles(left, changed, most)
	done := func(k int) float64 {
		if most > 2 {
			return round(max(0, 1-left[k]/most)*1000) / 1000
		}
		if k == settled {
			return 1
		}
		return 0
	}
	// What moves may only appear some time after the tap. The motion begins with it, and the wait before is the app's own work.
	begin := max(0, changed[0]-1)
	for k := changed[0]; k < settled; k++ {
		if most > 2 && done(k) == 0 {
			begin = k
		}
	}
	from := track[begin].t
	curve := []Step{{0, 0}}
	for k := begin + 1; k <= settled; k++ {
		curve = append(curve, Step{tenth(track[k].t - from), done(k)})
	}
	out := &Moving{What: movedMost(summary), Start: tenth(from), Settled: tenth(track[settled].t), Curve: curve}
	list.furthest(out, from)
	out.Glide, out.travel = glideOf(curve)
	return out, nil
}

// left is how far the whole screen is from its end at every tick, and the ticks at which something changed.
func (l *layers) left() (left []float64, changed []int) {
	at := map[int][]float64{}
	left = make([]float64, 0, len(l.ticks))
	for k, now := range l.ticks {
		for _, p := range now.set {
			at[p.id] = p.v
		}
		if k > 0 && len(now.set) > 0 {
			changed = append(changed, k)
		}
		sum := 0.0
		for _, id := range l.ends.keys {
			if d := away(at[id], l.ends.at[id]); d >= 0.5 {
				sum += d
			}
		}
		left = append(left, sum)
	}
	return left, changed
}

// settles is the tick after which nothing moves any more.
func (l *layers) settles(left []float64, changed []int, most float64) int {
	last := changed[len(changed)-1]
	if most <= 2 { // layers that only appear or go make no travel: the change is over with the last of them
		return last
	}
	appears := 0
	for _, k := range changed {
		if slices.ContainsFunc(l.ticks[k].set, func(p layerPlace) bool {
			born, has := l.born[p.id]
			return has && math.Abs(born*1000-l.ticks[k].t) < 0.5
		}) {
			appears = k
		}
	}
	settled := len(left) - 1
	for settled > 0 && left[settled-1] <= most*0.02 {
		settled--
	}
	return max(settled, min(appears, last))
}

var ownName = lazyre.New(`\(.*\)$`) //nolint:gochecknoglobals // a constant pattern

// movedMost is the label of what the take's summary says moved most.
func movedMost(summary []byte) string {
	var file struct {
		Moved []struct {
			Label  *string `json:"label"`
			Within *string `json:"within"`
		} `json:"moved"`
	}
	if json.Unmarshal(summary, &file) != nil {
		return ""
	}
	for _, m := range file.Moved {
		name := m.Label
		if name == nil {
			name = m.Within
		}
		if name != nil && *name != "" && !ownName.MatchString(*name) {
			return *name
		}
	}
	return ""
}

// furthest fills in the way of the layer that travels furthest for its size.
func (l *layers) furthest(out *Moving, from float64) {
	var ways byArrival[[]layerWay]
	for _, now := range l.ticks {
		for _, p := range now.set {
			if len(p.v) > 0 {
				ways.put(p.id, append(ways.at[p.id], layerWay{p.v, now.t}))
			}
		}
	}
	var main []layerWay
	weight := 0.0
	for _, id := range ways.keys {
		all, has := ways.at[id]
		if !has || len(all) == 0 {
			continue
		}
		end := all[len(all)-1].v
		// A screen that slides in is born where it ends up. Its way begins where it is furthest from there.
		first := 0
		for i, q := range all {
			if gone(q.v, end) > gone(all[first].v, end)+0.5 {
				first = i
			}
		}
		p := all[first:]
		d, size := gone(p[0].v, end), min(1, end[2]*end[3]/40_000)
		if len(p) > 3 && d*(0.2+size) > weight {
			main, weight = p, d*(0.2+size)
		}
	}
	out.From, out.To, out.Jumps = []float64{}, []float64{}, []float64{}
	if len(main) == 0 {
		return
	}
	a, z := main[0].v, main[len(main)-1].v
	for k := range 4 {
		out.From, out.To = append(out.From, tenth(a[k])), append(out.To, tenth(z[k]))
	}
	whole, past := gone(a, z), 0.0
	step := func(i int) float64 { // from tick i to the next one
		if i < 0 || i+1 >= len(main) {
			return 0
		}
		return gone(main[i+1].v, main[i].v)
	}
	for i, p := range main {
		along := 0.0
		if whole != 0 {
			for k := range 4 {
				along += (p.v[k] - a[k]) * (z[k] - a[k])
			}
			along /= whole * whole
		}
		past = max(past, along-1)
		// A leap counts between two neighbouring frames. Over a gap in the reading, nobody saw what happened.
		if s := step(i - 1); i > 1 && p.t-main[i-1].t < 25 && s > 6 && s > 2.6*max(step(i-2), step(i), 1) {
			out.Jumps, out.leaps = append(out.Jumps, tenth(p.t-from)), append(out.leaps, s/max(whole, 1))
		}
	}
	if past > 0.005 {
		out.Overshoot = round(past*1000) / 1000
	}
}

// seconds is a time as a person reads it, a half upward.
func seconds(ms float64) string {
	v := ms / 1000
	if v*8 == math.Trunc(v*8) { // the only ones that lie exactly in the middle of two hundredths
		v += 1e-9
	}
	return fmt.Sprintf("%.2f s", v)
}

func middle(list []float64) float64 {
	s := slices.Sorted(slices.Values(list))
	h := len(s) / 2
	if len(s) == 0 {
		return math.NaN()
	}
	if len(s)%2 == 1 {
		return s[h]
	}
	return (s[h-1] + s[h]) / 2
}

type paced struct {
	times  float64 // how many times as long the second motion takes
	off    float64 // how far its shape is from the first one's, as a share of the way
	frames int
}

// pace sets every frame of one motion against the moment the other is equally far, and the middle value counts. On a busy computer
// a frame is now and then read 40 to 60 ms late, and one such frame must not decide anything.
func pace(p, q *Moving) paced {
	var on []Step
	for _, s := range q.travel {
		if s[1] > 0.04 && s[1] < 0.96 {
			if u, ok := timeAt(p.travel, s[1]); ok {
				on = append(on, Step{u, s[0]})
			}
		}
	}
	var slopes []float64
	for i, a := range on {
		for _, b := range on[i+1:] {
			if b[0]-a[0] > 25 {
				slopes = append(slopes, (b[1]-a[1])/(b[0]-a[0]))
			}
		}
	}
	if len(slopes) < 6 {
		if p.Glide == 0 {
			return paced{times: 1, frames: len(on)}
		}
		return paced{times: q.Glide / p.Glide, frames: len(on)}
	}
	times := middle(slopes)
	late := make([]float64, len(on))
	for i, s := range on {
		late[i] = s[1] - times*s[0]
	}
	begin := middle(late)
	for i, s := range on {
		late[i] = math.Abs(s[1] - times*s[0] - begin)
	}
	return paced{times: times, off: middle(late) / max(1, p.Glide*times), frames: len(on)}
}

type words struct{ was, now, says string }

// jumps is how many leaps a person sees. A frame that the computer drew late, or a spring's first push, makes a leap of up to a seventh
// of the way now and then, on one phone and not on the other.
func (m *Moving) jumps() int {
	n := 0
	for _, share := range m.leaps {
		if share >= 0.2 {
			n++
		}
	}
	return n
}

// motionDiffers is what differs between two motions read one frame at a time: nil when a person would see the same.
func motionDiffers(p, q *Moving) *words {
	if p.Glide == 0 || q.Glide == 0 {
		switch {
		case p.Glide == q.Glide:
			return nil
		case p.Glide != 0:
			return &words{"glides", "appears at once", "It glided before. Now it appears at once."}
		}
		return &words{"appears at once", "glides", "It appeared at once before. Now it glides."}
	}
	// The same pair the other way round has to agree, so it does not matter which one had the late frame.
	a, b := pace(p, q), pace(q, p)
	times, few := math.Sqrt(a.times/b.times), min(a.frames, b.frames) < 6
	far, least := math.Abs(times-1)*p.Glide, 14.0
	if few {
		least = 40
	}
	if (a.times-1)*(1/b.times-1) > 0 && math.Abs(times-1) > 0.1 && far > least {
		was, now := seconds(p.Glide), seconds(p.Glide*times)
		return &words{"takes " + was, "takes " + now, "It takes " + now + ". It took " + was + "."}
	}
	if math.Abs(p.Overshoot-q.Overshoot) > 0.02 {
		if p.Overshoot < q.Overshoot {
			return &words{"stops at its place", "goes past its place and back", "It goes further past its place before it settles."}
		}
		return &words{"goes past its place and back", "stops closer to its place", "It goes less far past its place before it settles."}
	}
	if was, now := p.jumps(), q.jumps(); was != now {
		out := &words{fmt.Sprintf("%d jumps", was), fmt.Sprintf("%d jumps", now), "It no longer jumps on the way."}
		if now > was {
			out.says = "It jumps on the way now."
		}
		return out
	}
	if !few && min(a.off, b.off) > 0.04 {
		return &words{"another curve", "speeds up and slows down differently", "It speeds up and slows down differently."}
	}
	return nil
}

// sortMotion is the same for one motion: it has to differ between every play of the old version and every play of the new one, and
// be the same between two plays of one version.
func sortMotion(before, after []*Moving, screen string, at int) *found {
	var said *words
	restless := false
	for _, p := range before {
		for _, q := range after {
			d := motionDiffers(p, q)
			if d == nil {
				restless = true
			} else if said == nil {
				said = d
			}
		}
	}
	if said == nil {
		return nil
	}
	for _, side := range [][]*Moving{before, after} {
		for _, p := range side {
			for _, q := range side {
				restless = restless || motionDiffers(p, q) != nil
			}
		}
	}
	names := slices.DeleteFunc([]string{screen, after[0].What, "Motion"}, func(s string) bool { return strings.TrimSpace(s) == "" })
	return &found{raw: raw{kind: Timing, what: "Moving to " + screen, names: names, was: said.was, now: said.now, says: said.says,
		key: fmt.Sprintf("motion %d", at)}, at: at, restless: restless}
}
