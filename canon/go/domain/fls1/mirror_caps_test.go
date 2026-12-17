package fls1

import (
	"context"
	"errors"
	"runtime"
	"testing"
	"time"
)

// snapshotHead is a SNAPSHOT's bytes before its ops: tag, seq, media, display context, op count.
func snapshotHead(s Snapshot) int {
	return 1 + 4 + 8 + uvarintLen(s.DisplayCtx) + uvarintLen(uint64(len(s.Ops)))
}

// mustApply applies msg through the decoder first, as the scene verb does.
func mustApply(t *testing.T, m *Mirror, msg Message) error {
	t.Helper()
	b, err := AppendMessage(nil, msg)
	if err != nil {
		t.Fatalf("encode: %v", err)
	}
	decoded, err := Decode(b, &DefaultLimits)
	if err != nil {
		t.Fatalf("decode: %v", err)
	}
	return m.Apply(t.Context(), decoded)
}

// The mirror's byte and op counts are exactly its SNAPSHOT's: the caps then mean "one checkpoint carries it".
func TestMirrorCountsAreItsSnapshotsOwn(t *testing.T) {
	t.Parallel()
	if MaxSceneBytes+64 != DefaultLimits.FrameBytes || MaxSceneOps != DefaultLimits.Ops {
		t.Fatalf("the scene caps (%d bytes, %d ops) are not one frame's (%d, %d)", MaxSceneBytes, MaxSceneOps,
			DefaultLimits.FrameBytes, DefaultLimits.Ops)
	}
	for _, route := range []string{"spring-curves", "drag-coast", "push-pop", "sheet-detent", "glass-overlap"} {
		m := NewMirror()
		for i, msg := range sceneOf(t, route) {
			if err := m.Apply(t.Context(), msg); err != nil {
				t.Fatalf("%s %d: %v", route, i, err)
			}
			s := m.Snapshot(1)
			b, err := AppendMessage(nil, s)
			if err != nil {
				t.Fatal(err)
			}
			if got := len(b) - snapshotHead(s); m.Bytes() != got || m.ops != len(s.Ops) {
				t.Fatalf("%s %d: mirror counts %d bytes / %d ops, its SNAPSHOT holds %d / %d", route, i, m.Bytes(), m.ops, got, len(s.Ops))
			}
		}
	}
	// replacing and removing parts keeps the counts exact
	m := NewMirror()
	big := PathOp{Verbs: []byte{0, 1}, Floats: make([]float32, 4)}
	steps := []Message{
		snap(NodeOp{ID: 1, Ctx: 1}, NodeOp{ID: 2, Ctx: 1}, CtxOp{Ctx: 1, Root: 1}, KidsOp{ID: 1, Kids: []uint64{2}}, big),
		Commit{Seq: 2, Ops: []Op{PropsOp{ID: 1, Groups: 1<<GName | 1<<GOpacity, Name: "a long layer name", Opacity: 0.5}}},
		Commit{Seq: 3, Ops: []Op{PropsOp{ID: 1, Groups: 1 << GName, Name: "b"}, CtxOp{Ctx: 1, Root: 1 << 40}}},
		Commit{Seq: 4, Ops: []Op{AnimOp{ID: 2, Key: "opacity", Anim: anim(Basic{To: AFloat(1)})}, AnimOp{ID: 2, Key: "x", Anim: anim(Basic{})}}},
		Commit{Seq: 5, Ops: []Op{AnimOp{ID: 2, Key: "opacity", Anim: anim(Basic{From: AFloat(0), To: AFloat(1)})}, UnanimOp{ID: 2, Key: "x"}}},
		Commit{Seq: 6, Ops: []Op{PathOp{Hash: big.Hash, Verbs: []byte{0}, Floats: make([]float32, 2)}, KidsOp{ID: 1}}},
		Commit{Seq: 7, Ops: []Op{DropOp{ID: 2}, CtxDropOp{Ctx: 1}}},
	}
	for i, msg := range steps {
		if err := mustApply(t, m, msg); err != nil {
			t.Fatalf("step %d: %v", i, err)
		}
		s := m.Snapshot(1)
		b, err := AppendMessage(nil, s)
		if err != nil {
			t.Fatal(err)
		}
		if got := len(b) - snapshotHead(s); m.Bytes() != got || m.ops != len(s.Ops) {
			t.Fatalf("step %d: mirror counts %d bytes / %d ops, its SNAPSHOT holds %d / %d", i, m.Bytes(), m.ops, got, len(s.Ops))
		}
	}
}

