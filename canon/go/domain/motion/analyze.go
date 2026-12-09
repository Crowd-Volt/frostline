package motion

import (
	"math"
	"sort"

	"frostline/domain/observe"
)

// Analysis (`motion analyze`): for one element, every channel that changed is cut into moves (a run of changing samples between
// two rests). Each move is normalised to progress p = (v - from) / (to - from) and fitted by least squares (Nelder-Mead) with a
// continuous start time as a linear curve, a cubic bezier (free control points, named when within 0.03 of a standard curve) or a
// spring (mass 1, zero initial velocity: CASpringAnimation). The class with the lowest residual wins, with a penalty per free
// parameter; a spring must beat the bezier clearly or show an overshoot past 0.5 %.

var eps = map[string]float64{"cx": 0.25, "cy": 0.25, "w": 0.25, "h": 0.25, "x": 0.25, "y": 0.25, "opacity": 0.002, "eff_opacity": 0.002,
	"sx": 0.001, "sy": 0.001, "rot": 0.001, "tx": 0.25, "ty": 0.25}

var settle = map[string]float64{"cx": 0.5, "cy": 0.5, "w": 0.5, "h": 0.5, "x": 0.5, "y": 0.5, "opacity": 0.002, "eff_opacity": 0.002,
	"sx": 0.002, "sy": 0.002, "rot": 0.002, "tx": 0.5, "ty": 0.5}

type namedCurve struct {
	name string
	cp   [4]float64
}

// named lists the standard curves in the order the fit starts from them.
var named = []namedCurve{{"linear", [4]float64{0, 0, 1, 1}}, {"ease-in", [4]float64{0.42, 0, 1, 1}}, {"ease-out", [4]float64{0, 0, 0.58, 1}},
	{"ease-in-out", [4]float64{0.42, 0, 0.58, 1}}, {"ease (iOS default)", [4]float64{0.25, 0.1, 0.25, 1}}}

// restS: a move ends when the value has not changed for this long (app seconds).
const restS = 0.05

func epsOf(channel string) float64 {
	if e, ok := eps[channel]; ok {
		return e
	}
	return 0.25
}

// pySum is Python 3.12's sum() of floats: Neumaier's compensated sum, so a fit's search takes the same steps Python's did.
type pySum struct{ sum, comp float64 }

func (a *pySum) add(x float64) {
	t := a.sum + x
	if math.IsInf(t, 0) || math.IsNaN(t) {
		a.sum, a.comp = t, 0
		return
	}
	if math.Abs(a.sum) >= math.Abs(x) {
		a.comp += (a.sum - t) + x
	} else {
		a.comp += (x - t) + a.sum
	}
	a.sum = t
}

func (a *pySum) value() float64 {
	if a.comp != 0 && !math.IsInf(a.comp, 0) && !math.IsNaN(a.comp) {
		return a.sum + a.comp
	}
	return a.sum
}

func clamp01(v float64) float64 {
	switch {
	case v < 0:
		return 0
	case v > 1:
		return 1
	}
	return v
}

// bezier is y of the cubic bezier (0,0)(x1,y1)(x2,y2)(1,1) at x = u (Newton, then bisection).
func bezier(u, x1, y1, x2, y2 float64) float64 {
	if u <= 0 {
		return 0
	}
	if u >= 1 {
		return 1
	}
	cx, bx := 3*x1, 3*(x2-x1)-3*x1
	ax := 1 - cx - bx
	cy, by := 3*y1, 3*(y2-y1)-3*y1
	ay := 1 - cy - by
	s := u
	for range 8 {
		x := ((ax*s+bx)*s+cx)*s - u
		d := (3*ax*s+2*bx)*s + cx
		if math.Abs(x) < 1e-7 || math.Abs(d) < 1e-6 {
			break
		}
		s -= x / d
	}
	if !(s >= 0 && s <= 1) || math.Abs(((ax*s+bx)*s+cx)*s-u) > 1e-5 {
		lo, hi := 0.0, 1.0
		s = u
		for range 40 {
			x := ((ax*s+bx)*s + cx) * s
			if math.Abs(x-u) < 1e-7 {
				break
			}
			if x < u {
				lo = s
			} else {
				hi = s
			}
			s = (lo + hi) / 2
		}
	}
	return ((ay*s+by)*s + cy) * s
}

