package fls1

import (
	"encoding/binary"
	"fmt"
	"math"
)

// writer appends little-endian values. It never fails: Encode checks the few things a value cannot express (counts past
// one byte, an absent required value) and returns ErrEncode for them.
type writer struct {
	err error
	b   []byte
}

func (w *writer) fail(format string, args ...any) {
	if w.err == nil {
		w.err = fmt.Errorf("%w: %s", ErrEncode, fmt.Sprintf(format, args...))
	}
}

func (w *writer) u8(v uint8)   { w.b = append(w.b, v) }
func (w *writer) u16(v uint16) { w.b = binary.LittleEndian.AppendUint16(w.b, v) }
func (w *writer) u32(v uint32) { w.b = binary.LittleEndian.AppendUint32(w.b, v) }
func (w *writer) u64(v uint64) { w.b = binary.LittleEndian.AppendUint64(w.b, v) }
func (w *writer) f32(v float32) {
	w.u32(math.Float32bits(v))
}
func (w *writer) f64(v float64) { w.u64(math.Float64bits(v)) }

func (w *writer) vu(v uint64) {
	if v > 1<<53-1 {
		w.fail("varint too large")
	}
	w.b = binary.AppendUvarint(w.b, v)
}

func (w *writer) trailing(v uint64) {
	if v != 0 {
		w.vu(v)
	}
}

func (w *writer) n8(n int, what string) {
	if n < 0 || n > 255 {
		w.fail("%s %d over 255", what, n)
		return
	}
	w.u8(uint8(n)) //nolint:gosec // checked above
}

func (w *writer) str(s string) { w.vu(uint64(len(s))); w.b = append(w.b, s...) }
func (w *writer) hash(h Hash)  { w.b = append(w.b, h[:]...) }
func (w *writer) f32s(v []float32) {
	for _, f := range v {
		w.f32(f)
	}
}
func (w *writer) pair(p [2]float32) { w.f32(p[0]); w.f32(p[1]) }
func (w *writer) rect(r Rect)       { w.f32s(r[:]) }
func (w *writer) color(c Color) {
	w.u8(c.Space)
	w.f32(c.R)
	w.f32(c.G)
	w.f32(c.B)
	w.f32(c.A)
}

func (w *writer) mat(m Mat) {
	if len(m) != 6 && len(m) != 16 {
		w.fail("matrix of %d", len(m))
		return
	}
	w.u8(uint8(len(m))) //nolint:gosec // 6 or 16
	w.f32s(m)
}

func (w *writer) value(v Value) {
	switch x := v.(type) {
	case VFloat:
		w.u8(0)
		w.f32(float32(x))
	case VFloats:
		w.u8(1)
		w.n8(len(x), "floats")
		w.f32s(x)
	case VColor:
		w.u8(2)
		w.color(Color(x))
	case VHash:
		w.u8(3)
		w.hash(Hash(x))
	case VString:
		w.u8(4)
		w.str(string(x))
	case VMat:
		w.u8(5)
		w.mat(Mat(x))
	case VNode:
		w.u8(6)
		w.vu(uint64(x))
	case nil:
		w.fail("missing value")
	}
}

func (w *writer) params(ps []Param) {
	w.n8(len(ps), "params")
	for _, p := range ps {
		w.str(p.Name)
		w.value(p.Value)
	}
}

func (w *writer) filters(fs []Filter) {
	w.n8(len(fs), "filters")
	for _, f := range fs {
		w.str(f.Type)
		w.params(f.Params)
	}
}

func (w *writer) aval(v AVal) {
	switch x := v.(type) {
	case AFloat:
		w.u8(0)
		w.f32(float32(x))
	case AFloats:
		w.u8(1)
		w.n8(len(x), "floats")
		w.f32s(x)
	case AColor:
		w.u8(2)
		w.color(Color(x))
	case AMat:
		w.u8(3)
		w.mat(Mat(x))
	case AHash:
		w.u8(4)
		w.hash(Hash(x))
	case ABool:
		w.u8(5)
		if x {
			w.u8(1)
		} else {
			w.u8(0)
		}
	case nil:
		w.fail("missing animation value")
	}
}

func (w *writer) timing(t Timing) {
	if !t.Cubic {
		w.u8(0)
		return
	}
	w.u8(1)
	w.f32s(t.C[:])
}