// SEC-3246 F1: PATH ops count in the scene's bytes. The reviewer's probe held 421 MiB of paths while the mirror counted 0;
// now the second COMMIT of 9 maximal paths (14.7 MB each) is refused, and every scene the mirror holds fits one checkpoint.
func TestMirrorChargesPathsAndHoldsOneCheckpoint(t *testing.T) {
	m := NewMirror()
	if err := m.Apply(t.Context(), Snapshot{Seq: 1}); err != nil {
		t.Fatal(err)
	}
	verbs := make([]byte, DefaultLimits.PathVerbs)
	for i := range verbs {
		verbs[i] = 3 // a cubic: 6 floats
	}
	floats := make([]float32, 6*len(verbs))
	refused := -1
	for c := 0; c < 20 && refused < 0; c++ {
		ops := make([]Op, 0, 9)
		for i := range 9 {
			var h Hash
			h[0], h[1], h[2] = byte(c), byte(i), 0xAA
			ops = append(ops, PathOp{Hash: h, Verbs: verbs, Floats: floats})
		}
		err := mustApply(t, m, Commit{Seq: uint32(c + 2), Ops: ops}) //nolint:gosec // c < 20
		if err != nil {
			if !errors.Is(err, ErrScene) {
				t.Fatalf("commit %d: want ErrScene, got %v", c, err)
			}
			refused = c
			break
		}
		if m.Bytes() > MaxSceneBytes {
			t.Fatalf("commit %d: holds %d bytes", c, m.Bytes())
		}
		if _, err := AppendFrame(nil, m.Snapshot(1)); err != nil {
			t.Fatalf("commit %d: the scene the mirror accepted cannot be checkpointed: %v", c, err)
		}
	}
	if refused != 1 {
		t.Fatalf("the paths were refused at commit %d, want 1", refused)
	}
	// a path sent again under its hash replaces the one held: no growth
	m = NewMirror()
	if err := m.Apply(t.Context(), Snapshot{Seq: 1}); err != nil {
		t.Fatal(err)
	}
	one := PathOp{Hash: Hash{1}, Verbs: verbs[:4096], Floats: floats[:6*4096]}
	for c := range 20 {
		if err := m.Apply(t.Context(), Commit{Seq: uint32(c + 2), Ops: []Op{one, one, one}}); err != nil { //nolint:gosec // c < 20
			t.Fatalf("commit %d: %v", c, err)
		}
	}
	if m.Bytes() != NewMirror().opBytes(one) {
		t.Fatalf("one path held as %d bytes, want %d", m.Bytes(), NewMirror().opBytes(one))
	}
}

// The op count is capped too: a SNAPSHOT over the decoder's op cap could not be read back.
func TestMirrorRefusesMoreOpsThanOneCheckpoint(t *testing.T) {
	t.Parallel()
	ops := make([]Op, 0, MaxSceneOps+8192)
	for id := uint64(1); len(ops) <= MaxSceneOps; id++ {
		ops = append(ops, NodeOp{ID: id, Ctx: 1})
		for k := range MaxAnimsPerNode - 1 {
			ops = append(ops, AnimOp{ID: id, Key: string(rune('A' + k)), Anim: anim(Basic{})})
		}
	}
	if err := NewMirror().Apply(t.Context(), snap(ops...)); !errors.Is(err, ErrScene) {
		t.Fatalf("%d ops: want ErrScene, got %v", len(ops), err)
	}
	if err := NewMirror().Apply(t.Context(), snap(ops[:MaxSceneOps]...)); err != nil {
		t.Fatalf("%d ops: %v", MaxSceneOps, err)
	}
}

