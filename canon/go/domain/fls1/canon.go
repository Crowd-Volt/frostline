package fls1

import (
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"strconv"
)

// Canonical is the golden view of a message (docs/scene/FLS1.md, appendix A): one JSON object, keys in a fixed order, every
// field of the wire present, f32 values in their shortest float32 spelling and f64 in their shortest float64 spelling, hashes
// as 32 lowercase hex digits. The viewer's tests read the same goldens.
func Canonical(m Message) []byte {
	j := &jw{}
	j.open()
	switch x := m.(type) {
	case Hello:
		j.s("tag", "HELLO").u("major", uint64(x.Major)).u("minor", uint64(x.Minor)).f("width", x.Width).f("height", x.Height).
			f("scale", x.Scale).d("media", x.Media).u("mono_ns", x.MonoNS).u("features", x.Features).s("device", x.Device).
			u("inputs", x.Inputs)
	case Snapshot:
		j.s("tag", "SNAPSHOT").u("seq", uint64(x.Seq)).d("media", x.Media).u("display_ctx", x.DisplayCtx)
		j.ops(x.Ops)
	case Commit:
		j.s("tag", "COMMIT").u("seq", uint64(x.Seq)).d("media", x.Media)
		j.ops(x.Ops)
	case Clock:
		j.s("tag", "CLOCK").d("media", x.Media).u("mono_ns", x.MonoNS).f("time_scale", x.TimeScale).u("orientation", uint64(x.Orientation))
	case Tile:
		j.s("tag", "TILE").u("tile_id", x.TileID).d("media", x.Media).u("codec", uint64(x.Codec)).u("w", x.W).u("h", x.H).
			bytes("bytes", x.Bytes)
	case Image:
		j.s("tag", "IMAGE").h("hash", x.Hash).u("format", uint64(x.Format)).u("w", x.W).u("h", x.H).bytes("bytes", x.Bytes)
	case RawImage:
		j.s("tag", "RAWIMAGE").h("hash", x.Hash).u("format", uint64(x.Format)).u("w", x.W).u("h", x.H).bytes("pixels", x.Pixels)
	case Bye:
		j.s("tag", "BYE").s("reason", x.Reason)
	case Pong:
		j.s("tag", "PONG").u("id", uint64(x.ID)).d("viewer_time", x.ViewerTime).d("media", x.Media)
	case InputAck:
		j.s("tag", "INPUTACK").u("input_seq", x.InputSeq).d("media", x.Media).u("status", uint64(x.Status))
	case Features:
		j.s("tag", "FEATURES").u("features", x.Bits)
	case Resync:
		j.s("tag", "RESYNC").u("last_seq", uint64(x.LastSeq)).s("why", x.Why)
	case Touch:
		j.s("tag", "TOUCH").u("phase", uint64(x.Phase)).u("finger", uint64(x.Finger)).f("x", x.X).f("y", x.Y).
			d("viewer_time", x.ViewerTime).u("input_seq", x.InputSeq)
	case Key:
		j.s("tag", "KEY").bo("down", x.Down).s("key", x.Name).u("input_seq", x.InputSeq)
	case Text:
		j.s("tag", "TEXT").s("text", x.Text).u("input_seq", x.InputSeq)
	case Button:
		j.s("tag", "BUTTON").u("button", uint64(x.Button)).u("action", uint64(x.Action)).u("input_seq", x.InputSeq)
	case Rotate:
		j.s("tag", "ROTATE").u("orientation", uint64(x.Orientation)).u("input_seq", x.InputSeq)
	case Ping:
		j.s("tag", "PING").u("id", uint64(x.ID)).d("viewer_time", x.ViewerTime)
	}
	j.close()
	return j.b
}

// jw writes one JSON object with keys in call order.
type jw struct {
	b     []byte
	first bool
}

func (j *jw) open()  { j.b = append(j.b, '{'); j.first = true }
func (j *jw) close() { j.b = append(j.b, '}'); j.first = false }

func (j *jw) key(k string) {
	if !j.first {
		j.b = append(j.b, ',')
	}
	j.first = false
	j.b = strconv.AppendQuote(j.b, k)
	j.b = append(j.b, ':')
}

func (j *jw) s(k, v string) *jw {
	j.key(k)
	q, _ := json.Marshal(v) // a string always marshals
	j.b = append(j.b, q...)
	return j
}