func spring(t, w, z float64) float64 {
	if t <= 0 {
		return 0
	}
	switch {
	case z < 1:
		wd := w * math.Sqrt(1-z*z)
		return 1 - math.Exp(-z*w*t)*(math.Cos(wd*t)+z*w/wd*math.Sin(wd*t))
	case z == 1:
		return 1 - math.Exp(-w*t)*(1+w*t)
	}
	r := math.Sqrt(z*z - 1)
	a, b := -w*(z-r), -w*(z+r)
	return 1 - (b*math.Exp(a*t)-a*math.Exp(b*t))/(b-a)
}

func nelderMead(f func([]float64) float64, x0, steps []float64, iters int) ([]float64, float64) {
	const tol = 1e-12
	n := len(x0)
	pts := make([][]float64, n+1)
	pts[0] = append([]float64(nil), x0...)
	for i := range n {
		p := append([]float64(nil), x0...)
		p[i] += steps[i]
		pts[i+1] = p
	}
	vals := make([]float64, n+1)
	for i, p := range pts {
		vals[i] = f(p)
	}
	for range iters {
		order := make([]int, n+1)
		for i := range order {
			order[i] = i
		}
		sort.SliceStable(order, func(a, b int) bool { return vals[order[a]] < vals[order[b]] })
		np, nv := make([][]float64, n+1), make([]float64, n+1)
		for i, o := range order {
			np[i], nv[i] = pts[o], vals[o]
		}
		pts, vals = np, nv
		if math.Abs(vals[n]-vals[0]) < tol {
			break
		}
		c := make([]float64, n)
		for j := range n {
			var sum pySum
			for _, p := range pts[:n] {
				sum.add(p[j])
			}
			c[j] = sum.value() / float64(n)
		}
		xr := make([]float64, n)
		for j := range n {
			xr[j] = c[j] + (c[j] - pts[n][j])
		}
		fr := f(xr)
		switch {
		case fr < vals[0]:
			xe := make([]float64, n)
			for j := range n {
				xe[j] = c[j] + 2*(c[j]-pts[n][j])
			}
			if fe := f(xe); fe < fr {
				pts[n], vals[n] = xe, fe
			} else {
				pts[n], vals[n] = xr, fr
			}
		case fr < vals[n-1]:
			pts[n], vals[n] = xr, fr
		default:
			xc := make([]float64, n)
			for j := range n {
				xc[j] = c[j] + 0.5*(pts[n][j]-c[j])
			}
			if fc := f(xc); fc < vals[n] {
				pts[n], vals[n] = xc, fc
			} else {
				for i := 1; i <= n; i++ {
					p := make([]float64, n)
					for j := range n {
						p[j] = pts[0][j] + 0.5*(pts[i][j]-pts[0][j])
					}
					pts[i] = p
					vals[i] = f(p)
				}
			}
		}
	}
	best := 0
	for k := 1; k <= n; k++ {
		if vals[k] < vals[best] {
			best = k
		}
	}
	return pts[best], vals[best]
}

type fit struct {
	cp       [4]float64
	t0, dur  float64
	omega    float64
	zeta     float64
	sse, rms float64
	k        int
	over     bool
}