// SEC-3246 F2: an op costs its own bytes, never the node's. The reviewer's probe: 64 animations of about 1 MB on one node,
// then a COMMIT of 115,439 empty PROPS ops, cost about 40 ms an op (1 h 16 m). Here the animations are as large as the
// scene cap allows and the ops include setting a small group beside a maximal one.
func TestMirrorOpCostsItsOwnBytes(t *testing.T) {
	m := NewMirror()
	unsupported := make([]string, DefaultLimits.Unsupported)
	for i := range unsupported {
		unsupported[i] = string(make([]byte, 1024))
	}
	if err := m.Apply(t.Context(), snap(NodeOp{ID: 1, Ctx: 1},
		PropsOp{ID: 1, Groups: 1 << GUnsupported, Unsupported: unsupported})); err != nil {
		t.Fatal(err)
	}
	values := make([]AVal, 512)
	for i := range values {
		values[i] = AFloats(make([]float32, 96))
	}
	for k := range MaxAnimsPerNode {
		a := Animation{Duration: 1, Speed: 1, Body: Keyframe{Values: values}}
		key := string(rune('A'+k%26)) + string(rune('a'+k/26))
		if err := m.Apply(t.Context(), Commit{Seq: uint32(k + 2), Ops: []Op{AnimOp{ID: 1, Key: key, Anim: a}}}); err != nil { //nolint:gosec // k < 64
			t.Fatalf("anim %d: %v", k, err)
		}
	}
	if m.Bytes() < 12<<20 {
		t.Fatalf("the node holds only %d bytes", m.Bytes())
	}
	const n = 115_439
	ops := make([]Op, 0, 3*n)
	for range n {
		ops = append(ops, PropsOp{ID: 1}, PropsOp{ID: 1, Groups: 1 << GOpacity, Opacity: 0.5}, UnanimOp{ID: 1, Key: "none"})
	}
	commit := Commit{Seq: 1000, Ops: ops}
	wire, err := AppendMessage(nil, commit)
	if err != nil {
		t.Fatal(err)
	}
	coded := m.coded
	start := time.Now() //nolint:forbidigo // a test of how long a call takes
	if err := m.Apply(t.Context(), commit); err != nil {
		t.Fatal(err)
	}
	took := time.Since(start)
	// the bound: the bytes encoded to keep the sizes are a small multiple of the message's own (before: every op
	// re-encoded the node's 12 MiB); the clock is only a backstop, loose enough for -race on a loaded runner
	if work := m.coded - coded; work > 4*len(wire) || took > 30*time.Second {
		t.Fatalf("%d ops (%d wire bytes) on a node holding %d bytes encoded %d bytes in %v", len(ops), len(wire), m.Bytes(), work, took)
	}
}

// A done context ends Apply: the scene verb's stdin ending stops it mid-message.
func TestMirrorApplyStopsWithItsContext(t *testing.T) {
	t.Parallel()
	m := NewMirror()
	if err := m.Apply(t.Context(), snap(NodeOp{ID: 1, Ctx: 1})); err != nil {
		t.Fatal(err)
	}
	ops := make([]Op, 4*applyCheckEvery)
	for i := range ops {
		ops[i] = PropsOp{ID: 1}
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if err := m.Apply(ctx, Commit{Seq: 2, Ops: ops}); !errors.Is(err, context.Canceled) {
		t.Fatalf("want context.Canceled, got %v", err)
	}
}

// The decode budget holds for the lists it does not charge one by one (the reviewer's P3: an op shaped to maximise
// unsupported names and gradient stops decoded to 20 MiB of live heap for 15 MiB of wire).
func TestDecodeOfUnchargedListsStaysUnderTheBudget(t *testing.T) {
	unsupported := make([]string, DefaultLimits.Unsupported)
	p := PropsOp{ID: 1, Groups: 1<<GUnsupported | 1<<GGradient, Unsupported: unsupported,
		Gradient: Gradient{Stops: make([]GradientStop, DefaultLimits.GradientStops)}}
	n := min((DefaultLimits.FrameBytes-64)/NewMirror().opBytes(p), DefaultLimits.Ops)
	ops := make([]Op, n)
	for i := range ops {
		ops[i] = p
	}
	b, err := AppendMessage(nil, Commit{Seq: 1, Ops: ops})
	if err != nil {
		t.Fatal(err)
	}
	var before, after runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)
	msg, err := Decode(b, &DefaultLimits)
	runtime.ReadMemStats(&after)
	if err != nil && !errors.Is(err, ErrCap) {
		t.Fatalf("decode: %v", err)
	}
	if got := after.TotalAlloc - before.TotalAlloc; got > uint64(DefaultLimits.Decoded) { //nolint:gosec // a positive cap
		t.Fatalf("decoding %d wire bytes allocated %d MiB, over the %d MiB budget", len(b), got>>20, DefaultLimits.Decoded>>20)
	}
	runtime.KeepAlive(msg)
}