func (j *jw) u(k string, v uint64) *jw { j.key(k); j.b = strconv.AppendUint(j.b, v, 10); return j }
func (j *jw) f(k string, v float32) *jw {
	j.key(k)
	j.f32(v)
	return j
}
func (j *jw) d(k string, v float64) *jw {
	j.key(k)
	j.b = strconv.AppendFloat(j.b, v, 'g', -1, 64)
	return j
}
func (j *jw) bo(k string, v bool) *jw { j.key(k); j.b = strconv.AppendBool(j.b, v); return j }
func (j *jw) h(k string, v Hash) *jw  { return j.s(k, hex.EncodeToString(v[:])) }
func (j *jw) f32(v float32)           { j.b = strconv.AppendFloat(j.b, float64(v), 'g', -1, 32) }

// bytes names a payload by its length and SHA-256 prefix, not its content: goldens stay small.
func (j *jw) bytes(k string, v []byte) {
	j.key(k)
	j.b = append(j.b, '"')
	j.b = strconv.AppendInt(j.b, int64(len(v)), 10)
	j.b = append(j.b, ':')
	sum := sha256Prefix(v)
	j.b = append(j.b, sum...)
	j.b = append(j.b, '"')
}

func (j *jw) fs(k string, v []float32) *jw {
	j.key(k)
	j.b = append(j.b, '[')
	for i, x := range v {
		if i > 0 {
			j.b = append(j.b, ',')
		}
		j.f32(x)
	}
	j.b = append(j.b, ']')
	return j
}

func (j *jw) us(k string, v []uint64) *jw {
	j.key(k)
	j.b = append(j.b, '[')
	for i, x := range v {
		if i > 0 {
			j.b = append(j.b, ',')
		}
		j.b = strconv.AppendUint(j.b, x, 10)
	}
	j.b = append(j.b, ']')
	return j
}

func (j *jw) strs(k string, v []string) *jw {
	j.key(k)
	j.b = append(j.b, '[')
	for i, x := range v {
		if i > 0 {
			j.b = append(j.b, ',')
		}
		q, _ := json.Marshal(x)
		j.b = append(j.b, q...)
	}
	j.b = append(j.b, ']')
	return j
}

// obj writes key: {...} with fill inside.
func (j *jw) obj(k string, fill func()) *jw {
	j.key(k)
	j.open()
	fill()
	j.close()
	return j
}

// list writes key: [ {...}, ... ].
func (j *jw) list(k string, n int, fill func(i int)) {
	j.key(k)
	j.b = append(j.b, '[')
	for i := 0; i < n; i++ {
		if i > 0 {
			j.b = append(j.b, ',')
		}
		j.open()
		fill(i)
		j.close()
	}
	j.b = append(j.b, ']')
}

func (j *jw) color(k string, c Color) *jw {
	return j.obj(k, func() { j.u("space", uint64(c.Space)).f("r", c.R).f("g", c.G).f("b", c.B).f("a", c.A) })
}

func (j *jw) value(k string, v Value) {
	switch x := v.(type) {
	case VFloat:
		j.obj(k, func() { j.f("f32", float32(x)) })
	case VFloats:
		j.obj(k, func() { j.fs("f32s", x) })
	case VColor:
		j.obj(k, func() { j.color("color", Color(x)) })
	case VHash:
		j.obj(k, func() { j.h("hash", Hash(x)) })
	case VString:
		j.obj(k, func() { j.s("str", string(x)) })
	case VMat:
		j.obj(k, func() { j.fs("mat", x) })
	case VNode:
		j.obj(k, func() { j.u("node", uint64(x)) })
	case nil:
	}
}

func (j *jw) params(k string, ps []Param) {
	j.list(k, len(ps), func(i int) { j.s("name", ps[i].Name); j.value("value", ps[i].Value) })
}

func (j *jw) filters(k string, fs []Filter) {
	j.list(k, len(fs), func(i int) { j.s("type", fs[i].Type); j.params("params", fs[i].Params) })
}

func (j *jw) aval(k string, v AVal) {
	switch x := v.(type) {
	case AFloat:
		j.obj(k, func() { j.f("f32", float32(x)) })
	case AFloats:
		j.obj(k, func() { j.fs("f32s", x) })
	case AColor:
		j.obj(k, func() { j.color("color", Color(x)) })
	case AMat:
		j.obj(k, func() { j.fs("mat", x) })
	case AHash:
		j.obj(k, func() { j.h("hash", Hash(x)) })
	case ABool:
		j.obj(k, func() { j.bo("bool", bool(x)) })
	case nil:
	}
}