func (w *writer) basic(b *Basic) {
	var present uint8
	if b.From != nil {
		present |= 1
	}
	if b.To != nil {
		present |= 2
	}
	if b.By != nil {
		present |= 4
	}
	w.u8(present)
	for _, v := range []AVal{b.From, b.To, b.By} {
		if v != nil {
			w.aval(v)
		}
	}
	w.timing(b.Timing)
}

func (w *writer) anim(a *Animation) {
	if a.Body == nil {
		w.fail("animation without a body")
		return
	}
	w.u8(a.Body.animKind())
	w.f64(a.BeginTime)
	w.f32(a.Duration)
	w.f32(a.Speed)
	w.f64(a.TimeOffset)
	w.f32(a.RepeatCount)
	w.f32(a.RepeatDuration)
	w.u8(a.Flags)
	w.u8(a.FillMode)
	w.str(a.KeyPath)
	switch b := a.Body.(type) {
	case Basic:
		w.basic(&b)
	case Spring:
		w.basic(&b.Basic)
		w.f32(b.Mass)
		w.f32(b.Stiffness)
		w.f32(b.Damping)
		w.f32(b.InitialVelocity)
		if b.AllowsOverdamping {
			w.u8(1)
		} else {
			w.u8(0)
		}
		w.f32(b.SettlingDuration)
	case Keyframe:
		w.u8(b.Calc)
		w.vu(uint64(len(b.Values)))
		for _, v := range b.Values {
			w.aval(v)
		}
		w.vu(uint64(len(b.KeyTimes)))
		w.f32s(b.KeyTimes)
		w.vu(uint64(len(b.Timings)))
		for _, t := range b.Timings {
			w.timing(t)
		}
		w.hash(b.Path)
		w.u8(b.RotationMode)
	case Group:
		w.vu(uint64(len(b.Children)))
		for i := range b.Children {
			w.anim(&b.Children[i])
		}
	case Transition:
		w.str(b.Type)
		w.str(b.Subtype)
		w.f32(b.StartProgress)
		w.f32(b.EndProgress)
		w.filters(b.Filter)
	case MatchProperty:
		w.vu(b.SourceNode)
		w.vu(b.SourceCtx)
		w.n8(len(b.Keys), "match keys")
		for _, k := range b.Keys {
			w.str(k)
		}
		w.u8(b.Flags)
	case MatchMove:
		w.vu(b.SourceNode)
		w.vu(b.SourceCtx)
		w.vu(uint64(len(b.Points)))
		for _, p := range b.Points {
			w.pair(p)
		}
		w.u8(b.Flags)
	}
}

func (w *writer) contents(c *Contents) {
	w.u8(c.Kind)
	switch c.Kind {
	case 0:
		return
	case 1:
		w.hash(c.Hash)
		w.vu(c.W)
		w.vu(c.H)
		w.u8(c.Format)
	case 2:
		w.vu(c.SurfaceID)
		w.vu(c.W)
		w.vu(c.H)
	default:
		w.fail("contents kind %d", c.Kind)
		return
	}
	w.f32(c.Scale)
	w.rect(c.Rect)
	w.rect(c.Center)
	w.u8(c.Gravity)
	w.u8(c.MinFilter)
	w.u8(c.MagFilter)
	w.u8(c.Flags)
}

