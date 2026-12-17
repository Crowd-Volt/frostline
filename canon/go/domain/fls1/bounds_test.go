package fls1

import (
	"bytes"
	"errors"
	"runtime"
	"strings"
	"testing"
)

// namedClass is the named refusal an error carries; it fails the test when there is none.
func namedClass(t testing.TB, err error, what string) error {
	t.Helper()
	if !errors.Is(err, ErrFormat) {
		t.Fatalf("%s: error outside ErrFormat: %v", what, err)
	}
	for _, c := range []error{ErrTruncated, ErrCap, ErrVarint, ErrNonFinite, ErrUTF8, ErrTag, ErrOpcode, ErrGroup, ErrEnum, ErrShape,
		ErrVersion, ErrTrailing} {
		if errors.Is(err, c) {
			return c
		}
	}
	t.Fatalf("%s: refusal without a named class: %v", what, err)
	return nil
}

// cuts are the prefix lengths tried on a message: all of them for small messages, an even spread plus both ends for large ones
// (every prefix of a 200 KB SNAPSHOT would decode 10^10 bytes).
func cuts(n int) []int {
	if n <= 1024 {
		out := make([]int, n)
		for i := range out {
			out[i] = i
		}
		return out
	}
	var out []int
	for i := 0; i < 64; i++ {
		out = append(out, i, n-1-i)
	}
	for i := 0; i < 1024; i++ {
		out = append(out, 64+i*(n-128)/1024)
	}
	return out
}

// Every proper prefix of every fixture message is refused with a named class, never decoded short.
func TestEveryTruncationIsRefusedWithItsClass(t *testing.T) {
	for _, route := range routes {
		classes := map[error]int{}
		for i, f := range readRoute(t, route) {
			for _, n := range cuts(len(f.Raw)) {
				_, err := Decode(f.Raw[:n], nil)
				classes[namedClass(t, err, route)]++
				if err == nil {
					t.Fatalf("%s message %d cut at %d of %d decoded", route, i, n, len(f.Raw))
				}
			}
		}
		t.Logf("%s: %v", route, classes)
	}
}

// Single-byte changes anywhere in every fixture message either are refused with a named class or decode to a message that
// re-encodes to exactly the changed bytes. Nothing panics.
func TestByteFlipsAreRefusedOrRoundTrip(t *testing.T) {
	rng := xorshift(0x9e3779b97f4a7c15)
	for _, route := range routes {
		var refused, accepted int
		for _, f := range readRoute(t, route) {
			positions := len(f.Raw)
			if positions > 96 {
				positions = 96
			}
			for range positions {
				at := rng.below(len(f.Raw))
				for _, v := range []byte{0x00, 0xff, f.Raw[at] ^ 0x80, f.Raw[at] + 1, byte(rng.next())} {
					b := bytes.Clone(f.Raw)
					b[at] = v
					m, err := Decode(b, nil)
					if err != nil {
						_ = namedClass(t, err, route)
						refused++
						continue
					}
					again, err := AppendMessage(nil, m)
					if err != nil || !bytes.Equal(again, b) {
						t.Fatalf("%s: byte %d = %#x decoded but does not re-encode to the same bytes (%v)", route, at, v, err)
					}
					accepted++
				}
			}
		}
		t.Logf("%s: %d refused, %d accepted", route, refused, accepted)
	}
}

// xorshift is a fixed-seed sequence, so a failing flip is the same flip on the next run.
type xorshift uint64

func (x *xorshift) next() uint64 {
	*x ^= *x << 13
	*x ^= *x >> 7
	*x ^= *x << 17
	return uint64(*x)
}

func (x *xorshift) below(n int) int { return int(x.next() % uint64(n)) } //nolint:gosec // n > 0, the result below it

func commit(ops ...Op) Commit { return Commit{Seq: 1, Media: 1, Ops: ops} }

func props(g int, set func(p *PropsOp)) PropsOp {
	p := PropsOp{ID: 1, Groups: 1 << g}
	set(&p)
	return p
}

func floats(n int) []float32 { return make([]float32, n) }

func filtersN(n int) []Filter {
	out := make([]Filter, n)
	for i := range out {
		out[i] = Filter{Type: "gaussianBlur"}
	}
	return out
}

func anim(body AnimBody) Animation {
	return Animation{Duration: 1, Speed: 1, KeyPath: "opacity", Body: body}
}

func nested(depth int) Animation {
	a := anim(Basic{To: AFloat(1)})
	for range depth {
		a = anim(Group{Children: []Animation{a}})
	}
	return a
}

// capCase builds a message with n of one counted thing. The cap is set to limit; limit is accepted and limit+1 is refused
// with ErrCap.
type capCase struct {
	set   func(l *Limits, n int)
	build func(n int) Message
	name  string
	limit int
}