func fitMove(ts, ps []float64, tRest, tFirst, tLast float64) map[string]*fit {
	n := len(ts)
	fits := map[string]*fit{}
	if ps == nil || len(ps) < n {
		return fits // no samples: no fit (the caller keeps no move)
	}
	t0g := (tRest + tFirst) / 2
	dg := math.Max(1e-3, tLast-t0g)

	curve := func(fn func(u float64, q []float64) float64) func([]float64) float64 {
		return func(q []float64) float64 {
			var sum pySum
			for i, t := range ts {
				u := 1.0
				if q[1] > 1e-4 {
					u = clamp01((t - q[0]) / q[1])
				}
				d := fn(u, q) - ps[i]
				sum.add(d * d)
			}
			if q[1] <= 1e-4 {
				return sum.value() + 1e3
			}
			return sum.value() + 0.0
		}
	}
	q, e := nelderMead(curve(func(u float64, _ []float64) float64 { return u }), []float64{t0g, dg}, []float64{dg / 10, dg / 10}, 600)
	fits["linear"] = &fit{t0: q[0], dur: q[1], sse: e, k: 2}

	var bestQ []float64
	bestE := math.NaN()
	for _, nc := range named {
		fn := curve(func(u float64, q []float64) float64 { return bezier(u, clamp01(q[2]), q[3], clamp01(q[4]), q[5]) })
		q, e := nelderMead(fn, []float64{t0g, dg, nc.cp[0], nc.cp[1], nc.cp[2], nc.cp[3]},
			[]float64{dg / 10, dg / 10, 0.1, 0.1, 0.1, 0.1}, 900)
		if bestQ == nil || e < bestE {
			bestQ, bestE = q, e
		}
	}
	if len(bestQ) < 6 {
		return fits
	}
	fits["cubic-bezier"] = &fit{t0: bestQ[0], dur: bestQ[1], sse: bestE, k: 6,
		cp: [4]float64{observe.Round(clamp01(bestQ[2]), 3), observe.Round(bestQ[3], 3), observe.Round(clamp01(bestQ[4]), 3), observe.Round(bestQ[5], 3)}}

	maxP := math.Inf(-1)
	for _, p := range ps {
		maxP = math.Max(maxP, p)
	}
	over := maxP > 1.0
	reach := tLast
	for i, t := range ts {
		if ps[i] >= 0.98 {
			reach = t
			break
		}
	}
	bestQ, bestE = nil, math.NaN()
	for _, z0 := range []float64{0.3, 0.5, 0.7, 0.9, 1.0} {
		w0 := math.Max(1.0, 2.5/math.Max(1e-3, reach-t0g))
		fn := func(q []float64) float64 {
			var sum pySum
			for i, t := range ts {
				d := spring(t-q[0], q[1], q[2]) - ps[i]
				sum.add(d * d)
			}
			if q[1] <= 0 || q[2] <= 0.01 || q[2] > 3 {
				return sum.value() + 1e3
			}
			return sum.value() + 0.0
		}
		q, e := nelderMead(fn, []float64{t0g, w0, z0}, []float64{dg / 10, w0 / 4, 0.1}, 700)
		if bestQ == nil || e < bestE {
			bestQ, bestE = q, e
		}
	}
	if len(bestQ) < 3 {
		return fits
	}
	fits["spring"] = &fit{t0: bestQ[0], omega: bestQ[1], zeta: bestQ[2], sse: bestE, k: 3, over: over}
	for _, f := range fits {
		f.rms = math.Sqrt(f.sse / float64(max(1, n)))
	}
	return fits
}

func classify(fits map[string]*fit, n int, maxP float64) string {
	score := func(f *fit) float64 {
		return float64(n)*math.Log(math.Max(f.sse, 1e-12)/float64(max(n, 1))) + float64(f.k)*math.Log(float64(max(n, 2)))*1.5
	}
	lin, bez, spr := fits["linear"], fits["cubic-bezier"], fits["spring"]
	if lin == nil || bez == nil || spr == nil {
		return "linear"
	}
	if maxP > 1.005 && spr.zeta < 1 {
		return "spring"
	}
	type candidate struct {
		f    *fit
		name string
	}
	cands := []candidate{{lin, "linear"}, {bez, "cubic-bezier"}}
	if spr.rms < 0.6*math.Min(lin.rms, bez.rms) {
		cands = append(cands, candidate{spr, "spring"})
	}
	best := cands[0]
	for _, c := range cands[1:] {
		if score(c.f) < score(best.f) {
			best = c
		}
	}
	return best.name
}

