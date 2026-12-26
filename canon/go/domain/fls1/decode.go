package fls1

import (
	"encoding/binary"
	"fmt"
	"math"
	"reflect"
	"unicode/utf8"
)

// reader is a bounds-checked cursor. The first failure sticks: later reads return zero values and the caller checks err
// once, so a hostile count can never drive a loop past the bytes that are there (every loop also stops on err).
type reader struct {
	err  error
	lim  *Limits
	b    []byte
	p    int
	used int // decoded bytes charged against lim.Decoded
}

// In-memory sizes the decode budget charges.
var (
	sizeProps = int(reflect.TypeFor[PropsOp]().Size())
	sizeAnim  = int(reflect.TypeFor[AnimOp]().Size())
	sizeOp    = int(reflect.TypeFor[KidsOp]().Size()) + 16 // the other ops are no larger; 16 = the interface slot
	sizeParam = int(reflect.TypeFor[Param]().Size()) + 16
	sizeAVal  = 32 // an interface slot plus the largest boxed scalar value
)

// minAnimBytes is the smallest animation on the wire: kind, the timing fields, flags, fill mode and an empty key path.
const minAnimBytes = 1 + 8 + 4 + 4 + 8 + 4 + 4 + 1 + 1 + 1

// charge counts n decoded bytes against the budget and refuses the message once it is spent.
func (r *reader) charge(n int) {
	if r.err == nil {
		r.used += n
		if r.used > r.lim.Decoded {
			r.fail(ErrCap, "decoded size over the cap %d", r.lim.Decoded)
		}
	}
}

func (r *reader) fail(class error, format string, args ...any) {
	if r.err == nil {
		r.err = &DecodeError{Class: class, Offset: r.p, Detail: fmt.Sprintf(format, args...)}
	}
}

func (r *reader) take(n int) []byte {
	if r.err != nil {
		return nil
	}
	if n < 0 || n > len(r.b)-r.p {
		r.fail(ErrTruncated, "truncated")
		return nil
	}
	v := r.b[r.p : r.p+n]
	r.p += n
	return v
}

func (r *reader) u8() uint8 {
	if b := r.take(1); b != nil {
		return b[0]
	}
	return 0
}

func (r *reader) u16() uint16 {
	if b := r.take(2); b != nil {
		return binary.LittleEndian.Uint16(b)
	}
	return 0
}

func (r *reader) u32() uint32 {
	if b := r.take(4); b != nil {
		return binary.LittleEndian.Uint32(b)
	}
	return 0
}

func (r *reader) u64() uint64 {
	if b := r.take(8); b != nil {
		return binary.LittleEndian.Uint64(b)
	}
	return 0
}

func (r *reader) f32() float32 {
	v := math.Float32frombits(r.u32())
	if math.IsNaN(float64(v)) || math.IsInf(float64(v), 0) {
		r.fail(ErrNonFinite, "non-finite number")
		return 0
	}
	return v
}

func (r *reader) f64() float64 {
	v := math.Float64frombits(r.u64())
	if math.IsNaN(v) || math.IsInf(v, 0) {
		r.fail(ErrNonFinite, "non-finite number")
		return 0
	}
	return v
}

// vu reads a minimal unsigned LEB128 below 2^53 (the viewer keeps ids as exact JavaScript numbers). Non-minimal encodings
// are refused so every accepted message re-encodes to the same bytes.
func (r *reader) vu() uint64 {
	var v uint64
	for i := 0; i < 8; i++ {
		c := r.u8()
		if r.err != nil {
			return 0
		}
		v |= uint64(c&0x7f) << (7 * uint(i))
		if c&0x80 == 0 {
			if i > 0 && c == 0 {
				r.fail(ErrVarint, "non-minimal varint")
				return 0
			}
			if v > 1<<53-1 {
				r.fail(ErrVarint, "varint too large")
				return 0
			}
			return v
		}
	}
	r.fail(ErrVarint, "varint too long")
	return 0
}

func (r *reader) count(limit int, what string) int {
	n := r.vu()
	if r.err == nil && n > uint64(limit) { //nolint:gosec // a cap is never negative
		r.fail(ErrCap, "%s %d over the cap %d", what, n, limit)
	}
	if r.err != nil {
		return 0
	}
	return int(n) //nolint:gosec // n is at most limit, an int
}