var capCases = []capCase{
	{name: "ops", set: func(l *Limits, n int) { l.Ops = n }, limit: 5, build: func(n int) Message {
		ops := make([]Op, n)
		for i := range ops {
			ops[i] = DropOp{ID: 1}
		}
		return commit(ops...)
	}},
	{name: "kids", set: func(l *Limits, n int) { l.Kids = n }, limit: 7, build: func(n int) Message {
		return commit(KidsOp{ID: 1, Kids: make([]uint64, n)})
	}},
	{name: "string", set: func(l *Limits, n int) { l.String = n }, limit: 9, build: func(n int) Message { return Bye{Reason: strings.Repeat("a", n)} }},
	{name: "filters", set: func(l *Limits, n int) { l.Filters = n }, limit: 3, build: func(n int) Message {
		return commit(props(GFilters, func(p *PropsOp) { p.Filters = filtersN(n) }))
	}},
	{name: "params", set: func(l *Limits, n int) { l.Params = n }, limit: 3, build: func(n int) Message {
		ps := make([]Param, n)
		for i := range ps {
			ps[i] = Param{Name: "radius", Value: VFloat(1)}
		}
		// an SDF's parameters: the filters groups also carry the tap's own rules (filterdefs.go), which a cap test must not hit
		return commit(props(GSDF, func(p *PropsOp) { p.SDF = SDF{Shape: "circle", Params: ps} }))
	}},
	{name: "float list", set: func(l *Limits, n int) { l.Floats = n }, limit: 6, build: func(n int) Message {
		return commit(props(GSDF, func(p *PropsOp) {
			p.SDF = SDF{Shape: "circle", Params: []Param{{Name: "points", Value: VFloats(floats(n))}}}
		}))
	}},
	{name: "gradient stops", set: func(l *Limits, n int) { l.GradientStops = n }, limit: 4, build: func(n int) Message {
		return commit(props(GGradient, func(p *PropsOp) { p.Gradient = Gradient{Stops: make([]GradientStop, n)} }))
	}},
	{name: "dashes", set: func(l *Limits, n int) { l.Dashes = n }, limit: 4, build: func(n int) Message {
		return commit(props(GShape, func(p *PropsOp) { p.Shape = Shape{Dashes: floats(n)} }))
	}},
	{name: "unsupported", set: func(l *Limits, n int) { l.Unsupported = n }, limit: 4, build: func(n int) Message {
		return commit(props(GUnsupported, func(p *PropsOp) { p.Unsupported = make([]string, n) }))
	}},
	{name: "replicas", set: func(l *Limits, n int) { l.Replicas = uint64(n) }, limit: 10, build: func(n int) Message {
		return commit(props(GReplicator, func(p *PropsOp) {
			p.Replicator = Replicator{Count: uint64(n), InstanceTransform: Identity6()}
		}))
	}},
	{name: "path verbs", set: func(l *Limits, n int) { l.PathVerbs = n }, limit: 8, build: func(n int) Message {
		return commit(PathOp{Verbs: make([]byte, n), Floats: floats(2 * n)})
	}},
	{name: "keyframes", set: func(l *Limits, n int) { l.Keyframes = n }, limit: 5, build: func(n int) Message {
		vals := make([]AVal, n)
		for i := range vals {
			vals[i] = AFloat(1)
		}
		return commit(AnimOp{ID: 1, Key: "k", Anim: anim(Keyframe{Values: vals})})
	}},
	{name: "group children", set: func(l *Limits, n int) { l.GroupChildren = n }, limit: 4, build: func(n int) Message {
		kids := make([]Animation, n)
		for i := range kids {
			kids[i] = anim(Basic{To: AFloat(1)})
		}
		return commit(AnimOp{ID: 1, Key: "k", Anim: anim(Group{Children: kids})})
	}},
	{name: "animation depth", set: func(l *Limits, n int) { l.AnimDepth = n }, limit: 3, build: func(n int) Message {
		return commit(AnimOp{ID: 1, Key: "k", Anim: nested(n)})
	}},
	{name: "image side", set: func(l *Limits, n int) { l.ImageSide = uint64(n) }, limit: 16, build: func(n int) Message {
		px := make([]byte, n)
		return RawImage{Hash: ImageHash(FormatA8, uint32(n), 1, px), Format: FormatA8, W: uint64(n), H: 1, Pixels: px}
	}},
	{name: "image pixels", set: func(l *Limits, n int) { l.ImagePixels = uint64(n) }, limit: 30, build: func(n int) Message {
		px := make([]byte, n)
		return RawImage{Hash: ImageHash(FormatA8, uint32(n), 1, px), Format: FormatA8, W: uint64(n), H: 1, Pixels: px}
	}},
	{name: "message bytes", set: func(l *Limits, n int) { l.FrameBytes = n }, limit: 40, build: func(n int) Message {
		return Bye{Reason: strings.Repeat("a", n-2)} // tag + 1-byte length + n-2 = n bytes
	}},
	{name: "decoded size", set: func(l *Limits, n int) { l.Decoded = n * sizeProps }, limit: 3, build: func(n int) Message {
		// n PROPS ops of one opacity each, plus the op slots: refused one op before the struct budget for n+1 is spent
		ops := make([]Op, n)
		for i := range ops {
			ops[i] = props(GOpacity, func(p *PropsOp) { p.Opacity = 1 })
		}
		return commit(ops...)
	}},
}

