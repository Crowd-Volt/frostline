package fls1

import (
	"bytes"
	"context"
	"errors"
	"testing"
)

func encoded(t testing.TB, m Message) []byte {
	t.Helper()
	b, err := AppendMessage(nil, m)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func sceneOf(t testing.TB, route string) []Message {
	t.Helper()
	scene := make([]Message, 0, 64)
	for _, f := range readRoute(t, route) {
		if tag := TagOf(f.Message); tag == TagSnapshot || tag == TagCommit {
			scene = append(scene, f.Message)
		}
	}
	return scene
}

// A viewer that joins at any commit and gets the mirror's SNAPSHOT ends in the same scene as one that saw every message.
func TestMirrorSnapshotIsTheSceneSoFar(t *testing.T) {
	for _, route := range routes {
		scene := sceneOf(t, route)
		whole := NewMirror()
		for i, m := range scene {
			if err := whole.Apply(context.Background(), m); err != nil {
				t.Fatalf("%s message %d: %v", route, i, err)
			}
		}
		want := encoded(t, whole.Snapshot(1))
		for _, join := range []int{0, 1, len(scene) / 3, len(scene) / 2, len(scene) - 1} {
			before := NewMirror()
			for _, m := range scene[:join+1] {
				if err := before.Apply(context.Background(), m); err != nil {
					t.Fatal(err)
				}
			}
			late := NewMirror()
			if err := late.Apply(context.Background(), before.Snapshot(1)); err != nil {
				t.Fatalf("%s join %d: its own snapshot: %v", route, join, err)
			}
			for _, m := range scene[join+1:] {
				if err := late.Apply(context.Background(), m); err != nil {
					t.Fatalf("%s join %d: %v", route, join, err)
				}
			}
			if !bytes.Equal(encoded(t, late.Snapshot(1)), want) {
				t.Fatalf("%s: a viewer joining at %d ends in another scene", route, join)
			}
		}
		t.Logf("%s: %d nodes, %d bytes held, %d images, snapshot %d bytes", route, whole.Nodes(), whole.Bytes(),
			len(whole.Images()), len(want))
	}
}

func snap(ops ...Op) Snapshot { return Snapshot{Seq: 1, Media: 1, DisplayCtx: 1, Ops: ops} }

func nodes(ids ...uint64) []Op {
	ops := make([]Op, len(ids))
	for i, id := range ids {
		ops[i] = NodeOp{ID: id, Ctx: 1}
	}
	return ops
}

func TestMirrorRefusesWhatBreaksTheScene(t *testing.T) {
	base := func(more ...Op) Snapshot { return snap(append(nodes(1, 2, 3, 4), more...)...) }
	cases := map[string][]Message{
		"commit first":       {Commit{Seq: 1}},
		"props unknown node": {snap(PropsOp{ID: 9, Groups: 1 << GOpacity, Opacity: 1})},
		"node twice":         {snap(NodeOp{ID: 1}, NodeOp{ID: 1})},
		"node 0":             {snap(NodeOp{ID: 0})},
		"drop unknown":       {snap(DropOp{ID: 3})},
		"kid unknown":        {base(KidsOp{ID: 1, Kids: []uint64{9}})},
		"kid listed twice":   {base(KidsOp{ID: 1, Kids: []uint64{2, 2}})},
		"lists itself":       {base(KidsOp{ID: 1, Kids: []uint64{1}})},
		"two parents":        {base(KidsOp{ID: 1, Kids: []uint64{3}}, KidsOp{ID: 2, Kids: []uint64{3}})},
		"cycle":              {base(KidsOp{ID: 1, Kids: []uint64{2}}, KidsOp{ID: 2, Kids: []uint64{3}}, KidsOp{ID: 3, Kids: []uint64{1}})},
		"cycle across commits": {base(KidsOp{ID: 1, Kids: []uint64{2}}, KidsOp{ID: 2, Kids: []uint64{3}}),
			Commit{Seq: 2, Ops: []Op{KidsOp{ID: 3, Kids: []uint64{1}}}}},
		"two parents across commits": {base(KidsOp{ID: 1, Kids: []uint64{3}}),
			Commit{Seq: 2, Ops: []Op{KidsOp{ID: 2, Kids: []uint64{3}}}}},
		"dropped but listed": {base(KidsOp{ID: 1, Kids: []uint64{2}}), Commit{Seq: 2, Ops: []Op{DropOp{ID: 2}}}},
		"host links draw themselves": {snap(NodeOp{ID: 1, Kind: KindHostLink, Ctx: 1}, NodeOp{ID: 2, Kind: KindHostLink, Ctx: 2},
			PropsOp{ID: 1, Groups: 1 << GHostCtx, HostCtx: 2}, PropsOp{ID: 2, Groups: 1 << GHostCtx, HostCtx: 1})},
	}
	for name, msgs := range cases {
		m := NewMirror()
		var err error
		for _, msg := range msgs {
			if err = m.Apply(context.Background(), msg); err != nil {
				break
			}
		}
		if !errors.Is(err, ErrScene) || !errors.Is(err, ErrFormat) {
			t.Errorf("%s: %v", name, err)
		}
		if m.Ready() {
			t.Errorf("%s: a mirror that refused stays ready", name)
		}
	}
	ops := make([]Op, 0, MaxNodes+1)
	for i := range MaxNodes + 1 {
		ops = append(ops, NodeOp{ID: uint64(i + 1)}) //nolint:gosec // a small loop index
	}
	if err := NewMirror().Apply(context.Background(), snap(ops...)); !errors.Is(err, ErrScene) {
		t.Errorf("node cap: %v", err)
	}
	chain := nodes()
	for i := range MaxDepth + 1 {
		id := uint64(i + 1) //nolint:gosec // a small loop index
		chain = append(chain, NodeOp{ID: id, Ctx: 1})
		if i > 0 {
			chain = append(chain, KidsOp{ID: id - 1, Kids: []uint64{id}})
		}
	}
	if err := NewMirror().Apply(context.Background(), snap(chain...)); !errors.Is(err, ErrScene) {
		t.Errorf("depth cap: %v", err)
	}
}

// What an honest tap does is accepted: a child listed before its NODE in the same message, a node moved between parents
// in one commit (in either op order), a dropped node let go by its parent, a context dropped with its nodes.
func TestMirrorAcceptsWhatATapDoes(t *testing.T) {
	cases := map[string][]Message{
		"child created after its listing": {snap(NodeOp{ID: 1, Ctx: 1}, KidsOp{ID: 1, Kids: []uint64{2}}, NodeOp{ID: 2, Ctx: 1})},
		"move, new list first": {snap(append(nodes(1, 2, 3), KidsOp{ID: 1, Kids: []uint64{3}})...),
			Commit{Seq: 2, Ops: []Op{KidsOp{ID: 2, Kids: []uint64{3}}, KidsOp{ID: 1}}}},
		"move, old list first": {snap(append(nodes(1, 2, 3), KidsOp{ID: 1, Kids: []uint64{3}})...),
			Commit{Seq: 2, Ops: []Op{KidsOp{ID: 1}, KidsOp{ID: 2, Kids: []uint64{3}}}}},
		"drop let go": {snap(append(nodes(1, 2), KidsOp{ID: 1, Kids: []uint64{2}})...),
			Commit{Seq: 2, Ops: []Op{KidsOp{ID: 1}, DropOp{ID: 2}}}},
		"context dropped": {snap(append(nodes(1, 2), KidsOp{ID: 1, Kids: []uint64{2}}, CtxOp{Ctx: 1, Root: 1})...),
			Commit{Seq: 2, Ops: []Op{CtxDropOp{Ctx: 1}}}},
	}
	for name, msgs := range cases {
		m := NewMirror()
		for _, msg := range msgs {
			if err := m.Apply(context.Background(), msg); err != nil {
				t.Errorf("%s: %v", name, err)
				break
			}
		}
	}
}

// A CTXDROP costs the context's own nodes: a stream of them over a large scene does not walk the scene each time.
func TestMirrorContextDropCostsItsOwnNodes(t *testing.T) {
	ops := make([]Op, 0, MaxNodes-10)
	for i := range MaxNodes - 300 {
		ops = append(ops, NodeOp{ID: uint64(i + 1), Ctx: 1}) //nolint:gosec // a small loop index
	}
	m := NewMirror()
	if err := m.Apply(context.Background(), snap(ops...)); err != nil {
		t.Fatal(err)
	}
	drops := make([]Op, 0, 200000)
	for i := range 200000 {
		drops = append(drops, CtxDropOp{Ctx: uint64(i + 2)}) //nolint:gosec // a small loop index
	}
	m.work = 0
	if err := m.Apply(context.Background(), Commit{Seq: 2, Ops: drops}); err != nil {
		t.Fatal(err)
	}
	if m.work > 2*len(drops) {
		t.Fatalf("200,000 drops of empty contexts over %d nodes visited %d nodes", m.Nodes(), m.work)
	}
}

func TestMirrorNamesTheImagesItUses(t *testing.T) {
	h := ImageHash(FormatA8, 1, 1, []byte{7})
	m := NewMirror()
	err := m.Apply(context.Background(), snap(NodeOp{ID: 1, Ctx: 1}, NodeOp{ID: 2, Ctx: 1},
		PropsOp{ID: 1, Groups: 1 << GContents, Contents: Contents{Kind: ContentsImage, Hash: h, W: 1, H: 1, Format: FormatA8}},
		PropsOp{ID: 2, Groups: 1 << GContents, Contents: Contents{Kind: ContentsImage, Hash: h, W: 1, H: 1, Format: FormatA8}}))
	if err != nil {
		t.Fatal(err)
	}
	if got := m.Images(); len(got) != 1 || got[0] != h {
		t.Fatalf("images %v", got)
	}
}

// Re-listing every node of a deep chain in one commit costs the chain once, not once per list.
func TestMirrorDeepChainRelistIsLinear(t *testing.T) {
	const depth = MaxDepth - 2
	ops := make([]Op, 0, 2*depth)
	relist := make([]Op, 0, depth)
	for i := range depth {
		id := uint64(i + 1) //nolint:gosec // a small loop index
		ops = append(ops, NodeOp{ID: id, Ctx: 1})
		if i > 0 {
			ops = append(ops, KidsOp{ID: id - 1, Kids: []uint64{id}})
			relist = append(relist, KidsOp{ID: id - 1, Kids: []uint64{id}})
		}
	}
	m := NewMirror()
	if err := m.Apply(context.Background(), snap(ops...)); err != nil {
		t.Fatal(err)
	}
	commitOps := make([]Op, 0, 400*len(relist))
	for range 400 {
		commitOps = append(commitOps, relist...)
	}
	m.work = 0
	if err := m.Apply(context.Background(), Commit{Seq: 2, Ops: commitOps}); err != nil {
		t.Fatal(err)
	}
	if m.work > 4*depth {
		t.Fatalf("%d KIDS ops over a %d-deep chain visited %d nodes", len(commitOps), depth, m.work)
	}
}

// FuzzMirror: no message the codec accepts makes the mirror panic, whatever scene it lands on.
// Run: go test ./domain/fls1 -run '^$' -fuzz FuzzMirror -fuzztime 2m
func FuzzMirror(f *testing.F) {
	scene := sceneOf(f, "push-pop")
	for i, m := range scene {
		if i%3 == 0 {
			f.Add(encoded(f, m))
		}
	}
	f.Fuzz(func(t *testing.T, b []byte) {
		msg, err := Decode(b, nil)
		if err != nil {
			return
		}
		m := NewMirror()
		if err = m.Apply(context.Background(), scene[0]); err != nil {
			t.Fatal(err)
		}
		if err = m.Apply(context.Background(), msg); err != nil {
			if !errors.Is(err, ErrScene) {
				t.Fatalf("refusal outside ErrScene: %v", err)
			}
			return
		}
		s := m.Snapshot(1)
		if err = NewMirror().Apply(context.Background(), s); err != nil {
			t.Fatalf("the mirror's own snapshot is refused: %v", err)
		}
		frame, err := AppendFrame(nil, s) // what the mirror accepted, one checkpoint carries
		if err != nil {
			t.Fatalf("the mirror's own snapshot cannot be framed: %v", err)
		}
		if got := len(frame) - 4 - snapshotHead(s); got != m.Bytes() || len(s.Ops) != m.ops {
			t.Fatalf("the mirror counts %d bytes / %d ops, its snapshot holds %d / %d", m.Bytes(), m.ops, got, len(s.Ops))
		}
	})
}