func (r *reader) small(limit int, what string) int {
	n := int(r.u8())
	if r.err == nil && n > limit {
		r.fail(ErrCap, "%s %d over the cap %d", what, n, limit)
	}
	if r.err != nil {
		return 0
	}
	return n
}

func (r *reader) str() string {
	n := r.count(r.lim.String, "string")
	b := r.take(n)
	if r.err != nil {
		return ""
	}
	if !utf8.Valid(b) {
		r.fail(ErrUTF8, "bad UTF-8")
		return ""
	}
	return string(b)
}

func (r *reader) hash() (h Hash) {
	copy(h[:], r.take(16))
	return h
}

func (r *reader) f32s(n int) []float32 {
	if r.err != nil || n > (len(r.b)-r.p)/4 {
		r.fail(ErrTruncated, "truncated")
		return nil
	}
	r.charge(4 * n)
	if r.err != nil {
		return nil
	}
	out := make([]float32, n)
	for i := range out {
		out[i] = r.f32()
	}
	return out
}

func (r *reader) pair() [2]float32 { return [2]float32{r.f32(), r.f32()} }

func (r *reader) rect() Rect { return Rect{r.f32(), r.f32(), r.f32(), r.f32()} }

func (r *reader) color() Color {
	space := r.u8()
	if space > SpaceExtSRGB && space != SpaceUnresolved {
		r.fail(ErrEnum, "colour space %d", space)
	}
	return Color{Space: space, R: r.f32(), G: r.f32(), B: r.f32(), A: r.f32()}
}

func (r *reader) mat() Mat {
	n := r.u8()
	if n != 6 && n != 16 {
		r.fail(ErrEnum, "matrix of %d", n)
		return nil
	}
	return Mat(r.f32s(int(n)))
}

func (r *reader) value() Value {
	switch t := r.u8(); t {
	case 0:
		return VFloat(r.f32())
	case 1:
		return VFloats(r.f32s(r.small(r.lim.Floats, "floats")))
	case 2:
		return VColor(r.color())
	case 3:
		return VHash(r.hash())
	case 4:
		return VString(r.str())
	case 5:
		return VMat(r.mat())
	case 6:
		return VNode(r.vu())
	default:
		r.fail(ErrEnum, "value type %d", t)
		return nil
	}
}

func (r *reader) params() []Param {
	n := r.small(r.lim.Params, "params")
	r.charge(n * sizeParam)
	out := make([]Param, 0, n)
	for i := 0; i < n && r.err == nil; i++ {
		out = append(out, Param{Name: r.str(), Value: r.value()})
	}
	return out
}

func (r *reader) filters() []Filter {
	n := r.small(r.lim.Filters, "filters")
	r.charge(n * sizeParam)
	out := make([]Filter, 0, n)
	for i := 0; i < n && r.err == nil; i++ {
		out = append(out, Filter{Type: r.str(), Params: r.params()})
	}
	return out
}

func (r *reader) aval() AVal {
	switch t := r.u8(); t {
	case 0:
		return AFloat(r.f32())
	case 1:
		return AFloats(r.f32s(r.small(r.lim.Floats, "floats")))
	case 2:
		return AColor(r.color())
	case 3:
		return AMat(r.mat())
	case 4:
		return AHash(r.hash())
	case 5:
		b := r.u8()
		if b > 1 {
			r.fail(ErrEnum, "bool %d", b)
		}
		return ABool(b == 1)
	default:
		r.fail(ErrEnum, "animation value type %d", t)
		return nil
	}
}

func (r *reader) timing() Timing {
	switch t := r.u8(); t {
	case 0:
		return Timing{}
	case 1:
		tm := Timing{Cubic: true, C: [4]float32{r.f32(), r.f32(), r.f32(), r.f32()}}
		// the bezier solver takes x as time: both control points' x within [0,1] (y may overshoot)
		if tm.C[0] < 0 || tm.C[0] > 1 || tm.C[2] < 0 || tm.C[2] > 1 {
			r.fail(ErrShape, "timing control x %g, %g out of [0,1]", tm.C[0], tm.C[2])
		}
		return tm
	default:
		r.fail(ErrEnum, "timing %d", t)
		return Timing{}
	}
}