func (j *jw) timing(k string, t Timing) {
	if !t.Cubic {
		j.s(k, "linear")
		return
	}
	j.fs(k, t.C[:])
}

func (j *jw) basic(b *Basic) {
	if b.From != nil {
		j.aval("from", b.From)
	}
	if b.To != nil {
		j.aval("to", b.To)
	}
	if b.By != nil {
		j.aval("by", b.By)
	}
	j.timing("timing", b.Timing)
}

func (j *jw) anim(a *Animation) {
	kind := uint64(255)
	if a.Body != nil {
		kind = uint64(a.Body.animKind())
	}
	j.u("kind", kind).d("begin_time", a.BeginTime).f("duration", a.Duration).f("speed", a.Speed).d("time_offset", a.TimeOffset).
		f("repeat_count", a.RepeatCount).f("repeat_duration", a.RepeatDuration).u("flags", uint64(a.Flags)).
		u("fill_mode", uint64(a.FillMode)).s("key_path", a.KeyPath)
	switch b := a.Body.(type) {
	case Basic:
		j.basic(&b)
	case Spring:
		j.basic(&b.Basic)
		j.f("mass", b.Mass).f("stiffness", b.Stiffness).f("damping", b.Damping).f("initial_velocity", b.InitialVelocity).
			bo("allows_overdamping", b.AllowsOverdamping).f("settling_duration", b.SettlingDuration)
	case Keyframe:
		j.u("calc", uint64(b.Calc))
		j.list("values", len(b.Values), func(i int) { j.aval("v", b.Values[i]) })
		j.fs("key_times", b.KeyTimes)
		j.list("timings", len(b.Timings), func(i int) { j.timing("t", b.Timings[i]) })
		j.h("path", b.Path).u("rotation_mode", uint64(b.RotationMode))
	case Group:
		j.list("children", len(b.Children), func(i int) { j.anim(&b.Children[i]) })
	case Transition:
		j.s("type", b.Type).s("subtype", b.Subtype).f("start_progress", b.StartProgress).f("end_progress", b.EndProgress)
		j.filters("filter", b.Filter)
	case MatchProperty:
		j.u("source_node", b.SourceNode).u("source_ctx", b.SourceCtx).strs("keys", b.Keys).u("match_flags", uint64(b.Flags))
	case MatchMove:
		j.u("source_node", b.SourceNode).u("source_ctx", b.SourceCtx)
		flat := make([]float32, 0, 2*len(b.Points))
		for _, p := range b.Points {
			flat = append(flat, p[0], p[1])
		}
		j.fs("points", flat).u("move_flags", uint64(b.Flags))
	case nil:
	}
}