// Every counted thing has a cap: the cap itself is accepted and one more is refused with ErrCap, before decoding the rest.
func TestEveryCapAcceptsItsLimitAndRefusesOneMore(t *testing.T) {
	for _, c := range capCases {
		t.Run(c.name, func(t *testing.T) {
			lim := DefaultLimits
			c.set(&lim, c.limit)
			at := c.limit
			if c.name == "decoded size" {
				// the budget also pays for the op slots (16 B each): n ops fit in n structs plus slots only if the slots fit
				lim.Decoded += 16*c.limit + 16
			}
			for _, n := range []int{at, at + 1} {
				b, err := AppendMessage(nil, c.build(n))
				if err != nil {
					t.Fatalf("n=%d: encode: %v", n, err)
				}
				_, err = Decode(b, &lim)
				if n == at && err != nil {
					t.Fatalf("n=%d (the cap) refused: %v", n, err)
				}
				if n > at && !errors.Is(err, ErrCap) {
					t.Fatalf("n=%d (one over) not refused by a cap: %v", n, err)
				}
			}
		})
	}
}

// The default caps hold at their real sizes: a message one over the op or kids cap with a matching count but no bytes
// behind it is refused without reserving memory for the claimed count.
func TestHugeClaimedCountsDoNotReserve(t *testing.T) {
	head := []byte{byte(TagCommit), 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0}
	cases := map[string][]byte{
		"ops at the cap, no ops":   append(bytes.Clone(head), 0x80, 0x80, 0x10),                         // 262144
		"kids at the cap, no kids": append(bytes.Clone(head), 1, OpKids, 1, 0x80, 0x80, 0x01),           // 16384
		"key times, no floats":     append(bytes.Clone(head), 1, OpAnim, 1, 1, 'k', byte(AnimKeyframe)), // cut inside the header
	}
	for name, b := range cases {
		before := allocated()
		_, err := Decode(b, nil)
		_ = namedClass(t, err, name)
		if got := allocated() - before; got > 1<<20 {
			t.Errorf("%s: %d bytes allocated for a %d-byte message", name, got, len(b))
		}
	}
}

func allocated() uint64 {
	var m runtime.MemStats
	runtime.ReadMemStats(&m)
	return m.TotalAlloc
}

// A message of small PROPS ops cannot allocate past the decode budget, whatever its op count (1.4 MB of wire allocated 182 MB
// before the budget).
func TestDecodedSizeIsBounded(t *testing.T) {
	const n = 200000
	ops := make([]Op, n)
	for i := range ops {
		ops[i] = PropsOp{ID: 1, Groups: 1 << GOpacity, Opacity: 1}
	}
	b, err := AppendMessage(nil, commit(ops...))
	if err != nil {
		t.Fatal(err)
	}
	const budget = 16 << 20
	lim := DefaultLimits
	lim.Decoded = budget
	before := allocated()
	_, err = Decode(b, &lim)
	got := allocated() - before
	if !errors.Is(err, ErrCap) {
		t.Fatalf("%d PROPS ops under a 16 MiB budget: %v", n, err)
	}
	if got > budget+8<<20 {
		t.Fatalf("allocated %d bytes, budget %d", got, budget)
	}
}

// Refusals name where they happened.
func TestRefusalsCarryTheirOffset(t *testing.T) {
	_, err := Decode([]byte{byte(TagCommit), 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0x7f}, nil)
	var de *DecodeError
	if !errors.As(err, &de) || !errors.Is(de.Class, ErrOpcode) || de.Offset != 15 {
		t.Fatalf("unknown opcode: %#v", err)
	}
	if !strings.Contains(err.Error(), "unknown opcode at byte 15") {
		t.Fatalf("message %q", err)
	}
	_, err = Decode([]byte{0x7e}, nil)
	if c := namedClass(t, err, "tag"); !errors.Is(c, ErrTag) {
		t.Fatalf("unknown tag: %v", err)
	}
	if _, err := AppendMessage(nil, Commit{Ops: []Op{PropsOp{ID: 1, Groups: 1 << GTransform}}}); !errors.Is(err, ErrEncode) ||
		errors.Is(err, ErrFormat) {
		t.Fatalf("an encode failure is ErrEncode, never ErrFormat: %v", err)
	}
}