func nameBezier(cp [4]float64) (string, float64) {
	best, dist := "", 9.0
	for _, nc := range named {
		d := 0.0
		for u := 0; u <= 40; u++ {
			x := float64(u) / 40.0
			d = math.Max(d, math.Abs(bezier(x, cp[0], cp[1], cp[2], cp[3])-bezier(x, nc.cp[0], nc.cp[1], nc.cp[2], nc.cp[3]))) //nolint:gosec // cp is four numbers
		}
		if d < dist {
			best, dist = nc.name, d
		}
	}
	if dist <= 0.03 {
		return best, observe.Round(dist, 4)
	}
	return "", observe.Round(dist, 4)
}

type span struct{ rest, first, last int }

// findMoves cuts a channel into moves: i_rest is the last sample at the old value, i_first the first changed sample, i_last the
// first sample of the new rest (the value then holds for restS). A value that is not there (a layer absent) is NaN.
func findMoves(ts, vs []float64, present []bool, channel string) []span {
	e := epsOf(channel)
	var moves []span
	i, n := 1, len(vs)
	for i < n {
		if !present[i] || !present[i-1] || math.Abs(vs[i]-vs[i-1]) <= e*0.2 {
			i++
			continue
		}
		iRest, iFirst := i-1, i
		j, lastChange := i, i
		for j < n && present[j] {
			if math.Abs(vs[j]-vs[j-1]) > e*0.2 {
				lastChange = j
			} else if ts[j]-ts[lastChange] >= restS {
				break
			}
			j++
		}
		far := 0.0
		for _, v := range vs[iFirst : lastChange+1] {
			far = math.Max(far, math.Abs(v-vs[iRest]))
		}
		if math.Abs(vs[lastChange]-vs[iRest]) > e || far > e*4 {
			moves = append(moves, span{iRest, iFirst, lastChange})
		}
		i = max(j, lastChange+1)
	}
	// a spring's late swings are smaller than the rest threshold for a moment at each turn: a small move soon after a big one
	// is the same motion's tail, not a new move
	var merged []span
	for _, m := range moves {
		if len(merged) > 0 {
			p := merged[len(merged)-1]
			ampP, ampM := 0.0, 0.0
			for _, v := range vs[p.first : p.last+1] {
				ampP = math.Max(ampP, math.Abs(v-vs[p.rest]))
			}
			ampP += math.Abs(vs[p.last] - vs[p.rest])
			for _, v := range vs[m.first : m.last+1] {
				ampM = math.Max(ampM, math.Abs(v-vs[m.rest]))
			}
			if ts[m.rest]-ts[p.last] < 0.3 && ampM < 0.1*ampP {
				merged[len(merged)-1] = span{p.rest, p.first, m.last}
				continue
			}
		}
		merged = append(merged, m)
	}
	return merged
}

func channelSeries(ser []Sample, channel string) ([]float64, []bool, error) {
	vs, present := make([]float64, len(ser)), make([]bool, len(ser))
	for i, s := range ser {
		v, ok, err := ChannelOf(s.V, channel)
		if err != nil {
			return nil, nil, err
		}
		vs[i], present[i] = v, ok
	}
	return vs, present, nil
}

// endValue is a move's from or to as Python's round(v, 4) writes it: a channel the app wrote as an int stays an int (cx and cy
// are computed, so always floats).
func endValue(s Sample, channel string, v float64) any {
	if s.V != nil && channel != "cx" && channel != "cy" {
		for i, name := range channelNames {
			if name == channel && !s.V[i].Float && v == math.Trunc(v) && math.Abs(v) < 1e15 {
				return int64(v)
			}
		}
	}
	return observe.Round(v, 4)
}