func (w *writer) props(p *PropsOp) {
	w.vu(p.ID)
	w.vu(p.Groups)
	if p.Has(GBounds) {
		w.rect(p.Bounds)
	}
	if p.Has(GPosition) {
		w.pair(p.Position)
	}
	if p.Has(GAnchor) {
		w.pair(p.Anchor)
	}
	if p.Has(GZ) {
		w.f32(p.Z)
	}
	if p.Has(GTransform) {
		w.mat(p.Transform)
	}
	if p.Has(GSublayerTransform) {
		w.mat(p.SublayerTransform)
	}
	if p.Has(GOpacity) {
		w.f32(p.Opacity)
	}
	if p.Has(GFlags) {
		w.vu(p.Flags)
	}
	if p.Has(GCorners) {
		w.u8(p.Corners.Mode)
		if p.Corners.Mode == 1 {
			w.f32s(p.Corners.Radii[:])
		} else {
			w.f32(p.Corners.Radius)
		}
		w.u8(p.Corners.Masked)
		w.u8(p.Corners.Curve)
	}
	if p.Has(GBackground) {
		w.color(p.Background)
	}
	if p.Has(GBorder) {
		w.f32(p.BorderWidth)
		w.color(p.BorderColor)
	}
	if p.Has(GShadow) {
		s := p.Shadow
		w.color(s.Color)
		w.f32(s.Opacity)
		w.f32(s.Radius)
		w.f32(s.DX)
		w.f32(s.DY)
		w.hash(s.Path)
	}
	if p.Has(GMask) {
		w.vu(p.MaskNode)
	}
	if p.Has(GContents) {
		w.contents(&p.Contents)
	}
	if p.Has(GTint) {
		w.n8(len(p.Tint), "tints")
		for _, t := range p.Tint {
			w.u8(t.Role)
			w.color(t.Color)
		}
	}
	if p.Has(GFilters) {
		w.filters(p.Filters)
	}
	if p.Has(GBackgroundFilters) {
		w.filters(p.BackgroundFilters)
	}
	if p.Has(GCompositingFilter) {
		w.filters(p.CompositingFilter)
	}
	if p.Has(GShape) {
		s := &p.Shape
		w.hash(s.Path)
		w.color(s.Fill)
		w.color(s.Stroke)
		w.f32(s.LineWidth)
		w.f32(s.StrokeStart)
		w.f32(s.StrokeEnd)
		w.u8(s.FillRule)
		w.u8(s.Cap)
		w.u8(s.Join)
		w.f32(s.MiterLimit)
		w.n8(len(s.Dashes), "dashes")
		w.f32s(s.Dashes)
		w.f32(s.DashPhase)
	}
	if p.Has(GGradient) {
		g := &p.Gradient
		w.u8(g.Type)
		w.n8(len(g.Stops), "gradient stops")
		for _, s := range g.Stops {
			w.color(s.Color)
			w.f32(s.Location)
		}
		w.pair(g.Start)
		w.pair(g.End)
	}
	if p.Has(GTiming) {
		w.f64(p.Timing.BeginTime)
		w.f32(p.Timing.Speed)
		w.f64(p.Timing.TimeOffset)
	}
	if p.Has(GName) {
		w.str(p.Name)
	}
	if p.Has(GHostCtx) {
		w.vu(p.HostCtx)
	}
	if p.Has(GTile) {
		w.vu(p.Tile.TileID)
		w.u8(p.Tile.Space)
		w.rect(p.Tile.Rect)
	}
	if p.Has(GUnsupported) {
		w.n8(len(p.Unsupported), "unsupported list")
		for _, s := range p.Unsupported {
			w.str(s)
		}
	}
	if p.Has(GReplicator) {
		r := &p.Replicator
		w.vu(r.Count)
		w.mat(r.InstanceTransform)
		w.f64(r.InstanceDelay)
		w.color(r.InstanceColor)
		w.f32s(r.Delta[:])
	}
	if p.Has(GBackdrop) {
		w.str(p.Backdrop.Group)
		w.f32(p.Backdrop.Scale)
		w.u8(p.Backdrop.Flags)
	}
	if p.Has(GPortal) {
		w.vu(p.Portal.Source)
		w.u8(p.Portal.Flags)
	}
	if p.Has(GSDF) {
		w.str(p.SDF.Shape)
		w.params(p.SDF.Params)
	}
	if p.Has(GWaits) {
		w.contents(&p.Waits)
	}
	if p.Has(GMesh) {
		w.mesh(&p.Mesh)
	}
	if p.Has(GFilters2) {
		w.filters(p.Filters2)
	}
	if p.Has(GContentsTransform) {
		for _, x := range p.ContentsTransform {
			w.f32(x)
		}
	}
}

func (w *writer) mesh(m *Mesh) {
	w.n8(len(m.X), "a mesh's lines")
	if len(m.X) == 0 {
		return
	}
	w.n8(len(m.Y), "a mesh's lines")
	for _, l := range m.X {
		w.f32s(l[:])
	}
	for _, l := range m.Y {
		w.f32s(l[:])
	}
}

func (w *writer) ops(ops []Op) {
	w.vu(uint64(len(ops)))
	for _, op := range ops {
		w.u8(op.opcode())
		switch o := op.(type) {
		case CtxOp:
			w.vu(o.Ctx)
			w.vu(o.Root)
		case CtxDropOp:
			w.vu(o.Ctx)
		case NodeOp:
			w.vu(o.ID)
			w.u8(o.Kind)
			w.vu(o.Ctx)
		case DropOp:
			w.vu(o.ID)
		case KidsOp:
			w.vu(o.ID)
			w.vu(uint64(len(o.Kids)))
			for _, k := range o.Kids {
				w.vu(k)
			}
		case PropsOp:
			w.props(&o)
		case PathOp:
			w.hash(o.Hash)
			w.vu(uint64(len(o.Verbs)))
			w.b = append(w.b, o.Verbs...)
			w.vu(uint64(len(o.Floats)))
			w.f32s(o.Floats)
		case AnimOp:
			w.vu(o.ID)
			w.str(o.Key)
			w.anim(&o.Anim)
		case UnanimOp:
			w.vu(o.ID)
			w.str(o.Key)
		}
	}
}