func (r *reader) basic() Basic {
	present := r.u8()
	if present > 7 {
		r.fail(ErrEnum, "basic values %d", present)
	}
	var b Basic
	if present&1 != 0 {
		b.From = r.aval()
	}
	if present&2 != 0 {
		b.To = r.aval()
	}
	if present&4 != 0 {
		b.By = r.aval()
	}
	b.Timing = r.timing()
	return b
}

// minNormal32 is the smallest normal float32 (2^-126): below it a spring's ratios lose their precision or divide by zero.
const minNormal32 = 0x1p-126

// springRatioMin and springRatioMax bound a spring's stiffness over its mass, as float32s (stq_anim1: a sane ratio).
const (
	springRatioMin float32 = 1e-6
	springRatioMax float32 = 1e8
)

// maxShippedKeyframes is stq_anim1's bound on a keyframe animation's values (at least 1), key times and timing functions.
const maxShippedKeyframes = 64

// keyframeShape holds a keyframe animation to the guest reader's rules (stq_anim1): 1 to 64 values, at most 64 key times and
// 64 timing functions, key times within [0,1] and never decreasing. That the key times' and timing functions' counts fit the
// values is not a wire rule (the reader does not check it; FLS1.md 5.4): a viewer uses either list only when its count fits.
func (r *reader) keyframeShape(k *Keyframe) {
	if r.err != nil {
		return
	}
	if len(k.Values) == 0 || len(k.Values) > maxShippedKeyframes || len(k.KeyTimes) > maxShippedKeyframes ||
		len(k.Timings) > maxShippedKeyframes {
		r.fail(ErrShape, "keyframes %d, key times %d, timing functions %d: a tap ships 1 to %d values and at most %d of each",
			len(k.Values), len(k.KeyTimes), len(k.Timings), maxShippedKeyframes, maxShippedKeyframes)
		return
	}
	prev := float32(0)
	for i, t := range k.KeyTimes {
		if t < 0 || t > 1 || t < prev {
			r.fail(ErrShape, "key time %d is %g: key times run from 0 to 1 and never decrease", i, t)
			return
		}
		prev = t
	}
}