func (j *jw) props(p *PropsOp) {
	j.u("id", p.ID).u("groups", p.Groups)
	if p.Has(GBounds) {
		j.fs("bounds", p.Bounds[:])
	}
	if p.Has(GPosition) {
		j.fs("position", p.Position[:])
	}
	if p.Has(GAnchor) {
		j.fs("anchor", p.Anchor[:])
	}
	if p.Has(GZ) {
		j.f("z_position", p.Z)
	}
	if p.Has(GTransform) {
		j.fs("transform", p.Transform)
	}
	if p.Has(GSublayerTransform) {
		j.fs("sublayer_transform", p.SublayerTransform)
	}
	if p.Has(GOpacity) {
		j.f("opacity", p.Opacity)
	}
	if p.Has(GFlags) {
		j.u("flags", p.Flags)
	}
	if p.Has(GCorners) {
		c := p.Corners
		j.obj("corners", func() {
			j.u("mode", uint64(c.Mode))
			if c.Mode == 1 {
				j.fs("radii", c.Radii[:])
			} else {
				j.f("radius", c.Radius)
			}
			j.u("masked", uint64(c.Masked)).u("curve", uint64(c.Curve))
		})
	}
	if p.Has(GBackground) {
		j.color("background", p.Background)
	}
	if p.Has(GBorder) {
		j.obj("border", func() { j.f("width", p.BorderWidth).color("color", p.BorderColor) })
	}
	if p.Has(GShadow) {
		s := p.Shadow
		j.obj("shadow", func() {
			j.color("color", s.Color).f("opacity", s.Opacity).f("radius", s.Radius).f("dx", s.DX).f("dy", s.DY).h("path", s.Path)
		})
	}
	if p.Has(GMask) {
		j.u("mask", p.MaskNode)
	}
	if p.Has(GContents) {
		j.contents("contents", &p.Contents)
	}
	if p.Has(GTint) {
		j.list("tint", len(p.Tint), func(i int) { j.u("role", uint64(p.Tint[i].Role)).color("color", p.Tint[i].Color) })
	}
	if p.Has(GFilters) {
		j.filters("filters", p.Filters)
	}
	if p.Has(GBackgroundFilters) {
		j.filters("background_filters", p.BackgroundFilters)
	}
	if p.Has(GCompositingFilter) {
		j.filters("compositing_filter", p.CompositingFilter)
	}
	if p.Has(GShape) {
		s := p.Shape
		j.obj("shape", func() {
			j.h("path", s.Path).color("fill", s.Fill).color("stroke", s.Stroke).f("line_width", s.LineWidth).
				f("stroke_start", s.StrokeStart).f("stroke_end", s.StrokeEnd).u("fill_rule", uint64(s.FillRule)).
				u("cap", uint64(s.Cap)).u("join", uint64(s.Join)).f("miter_limit", s.MiterLimit).fs("dashes", s.Dashes).
				f("dash_phase", s.DashPhase)
		})
	}
	if p.Has(GGradient) {
		g := p.Gradient
		j.obj("gradient", func() {
			j.u("type", uint64(g.Type))
			j.list("stops", len(g.Stops), func(i int) { j.color("color", g.Stops[i].Color).f("location", g.Stops[i].Location) })
			j.fs("start", g.Start[:]).fs("end", g.End[:])
		})
	}
	if p.Has(GTiming) {
		j.obj("timing", func() {
			j.d("begin_time", p.Timing.BeginTime).f("speed", p.Timing.Speed).d("time_offset", p.Timing.TimeOffset)
		})
	}
	if p.Has(GName) {
		j.s("name", p.Name)
	}
	if p.Has(GHostCtx) {
		j.u("host_ctx", p.HostCtx)
	}
	if p.Has(GTile) {
		j.obj("tile", func() { j.u("tile_id", p.Tile.TileID).u("space", uint64(p.Tile.Space)).fs("rect", p.Tile.Rect[:]) })
	}
	if p.Has(GUnsupported) {
		j.strs("unsupported", p.Unsupported)
	}
	if p.Has(GReplicator) {
		r := p.Replicator
		j.obj("replicator", func() {
			j.u("count", r.Count).fs("instance_transform", r.InstanceTransform).d("instance_delay", r.InstanceDelay).
				color("instance_color", r.InstanceColor).fs("delta", r.Delta[:])
		})
	}
	if p.Has(GBackdrop) {
		j.obj("backdrop", func() {
			j.s("group", p.Backdrop.Group).f("scale", p.Backdrop.Scale).u("flags", uint64(p.Backdrop.Flags))
		})
	}
	if p.Has(GPortal) {
		j.obj("portal", func() { j.u("source", p.Portal.Source).u("flags", uint64(p.Portal.Flags)) })
	}
	if p.Has(GSDF) {
		j.obj("sdf", func() { j.s("shape", p.SDF.Shape); j.params("params", p.SDF.Params) })
	}
	if p.Has(GWaits) {
		j.contents("waits", &p.Waits)
	}
	if p.Has(GMesh) {
		j.obj("mesh", func() { j.lines("x", p.Mesh.X); j.lines("y", p.Mesh.Y) })
	}
	if p.Has(GFilters2) {
		j.filters("filters2", p.Filters2)
	}
	if p.Has(GContentsTransform) {
		j.fs("contentsTransform", p.ContentsTransform[:])
	}
}

func (j *jw) contents(k string, c *Contents) {
	j.obj(k, func() {
		j.u("kind", uint64(c.Kind))
		if c.Kind == 0 {
			return
		}
		if c.Kind == 1 {
			j.h("hash", c.Hash).u("w", c.W).u("h", c.H).u("format", uint64(c.Format))
		} else {
			j.u("surface_id", c.SurfaceID).u("w", c.W).u("h", c.H)
		}
		j.f("scale", c.Scale).fs("rect", c.Rect[:]).fs("center", c.Center[:]).u("gravity", uint64(c.Gravity)).
			u("min_filter", uint64(c.MinFilter)).u("mag_filter", uint64(c.MagFilter)).u("flags", uint64(c.Flags))
	})
}