// AppendMessage appends m's tag and payload (no length prefix) to dst.
func AppendMessage(dst []byte, m Message) ([]byte, error) {
	w := &writer{b: dst}
	w.u8(uint8(m.tag()))
	switch x := m.(type) {
	case Hello:
		w.u16(x.Major)
		w.u16(x.Minor)
		w.f32(x.Width)
		w.f32(x.Height)
		w.f32(x.Scale)
		w.f64(x.Media)
		w.u64(x.MonoNS)
		w.vu(x.Features)
		w.str(x.Device)
		w.trailing(x.Inputs)
	case Snapshot:
		w.u32(x.Seq)
		w.f64(x.Media)
		w.vu(x.DisplayCtx)
		w.ops(x.Ops)
	case Commit:
		w.u32(x.Seq)
		w.f64(x.Media)
		w.ops(x.Ops)
	case Clock:
		w.f64(x.Media)
		w.u64(x.MonoNS)
		w.f32(x.TimeScale)
		w.trailing(uint64(x.Orientation))
	case Tile:
		w.vu(x.TileID)
		w.f64(x.Media)
		w.u8(x.Codec)
		if x.Codec == CodecRaw {
			w.vu(x.W)
			w.vu(x.H)
		}
		w.b = append(w.b, x.Bytes...)
	case Image:
		w.hash(x.Hash)
		w.u8(x.Format)
		w.vu(x.W)
		w.vu(x.H)
		w.b = append(w.b, x.Bytes...)
	case RawImage:
		w.hash(x.Hash)
		w.u8(x.Format)
		w.vu(x.W)
		w.vu(x.H)
		w.b = append(w.b, x.Pixels...)
	case Bye:
		w.str(x.Reason)
	case Pong:
		w.u32(x.ID)
		w.f64(x.ViewerTime)
		w.f64(x.Media)
	case InputAck:
		w.vu(x.InputSeq) // its first field, always present (not a trailing one)
		w.f64(x.Media)
		w.u8(x.Status)
	case Features:
		w.vu(x.Bits)
	case Resync:
		w.u32(x.LastSeq)
		w.str(x.Why)
	case Touch:
		w.u8(x.Phase)
		w.u8(x.Finger)
		w.f32(x.X)
		w.f32(x.Y)
		w.f64(x.ViewerTime)
		w.trailing(x.InputSeq)
	case Key:
		if x.Down {
			w.u8(1)
		} else {
			w.u8(0)
		}
		w.str(x.Name)
		w.trailing(x.InputSeq)
	case Text:
		w.str(x.Text)
		w.trailing(x.InputSeq)
	case Button:
		w.u8(x.Button)
		w.u8(x.Action)
		w.trailing(x.InputSeq)
	case Rotate:
		w.u8(x.Orientation)
		w.trailing(x.InputSeq)
	case Ping:
		w.u32(x.ID)
		w.f64(x.ViewerTime)
	default: // a *Hello satisfies Message too: messages are values
		return dst, fmt.Errorf("%w: a %T", ErrEncode, m)
	}
	return w.b, w.err
}

// AppendFrame appends m framed for the wire: u32 BE length (tag + payload), then the message.
func AppendFrame(dst []byte, m Message) ([]byte, error) {
	at := len(dst)
	dst = append(dst, 0, 0, 0, 0)
	out, err := AppendMessage(dst, m)
	if err != nil {
		return dst[:at], err
	}
	n := len(out) - at - 4
	if n > DefaultLimits.FrameBytes {
		return dst[:at], fmt.Errorf("%w: a message of %d bytes over the cap %d", ErrEncode, n, DefaultLimits.FrameBytes)
	}
	binary.BigEndian.PutUint32(out[at:], uint32(n)) //nolint:gosec // at most FrameBytes
	return out, nil
}

// TraceHeader is the 12 bytes that open a trace file of this version.
func TraceHeader() []byte {
	b := append([]byte(TraceMagic), 0, 0, 0, 0)
	binary.LittleEndian.PutUint16(b[8:], Major)
	binary.LittleEndian.PutUint16(b[10:], Minor)
	return b
}