// Analyze fits every move of an element. channels nil means the default channels.
func (mo *Export) Analyze(id int64, channels []string) ([]*Object, error) {
	ser := mo.Series(id)
	if len(ser) == 0 {
		return nil, fail("element %d never appeared in the export", id)
	}
	ts := make([]float64, len(ser))
	for i, s := range ser {
		ts[i] = s.T
	}
	if channels == nil {
		channels = DefaultChannels
	}
	out := []*Object{}
	for _, ch := range channels {
		vs, present, err := channelSeries(ser, ch)
		if err != nil {
			return nil, err
		}
		for _, mv := range findMoves(ts, vs, present, ch) {
			iRest, iFirst, iLast := mv.rest, mv.first, mv.last
			vFrom, vTo := vs[iRest], vs[iLast]
			if math.Abs(vTo-vFrom) < epsOf(ch)*4 {
				continue
			}
			// fit window: from the rest sample to restS after the end (the settle tail matters for a spring)
			j := iLast
			for j+1 < len(ts) && ts[j+1]-ts[iLast] <= math.Max(restS, 0.1) && present[j+1] {
				j++
			}
			var wt, wp []float64
			for k := max(0, iRest-2); k <= j; k++ {
				if present[k] { // a layer can be absent just before it moves in
					wt = append(wt, ts[k])
					wp = append(wp, (vs[k]-vFrom)/(vTo-vFrom))
				}
			}
			fits := fitMove(wt, wp, ts[iRest], ts[iFirst], ts[iLast])
			maxP := math.Inf(-1)
			for _, p := range wp {
				maxP = math.Max(maxP, p)
			}
			cls := classify(fits, len(wt), maxP)
			f := fits[cls]
			if f == nil {
				continue // no samples of this move
			}
			tol, ok := settle[ch]
			if !ok {
				tol = 0.5
			}
			lastOff := iFirst
			for k := iFirst; k <= iLast; k++ {
				if present[k] && math.Abs(vs[k]-vTo) > tol {
					lastOff = k
				}
			}
			settleT := ts[min(lastOff+1, len(ts)-1)]
			measured := NewObject().
				set("first_moved_s", observe.Round(ts[iFirst]-mo.T0, 5)).
				set("last_rest_before_s", observe.Round(ts[iRest]-mo.T0, 5)).
				set("settled_s", observe.Round(settleT-mo.T0, 5)).
				set("samples", int64(iLast-iRest+1)).
				set("frame_step_ms", observe.Round(1000*(ts[iLast]-ts[iRest])/float64(max(1, iLast-iRest)), 2))
			m := NewObject().set("channel", ch).set("from", endValue(ser[iRest], ch, vFrom)).set("to", endValue(ser[iLast], ch, vTo)).set("class", cls).
				set("start_s", observe.Round(f.t0-mo.T0, 5)).set("measured", measured).
				set("residual_rms", observe.Round(f.rms, 5)).set("overshoot_pct", observe.Round(math.Max(0, (maxP-1)*100), 2))
			if cls == "spring" {
				w, z := f.omega, f.zeta
				model := 0.0
				if z < 1 {
					model = observe.Round(100*math.Exp(-math.Pi*z/math.Sqrt(1-z*z)), 2)
				}
				m.set("spring", NewObject().set("response_s", observe.Round(2*math.Pi/w, 4)).set("damping_ratio", observe.Round(z, 4)).
					set("bounce", observe.Round(1-z, 4)).set("stiffness", observe.Round(w*w, 3)).set("damping", observe.Round(2*z*w, 3)).
					set("mass", int64(1)).set("overshoot_pct_model", model))
				d := observe.Round(settleT-f.t0, 4)
				m.set("duration_s", d).set("settle_s", d)
			} else {
				m.set("duration_s", observe.Round(f.dur, 4)).set("settle_s", observe.Round(settleT-f.t0, 4))
				if cls == "cubic-bezier" {
					m.set("cubic_bezier", f.cp[:])
					nm, dist := nameBezier(f.cp)
					if nm == "" {
						nm = "custom"
					}
					m.set("curve", nm).set("nearest_named_distance", dist)
				} else {
					m.set("curve", "linear")
				}
			}
			alt := NewObject()
			for _, k := range []string{"linear", "cubic-bezier", "spring"} {
				if alternative := fits[k]; alternative != nil {
					alt.set(k, observe.Round(alternative.rms, 5))
				}
			}
			m.set("alternatives", alt)
			if ts[iLast]-ts[len(ts)-1] > -restS || !present[iLast] { // still moving when the export ended
				m.set("truncated", true).set("note", "the export ended before this move settled: duration and class are of the part seen (record longer)")
			}
			if sp := fits["spring"]; sp != nil && cls != "spring" && sp.rms <= 1.25*f.rms && sp.zeta > 0 {
				// a critically damped spring and an ease curve can look alike over one move: give the agent both readings
				w, z := sp.omega, sp.zeta
				m.set("also_fits", NewObject().set("class", "spring").set("residual_rms", observe.Round(sp.rms, 5)).
					set("response_s", observe.Round(2*math.Pi/w, 4)).set("damping_ratio", observe.Round(z, 4)).
					set("stiffness", observe.Round(w*w, 3)).set("damping", observe.Round(2*z*w, 3)))
			}
			out = append(out, m)
		}
	}
	startS := func(o *Object) float64 { return o.float("start_s") }
	sort.SliceStable(out, func(i, j int) bool { return startS(out[i]) < startS(out[j]) })
	return out, nil
}