// lines is a mesh's lines, from and to in turn.
func (j *jw) lines(k string, ls [][2]float32) {
	out := make([]float32, 0, 2*len(ls))
	for _, l := range ls {
		out = append(out, l[0], l[1])
	}
	j.fs(k, out)
}

func (j *jw) ops(ops []Op) {
	j.list("ops", len(ops), func(i int) {
		switch o := ops[i].(type) {
		case CtxOp:
			j.s("op", "CTX").u("ctx", o.Ctx).u("root", o.Root)
		case CtxDropOp:
			j.s("op", "CTXDROP").u("ctx", o.Ctx)
		case NodeOp:
			j.s("op", "NODE").u("id", o.ID).u("kind", uint64(o.Kind)).u("ctx", o.Ctx)
		case DropOp:
			j.s("op", "DROP").u("id", o.ID)
		case KidsOp:
			j.s("op", "KIDS").u("id", o.ID).us("kids", o.Kids)
		case PropsOp:
			j.s("op", "PROPS")
			j.props(&o)
		case PathOp:
			j.s("op", "PATH").h("hash", o.Hash)
			verbs := make([]uint64, len(o.Verbs))
			for k, v := range o.Verbs {
				verbs[k] = uint64(v)
			}
			j.us("verbs", verbs).fs("floats", o.Floats)
		case AnimOp:
			j.s("op", "ANIM").u("id", o.ID).s("key", o.Key)
			j.obj("anim", func() { j.anim(&o.Anim) })
		case UnanimOp:
			j.s("op", "UNANIM").u("id", o.ID).s("key", o.Key)
		}
	})
}

// Framer splits a byte stream into messages. Feed returns the complete ones; a partial tail waits for more bytes. A frame
// length outside 1..Limits.FrameBytes is an error before any of it is buffered.
type Framer struct {
	Limits *Limits
	buf    []byte
}

// Frame is one framed message: its decoded form and its wire bytes (tag + payload, no length).
type Frame struct {
	Message Message
	Raw     []byte
}

// Feed appends chunk and returns every complete message.
func (f *Framer) Feed(chunk []byte) ([]Frame, error) {
	lim := f.Limits
	if lim == nil {
		lim = &DefaultLimits
	}
	f.buf = append(f.buf, chunk...)
	var out []Frame
	p := 0
	for len(f.buf)-p >= 4 {
		n := int(binary.BigEndian.Uint32(f.buf[p:]))
		if n < 1 {
			return out, formatErr(ErrTruncated, "frame length 0")
		}
		if n > lim.FrameBytes {
			return out, formatErr(ErrCap, "frame length %d over the cap %d", n, lim.FrameBytes)
		}
		if len(f.buf)-p-4 < n {
			break
		}
		raw := f.buf[p+4 : p+4+n]
		m, err := Decode(raw, lim)
		if err != nil {
			return out, err
		}
		out = append(out, Frame{Message: m, Raw: append([]byte(nil), raw...)})
		p += 4 + n
	}
	f.buf = append(f.buf[:0], f.buf[p:]...)
	return out, nil
}

// Pending is how many bytes of a partial frame are buffered.
func (f *Framer) Pending() int { return len(f.buf) }

// ReadTrace decodes a whole trace file (or bare concatenated messages) and returns its minor version (0 when bare).
func ReadTrace(b []byte, lim *Limits) ([]Frame, uint16, error) {
	var minor uint16
	if len(b) >= 8 && string(b[:8]) == TraceMagic {
		if len(b) < 12 {
			return nil, 0, formatErr(ErrVersion, "trace header")
		}
		if major := binary.LittleEndian.Uint16(b[8:]); major != Major {
			return nil, 0, formatErr(ErrVersion, "trace major %d", major)
		}
		minor = binary.LittleEndian.Uint16(b[10:])
		b = b[12:]
	}
	f := Framer{Limits: lim}
	out, err := f.Feed(b)
	if err != nil {
		return nil, 0, err
	}
	if f.Pending() != 0 {
		return nil, 0, formatErr(ErrTruncated, "%d bytes of a partial frame at the end", f.Pending())
	}
	return out, minor, nil
}