func (r *reader) anim(depth int) Animation {
	if depth > r.lim.AnimDepth {
		r.fail(ErrCap, "animation nesting over the cap %d", r.lim.AnimDepth)
		return Animation{}
	}
	kind := r.u8()
	a := Animation{BeginTime: r.f64(), Duration: r.f32(), Speed: r.f32(), TimeOffset: r.f64(), RepeatCount: r.f32(),
		RepeatDuration: r.f32(), Flags: r.u8(), FillMode: r.u8(), KeyPath: r.str()}
	if a.FillMode > 3 {
		r.fail(ErrEnum, "fill mode %d", a.FillMode)
	}
	if a.Flags > 31 {
		r.fail(ErrEnum, "animation flags %d", a.Flags)
	}
	switch kind {
	case AnimBasic:
		a.Body = r.basic()
	case AnimSpring:
		s := Spring{Basic: r.basic(), Mass: r.f32(), Stiffness: r.f32(), Damping: r.f32(), InitialVelocity: r.f32()}
		over := r.u8()
		if over > 1 {
			r.fail(ErrEnum, "bool %d", over)
		}
		s.AllowsOverdamping = over == 1
		s.SettlingDuration = r.f32()
		// the oscillator divides by mass and stiffness (ω₀ = √(k/m), ζ = c / 2√(km)): each a normal positive float32; damping
		// is 0 (undamped, valid Core Animation) or such a float32, as the guest's reader checks (stq_anim1)
		for _, v := range [...]struct {
			name string
			v    float32
			zero bool
		}{{"mass", s.Mass, false}, {"stiffness", s.Stiffness, false}, {"damping", s.Damping, true}} {
			if (!(v.v >= minNormal32) || v.v > math.MaxFloat32) && !(v.zero && v.v == 0) {
				r.fail(ErrShape, "spring %s %g is not a normal positive number", v.name, v.v)
			}
		}
		// stiffness over mass within [1e-6, 1e8], as float32s (stq_anim1)
		if ratio := s.Stiffness / s.Mass; r.err == nil && !(ratio >= springRatioMin && ratio <= springRatioMax) {
			r.fail(ErrShape, "spring stiffness/mass %g is not in [1e-6, 1e8]", ratio)
		}
		a.Body = s
	case AnimKeyframe:
		k := Keyframe{Calc: r.u8()}
		if k.Calc > 4 {
			r.fail(ErrEnum, "calculation mode %d", k.Calc)
		}
		n := r.count(r.lim.Keyframes, "keyframes")
		r.charge(n * sizeAVal)
		k.Values = make([]AVal, 0, min(n, len(r.b)-r.p))
		for i := 0; i < n && r.err == nil; i++ {
			k.Values = append(k.Values, r.aval())
		}
		k.KeyTimes = r.f32s(r.count(r.lim.Keyframes, "key times"))
		nt := r.count(r.lim.Keyframes, "timing functions")
		r.charge(nt * sizeAVal)
		k.Timings = make([]Timing, 0, min(nt, len(r.b)-r.p))
		for i := 0; i < nt && r.err == nil; i++ {
			k.Timings = append(k.Timings, r.timing())
		}
		r.keyframeShape(&k)
		k.Path = r.hash()
		k.RotationMode = r.u8()
		if k.RotationMode > 2 {
			r.fail(ErrEnum, "rotation mode %d", k.RotationMode)
		}
		a.Body = k
	case AnimGroup:
		n := r.count(r.lim.GroupChildren, "group children")
		r.charge(n * sizeAnim)
		g := Group{Children: make([]Animation, 0, min(n, (len(r.b)-r.p)/minAnimBytes))}
		for i := 0; i < n && r.err == nil; i++ {
			g.Children = append(g.Children, r.anim(depth+1))
		}
		a.Body = g
	case AnimTransition:
		t := Transition{Type: r.str(), Subtype: r.str(), StartProgress: r.f32(), EndProgress: r.f32(), Filter: r.filters()}
		r.shippedFilters(t.Filter)
		a.Body = t
	case AnimMatchProperty:
		m := MatchProperty{SourceNode: r.vu(), SourceCtx: r.vu()}
		n := r.small(r.lim.Params, "match keys")
		r.charge(n * sizeParam)
		m.Keys = make([]string, 0, n)
		for i := 0; i < n && r.err == nil; i++ {
			m.Keys = append(m.Keys, r.str())
		}
		m.Flags = r.u8()
		a.Body = m
	case AnimMatchMove:
		m := MatchMove{SourceNode: r.vu(), SourceCtx: r.vu()}
		n := r.count(r.lim.Floats, "points")
		r.charge(8 * n)
		if n > (len(r.b)-r.p)/8 {
			r.fail(ErrTruncated, "truncated")
		}
		for i := 0; i < n && r.err == nil; i++ {
			m.Points = append(m.Points, r.pair())
		}
		m.Flags = r.u8()
		a.Body = m
	default:
		r.fail(ErrEnum, "animation kind %d", kind)
	}
	return a
}

func (r *reader) checkImage(w, h uint64, format uint8) {
	if r.err != nil {
		return
	}
	switch {
	case w < 1 || h < 1:
		r.fail(ErrShape, "image %dx%d", w, h)
	case w > r.lim.ImageSide || h > r.lim.ImageSide:
		r.fail(ErrCap, "image %dx%d over the side cap %d", w, h, r.lim.ImageSide)
	case w*h > r.lim.ImagePixels:
		r.fail(ErrCap, "image %dx%d over the pixel cap %d", w, h, r.lim.ImagePixels)
	}
	if format > FormatRGBA16 {
		r.fail(ErrEnum, "image format %d", format)
	}
}