// Stutter lists the display-link ticks the app missed (its main thread was busy: no tick, so no app frame) on its own clock; with
// an element (hasElement), also ticks where it held still in the middle of a move. period is the target frame period, or 0 for
// the median tick.
func (mo *Export) Stutter(id int64, hasElement bool, period float64) (*Object, error) {
	ts := make([]float64, len(mo.Frames))
	for i, f := range mo.Frames {
		ts[i] = f.T
	}
	d := make([]float64, 0, len(ts))
	for i := 1; i < len(ts); i++ {
		d = append(d, ts[i]-ts[i-1])
	}
	sort.Float64s(d)
	if len(d) == 0 {
		return NewObject().set("frames", int64(len(ts))).set("hitches", []*Object{}), nil
	}
	p := period
	if p == 0 {
		p = d[len(d)/2]
	}
	hitches, missedTotal := []*Object{}, int64(0)
	for i := 1; i < len(mo.Frames); i++ {
		dt := mo.Frames[i].T - mo.Frames[i-1].T
		if dt > 1.5*p {
			missed := int64(math.RoundToEven(dt/p)) - 1
			missedTotal += missed
			hitches = append(hitches, NewObject().set("t_s", observe.Round(mo.Frames[i-1].T-mo.T0, 4)).
				set("gap_ms", observe.Round(dt*1000, 2)).set("missed", missed))
		}
	}
	spanS := ts[len(ts)-1] - ts[0]
	out := NewObject().set("frames", int64(len(ts))).set("span_s", observe.Round(spanS, 4)).set("period_ms", observe.Round(p*1000, 3)).
		set("target_fps", observe.Round(1/p, 2))
	if spanS > 0 {
		out.set("app_fps", observe.Round(float64(len(ts)-1)/spanS, 2))
	} else {
		out.set("app_fps", nil)
	}
	out.set("missed_total", missedTotal).set("hitches", hitches).set("source", "the app's display-link ticks (its own frame clock, app time)")
	if hasElement {
		ser := mo.Series(id)
		held := []*Object{}
		for _, ch := range []string{"cx", "cy", "opacity", "sx"} {
			vs, present, err := channelSeries(ser, ch)
			if err != nil {
				return nil, err
			}
			st := make([]float64, len(ser))
			for i, s := range ser {
				st[i] = s.T
			}
			e := epsOf(ch)
			for _, mv := range findMoves(st, vs, present, ch) {
				for k := mv.first + 1; k < mv.last; k++ {
					if present[k] && present[k-1] && math.Abs(vs[k]-vs[k-1]) <= e*0.2 && math.Abs(vs[k+1]-vs[k]) > e*0.2 {
						held = append(held, NewObject().set("t_s", observe.Round(st[k]-mo.T0, 4)).set("channel", ch))
					}
				}
			}
		}
		out.set("element", mo.Describe(id)).set("element_held_frames", held)
	}
	return out, nil
}