func (r *reader) contents() Contents {
	c := Contents{Kind: r.u8()}
	switch c.Kind {
	case 0:
		return c
	case 1:
		c.Hash, c.W, c.H, c.Format = r.hash(), r.vu(), r.vu(), r.u8()
		r.checkImage(c.W, c.H, c.Format)
	case 2:
		c.SurfaceID, c.W, c.H = r.vu(), r.vu(), r.vu()
	default:
		r.fail(ErrEnum, "contents kind %d", c.Kind)
		return c
	}
	c.Scale, c.Rect, c.Center = r.f32(), r.rect(), r.rect()
	c.Gravity, c.MinFilter, c.MagFilter, c.Flags = r.u8(), r.u8(), r.u8(), r.u8()
	if c.Gravity > 11 || c.MinFilter > 2 || c.MagFilter > 2 {
		r.fail(ErrEnum, "contents gravity or filter")
	}
	return c
}

func (r *reader) props(id uint64) PropsOp {
	p := PropsOp{ID: id, Groups: r.vu()}
	if p.Groups >= 1<<GroupCount {
		r.fail(ErrGroup, "unknown property group in mask %#x", p.Groups)
		return p
	}
	if p.Has(GBounds) {
		p.Bounds = r.rect()
	}
	if p.Has(GPosition) {
		p.Position = r.pair()
	}
	if p.Has(GAnchor) {
		p.Anchor = r.pair()
	}
	if p.Has(GZ) {
		p.Z = r.f32()
	}
	if p.Has(GTransform) {
		p.Transform = r.mat()
	}
	if p.Has(GSublayerTransform) {
		p.SublayerTransform = r.mat()
	}
	if p.Has(GOpacity) {
		p.Opacity = r.f32()
	}
	if p.Has(GFlags) {
		p.Flags = r.vu()
	}
	if p.Has(GCorners) {
		p.Corners.Mode = r.u8()
		switch p.Corners.Mode {
		case 0:
			p.Corners.Radius = r.f32()
		case 1:
			for i := range p.Corners.Radii {
				p.Corners.Radii[i] = r.f32()
			}
		default:
			r.fail(ErrEnum, "corner mode %d", p.Corners.Mode)
		}
		p.Corners.Masked, p.Corners.Curve = r.u8(), r.u8()
	}
	if p.Has(GBackground) {
		p.Background = r.color()
	}
	if p.Has(GBorder) {
		p.BorderWidth, p.BorderColor = r.f32(), r.color()
	}
	if p.Has(GShadow) {
		p.Shadow = Shadow{Color: r.color(), Opacity: r.f32(), Radius: r.f32(), DX: r.f32(), DY: r.f32(), Path: r.hash()}
	}
	if p.Has(GMask) {
		p.MaskNode = r.vu()
	}
	if p.Has(GContents) {
		p.Contents = r.contents()
	}
	if p.Has(GTint) {
		n := r.small(2, "tints")
		for i := 0; i < n && r.err == nil; i++ {
			p.Tint = append(p.Tint, Tint{Role: r.u8(), Color: r.color()})
		}
	}
	if p.Has(GFilters) {
		p.Filters = r.filters()
		r.shippedFilters(p.Filters)
	}
	if p.Has(GBackgroundFilters) {
		p.BackgroundFilters = r.filters()
		r.shippedFilters(p.BackgroundFilters)
	}
	if p.Has(GCompositingFilter) {
		p.CompositingFilter = r.filters()
		if len(p.CompositingFilter) > 1 {
			r.fail(ErrCap, "compositing filters %d", len(p.CompositingFilter))
		}
		r.shippedBlend(p.CompositingFilter)
	}
	if p.Has(GShape) {
		s := Shape{Path: r.hash(), Fill: r.color(), Stroke: r.color(), LineWidth: r.f32(), StrokeStart: r.f32(), StrokeEnd: r.f32(),
			FillRule: r.u8(), Cap: r.u8(), Join: r.u8(), MiterLimit: r.f32()}
		s.Dashes = r.f32s(r.small(r.lim.Dashes, "dashes"))
		s.DashPhase = r.f32()
		p.Shape = s
	}
	if p.Has(GGradient) {
		g := Gradient{Type: r.u8()}
		if g.Type > 2 {
			r.fail(ErrEnum, "gradient type %d", g.Type)
		}
		n := r.small(r.lim.GradientStops, "gradient stops")
		for i := 0; i < n && r.err == nil; i++ {
			g.Stops = append(g.Stops, GradientStop{Color: r.color(), Location: r.f32()})
		}
		g.Start, g.End = r.pair(), r.pair()
		p.Gradient = g
	}
	if p.Has(GTiming) {
		p.Timing = NodeTiming{BeginTime: r.f64(), Speed: r.f32(), TimeOffset: r.f64()}
	}
	if p.Has(GName) {
		p.Name = r.str()
	}
	if p.Has(GHostCtx) {
		p.HostCtx = r.vu()
	}
	if p.Has(GTile) {
		p.Tile = TileRef{TileID: r.vu(), Space: r.u8(), Rect: r.rect()}
		if p.Tile.Space > 1 {
			r.fail(ErrEnum, "tile space %d", p.Tile.Space)
		}
	}
	if p.Has(GUnsupported) {
		n := r.small(r.lim.Unsupported, "unsupported list")
		for i := 0; i < n && r.err == nil; i++ {
			p.Unsupported = append(p.Unsupported, r.str())
		}
	}
	if p.Has(GReplicator) {
		p.Replicator = Replicator{Count: r.vu(), InstanceTransform: r.mat(), InstanceDelay: r.f64(), InstanceColor: r.color(),
			Delta: [4]float32{r.f32(), r.f32(), r.f32(), r.f32()}}
		if p.Replicator.Count > r.lim.Replicas {
			r.fail(ErrCap, "replicator count %d over the cap %d", p.Replicator.Count, r.lim.Replicas)
		}
	}
	if p.Has(GBackdrop) {
		p.Backdrop = Backdrop{Group: r.str(), Scale: r.f32(), Flags: r.u8()}
		r.shippedBackdrop(&p.Backdrop)
	}
	if p.Has(GPortal) {
		p.Portal = Portal{Source: r.vu(), Flags: r.u8()}
	}
	if p.Has(GSDF) {
		p.SDF = SDF{Shape: r.str(), Params: r.params()}
	}
	if p.Has(GWaits) {
		p.Waits = r.contents()
	}
	if p.Has(GMesh) {
		p.Mesh = r.mesh()
	}
	if p.Has(GFilters2) {
		p.Filters2 = r.filters()
		r.fullFilters(p.Filters2)
	}
	if p.Has(GContentsTransform) {
		for i := range p.ContentsTransform {
			x := r.f32()
			if x < -maxPlace || x > maxPlace {
				r.fail(ErrShape, "contentsTransform %g is past %g", x, float32(maxPlace))
			}
			p.ContentsTransform[i] = x
		}
	}
	return p
}

// maxPlace is as far as the tap says a place (STQ_POINT_MAX in scene_tap_qc.h).
const maxPlace = 1e6

// mesh is a grid's lines: 2 to meshLines each way, from 0 to 1 and never going back, in both places.
func (r *reader) mesh() Mesh {
	nx := r.u8()
	if nx == 0 {
		return Mesh{}
	}
	ny := r.u8()
	if nx < 2 || ny < 2 || nx > meshLines || ny > meshLines {
		r.fail(ErrShape, "a mesh of %d x %d lines", nx, ny)
		return Mesh{}
	}
	return Mesh{X: r.lines(int(nx)), Y: r.lines(int(ny))}
}

func (r *reader) lines(n int) [][2]float32 {
	ls := make([][2]float32, n)
	for i := range ls {
		ls[i] = r.pair()
	}
	for k := range 2 {
		if r.err == nil && (ls[0][k] != 0 || ls[n-1][k] != 1) {
			r.fail(ErrShape, "a mesh's lines go from %g to %g", ls[0][k], ls[n-1][k])
		}
		for i := 1; i < n && r.err == nil; i++ {
			if ls[i][k] < ls[i-1][k] {
				r.fail(ErrShape, "a mesh's line %d is before the last", i)
			}
		}
	}
	return ls
}

var verbFloats = [5]int{2, 2, 4, 6, 0}

func (r *reader) path() PathOp {
	p := PathOp{Hash: r.hash()}
	nv := r.count(r.lim.PathVerbs, "path verbs")
	verbs := r.take(nv)
	need := 0
	for _, v := range verbs {
		if v > 4 {
			r.fail(ErrEnum, "path verb %d", v)
			return p
		}
		need += verbFloats[v]
	}
	p.Verbs = append([]byte(nil), verbs...)
	nf := r.count(r.lim.PathVerbs*6, "path floats")
	if r.err == nil && nf != need {
		r.fail(ErrShape, "path floats %d, verbs need %d", nf, need)
	}
	p.Floats = r.f32s(nf)
	return p
}

func (r *reader) ops() []Op {
	n := r.count(r.lim.Ops, "ops")
	r.charge(16 * n)
	// Every op is at least 2 bytes: never reserve more than the bytes left can hold.
	ops := make([]Op, 0, min(n, (len(r.b)-r.p)/2))
	for i := 0; i < n && r.err == nil; i++ {
		code := r.u8()
		switch code {
		case OpProps:
			r.charge(sizeProps)
		case OpAnim:
			r.charge(sizeAnim)
		default:
			r.charge(sizeOp)
		}
		switch code {
		case OpCtx:
			ops = append(ops, CtxOp{Ctx: r.vu(), Root: r.vu()})
		case OpCtxDrop:
			ops = append(ops, CtxDropOp{Ctx: r.vu()})
		case OpNode:
			o := NodeOp{ID: r.vu(), Kind: r.u8(), Ctx: r.vu()}
			if o.Kind >= KindCount {
				r.fail(ErrEnum, "node kind %d", o.Kind)
			}
			ops = append(ops, o)
		case OpDrop:
			ops = append(ops, DropOp{ID: r.vu()})
		case OpKids:
			o := KidsOp{ID: r.vu()}
			k := r.count(r.lim.Kids, "kids")
			r.charge(8 * k)
			o.Kids = make([]uint64, 0, min(k, len(r.b)-r.p))
			for j := 0; j < k && r.err == nil; j++ {
				o.Kids = append(o.Kids, r.vu())
			}
			ops = append(ops, o)
		case OpProps:
			ops = append(ops, r.props(r.vu()))
		case OpPath:
			ops = append(ops, r.path())
		case OpAnim:
			ops = append(ops, AnimOp{ID: r.vu(), Key: r.str(), Anim: r.anim(0)})
		case OpUnanim:
			ops = append(ops, UnanimOp{ID: r.vu(), Key: r.str()})
		default:
			r.fail(ErrOpcode, "opcode %#x", code)
		}
	}
	return ops
}

// trailing reads a field a minor version appended at the end of a message. Absent means 0, and a present 0 is refused, so
// each value has one encoding.
func (r *reader) trailing() uint64 {
	if r.err != nil || r.p == len(r.b) {
		return 0
	}
	v := r.vu()
	if r.err == nil && v == 0 {
		r.fail(ErrTrailing, "an appended field of 0 must be left out")
	}
	return v
}

func (r *reader) rest() []byte { return append([]byte(nil), r.take(len(r.b)-r.p)...) }

// Decode reads one message: tag + payload, without the length prefix. Trailing bytes are an error.
func Decode(b []byte, lim *Limits) (Message, error) {
	if lim == nil {
		lim = &DefaultLimits
	}
	if len(b) < 1 {
		return nil, formatErr(ErrTruncated, "empty message")
	}
	if len(b) > lim.FrameBytes {
		return nil, formatErr(ErrCap, "message of %d bytes over the cap %d", len(b), lim.FrameBytes)
	}
	r := &reader{b: b, p: 1, lim: lim}
	var m Message
	switch tag := Tag(b[0]); tag {
	case TagHello:
		h := Hello{Major: r.u16(), Minor: r.u16(), Width: r.f32(), Height: r.f32(), Scale: r.f32(), Media: r.f64(), MonoNS: r.u64(),
			Features: r.vu(), Device: r.str()}
		if r.err == nil && h.Major != Major {
			r.fail(ErrVersion, "major version %d", h.Major)
		}
		if !(h.Width > 0 && h.Height > 0 && h.Width <= 16384 && h.Height <= 16384) || !(h.Scale > 0 && h.Scale <= 8) {
			r.fail(ErrShape, "display size")
		}
		h.Inputs = r.trailing()
		m = h
	case TagSnapshot:
		m = Snapshot{Seq: r.u32(), Media: r.f64(), DisplayCtx: r.vu(), Ops: r.ops()}
	case TagCommit:
		m = Commit{Seq: r.u32(), Media: r.f64(), Ops: r.ops()}
	case TagClock:
		c := Clock{Media: r.f64(), MonoNS: r.u64(), TimeScale: r.f32()}
		if !(c.TimeScale >= 0 && c.TimeScale <= 64) {
			r.fail(ErrEnum, "time scale")
		}
		if o := r.trailing(); o > uint64(PortraitUpsideDown) {
			r.fail(ErrEnum, "orientation %d", o)
		} else {
			c.Orientation = uint8(o)
		}
		m = c
	case TagTile:
		t := Tile{TileID: r.vu(), Media: r.f64(), Codec: r.u8()}
		switch t.Codec {
		case CodecPNG, CodecJPEG, CodecH264:
		case CodecRaw:
			t.W, t.H = r.vu(), r.vu()
			r.checkImage(t.W, t.H, FormatRGBA8)
		default:
			r.fail(ErrEnum, "tile codec %d", t.Codec)
		}
		t.Bytes = r.rest()
		if r.err == nil && t.Codec == CodecRaw && uint64(len(t.Bytes)) != t.W*t.H*4 {
			r.fail(ErrShape, "tile size")
		}
		m = t
	case TagImage:
		im := Image{Hash: r.hash(), Format: r.u8(), W: r.vu(), H: r.vu()}
		r.checkImage(im.W, im.H, im.Format)
		im.Bytes = r.rest()
		m = im
	case TagRawImage:
		im := RawImage{Hash: r.hash(), Format: r.u8(), W: r.vu(), H: r.vu()}
		r.checkImage(im.W, im.H, im.Format)
		im.Pixels = r.rest()
		if r.err == nil && uint64(len(im.Pixels)) != im.W*im.H*uint64(BytesPerPixel(im.Format)) { //nolint:gosec // 1, 4 or 8
			r.fail(ErrShape, "raw image size")
		}
		m = im
	case TagBye:
		m = Bye{Reason: r.str()}
	case TagPong:
		m = Pong{ID: r.u32(), ViewerTime: r.f64(), Media: r.f64()}
	case TagInputAck:
		a := InputAck{InputSeq: r.vu(), Media: r.f64(), Status: r.u8()}
		if a.Status > AckDropped {
			r.fail(ErrEnum, "ack status %d", a.Status)
		}
		m = a
	case TagFeatures:
		m = Features{Bits: r.vu()}
	case TagResync:
		m = Resync{LastSeq: r.u32(), Why: r.str()}
	case TagTouch:
		t := Touch{Phase: r.u8(), Finger: r.u8(), X: r.f32(), Y: r.f32(), ViewerTime: r.f64()}
		if t.Phase > TouchCancelled || t.Finger > 9 {
			r.fail(ErrEnum, "touch phase or finger")
		}
		t.InputSeq = r.trailing()
		m = t
	case TagKey:
		k := Key{}
		down := r.u8()
		if down > 1 {
			r.fail(ErrEnum, "bool %d", down)
		}
		k.Down, k.Name = down == 1, r.str()
		k.InputSeq = r.trailing()
		m = k
	case TagText:
		m = Text{Text: r.str(), InputSeq: r.trailing()}
	case TagButton:
		bt := Button{Button: r.u8(), Action: r.u8(), InputSeq: r.trailing()}
		if bt.Button >= ButtonCount || bt.Action >= ActionCount {
			r.fail(ErrEnum, "button %d action %d", bt.Button, bt.Action)
		}
		m = bt
	case TagRotate:
		ro := Rotate{Orientation: r.u8(), InputSeq: r.trailing()}
		if ro.Orientation > PortraitUpsideDown {
			r.fail(ErrEnum, "orientation %d", ro.Orientation)
		}
		m = ro
	case TagPing:
		m = Ping{ID: r.u32(), ViewerTime: r.f64()}
	default:
		return nil, formatErr(ErrTag, "tag %#x", uint8(tag))
	}
	if r.err == nil && r.p != len(r.b) {
		r.fail(ErrTrailing, "%d trailing bytes", len(r.b)-r.p)
	}
	if r.err != nil {
		return nil, r.err
	}
	return m, nil
}
