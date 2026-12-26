package fls1

import (
	"bytes"
	"errors"
	"fmt"
	"maps"
	"math/rand/v2"
	"slices"
	"testing"
	"time"
)

// held is the scene as bytes, whatever message brought it: a group that holds its default is left out, as if never named.
func held(t testing.TB, s Snapshot) []byte {
	t.Helper()
	m := NewMirror()
	if err := m.Apply(t.Context(), s); err != nil {
		t.Fatal(err)
	}
	for _, n := range m.nodes {
		bare := PropsOp{ID: n.props.ID}
		n.props.Groups = changedGroups(&bare, &n.props) // no group of bare's: all of them
		for g := range GroupCount {
			one, dflt := n.props, groupDefaults
			one.Groups, dflt.Groups, dflt.ID = 1<<g, 1<<g, one.ID
			if n.props.Has(g) && groupDefaults.Has(g) && changedGroups(&dflt, &one) == 0 {
				n.props.Groups &^= 1 << g
			}
		}
	}
	return encoded(t, m.Snapshot(1))
}

// follow plays a tap's messages to a viewer as the host does, and checks after each one that the viewer holds the tap's
// scene, by the host's account (Scene) and by its own mirror of what it was sent. It returns the bytes in and out.
func follow(t testing.TB, name string, scene []Message) (in, out int) {
	t.Helper()
	tap, viewer, far := NewMirror(), NewViewer(), NewMirror()
	for i, msg := range scene {
		if err := tap.Apply(t.Context(), msg); err != nil {
			t.Fatalf("%s message %d: the tap's: %v", name, i, err)
		}
		var sent Message
		if _, snapshot := msg.(Snapshot); snapshot {
			sent = viewer.Snapshot(tap, 1)
		} else {
			sent = Commit{Seq: 1, Ops: viewer.Commit(tap)}
			in += len(encoded(t, msg))
			out += len(encoded(t, sent))
		}
		if len(viewer.ids) != len(tap.nodes) {
			t.Fatalf("%s message %d: %d ids for %d nodes", name, i, len(viewer.ids), len(tap.nodes))
		}
		b := encoded(t, sent) // a viewer's decoder takes it
		back, err := Decode(b, nil)
		if err != nil {
			t.Fatalf("%s message %d does not decode: %v", name, i, err)
		}
		if err := far.Apply(t.Context(), back); err != nil {
			t.Fatalf("%s message %d: the viewer's: %v", name, i, err)
		}
		far.media = tap.media
		if !bytes.Equal(held(t, far.Snapshot(1)), held(t, viewer.Scene(tap, 1))) {
			t.Fatalf("%s message %d: the viewer holds another scene", name, i)
		}
	}
	return in, out
}

// The recorded routes reach the viewer as the same scenes. Their tap kept its ids, so there is little to save: pairing a new
// layer with an unlike one may cost a few bytes, never more than 2 %.
func TestAViewerHoldsTheTapsScene(t *testing.T) {
	for _, route := range routes {
		in, out := follow(t, route, sceneOf(t, route))
		t.Logf("%s: commits %d bytes in, %d out", route, in, out)
		if out > in+in/50 {
			t.Errorf("%s: the commits grew from %d to %d bytes", route, in, out)
		}
	}
}

// One label moves in a row 16 layers down: the tap replaces the whole chain, the viewer gets one property group.
func TestAReplacedChainCostsWhatChanged(t *testing.T) {
	const deep = 16
	chain := func(base uint64, x float32) []Op {
		ops := make([]Op, 0, 3*deep)
		for i := range uint64(deep) {
			p := PropsOp{ID: base + i, Groups: 1<<GBounds | 1<<GPosition | 1<<GName, Bounds: Rect{0, 0, 100, 40}, Name: fmt.Sprint("layer ", i)}
			if i == deep-1 {
				p.Position[0] = x
			}
			ops = append(ops, NodeOp{ID: base + i, Ctx: 1}, p)
		}
		for i := range uint64(deep - 1) {
			ops = append(ops, KidsOp{ID: base + i, Kids: []uint64{base + i + 1}})
		}
		return append(ops, CtxOp{Ctx: 1, Root: base})
	}
	scene := []Message{snap(chain(1, 0)...)}
	for k := range uint64(10) {
		ops := chain(100*(k+1), float32(k+1))
		for i := range uint64(deep) {
			ops = append(ops, DropOp{ID: max(100*k, 1) + i})
		}
		scene = append(scene, Commit{Seq: uint32(k) + 2, Ops: ops}) //nolint:gosec // 0..9
	}
	in, out := follow(t, "chain", scene)
	t.Logf("%d bytes in, %d out", in, out)
	if each := out / 10; each > 30 {
		t.Errorf("a commit that moves one layer is %d bytes", each)
	}
	tap, viewer := NewMirror(), NewViewer()
	for _, m := range scene {
		if err := tap.Apply(t.Context(), m); err != nil {
			t.Fatal(err)
		}
		if _, first := m.(Snapshot); first {
			viewer.Snapshot(tap, 1)
		} else if ops := viewer.Commit(tap); len(ops) != 1 {
			t.Fatalf("%d ops: %+v", len(ops), ops)
		}
	}
}

// A page comes in before another one, or a layer around it, and the tap replaces every node above the page's rows: the layers of
// the page that was there keep their ids, and only what came is new. (By their places alone the new page got the old one's id.)
func TestAPageBesideAnotherKeepsItsIDs(t *testing.T) {
	box := func(id uint64, kids ...uint64) []Op {
		ops := []Op{NodeOp{ID: id, Ctx: 1}, PropsOp{ID: id, Groups: 1 << GBounds, Bounds: Rect{0, 0, 402, 874}}}
		if len(kids) > 0 {
			ops = append(ops, KidsOp{ID: id, Kids: kids})
		}
		return ops
	}
	// 1 the root, 2 the pages, 3 the page, 4 its list, 5 to 7 the rows
	first := slices.Concat(box(5), box(6), box(7), box(4, 5, 6, 7), box(3, 4), box(2, 3), box(1, 2), []Op{CtxOp{Ctx: 1, Root: 1}})
	drops := []Op{DropOp{ID: 1}, DropOp{ID: 2}, DropOp{ID: 3}, DropOp{ID: 4}}
	for name, c := range map[string]struct {
		ops  []Op
		made int
	}{
		// 11 to 14 are 1 to 4 again; 20 and 21 are the new page and its list, 30 a layer around the page
		"a page before it":         {slices.Concat(box(21), box(20, 21), box(14, 5, 6, 7), box(13, 14), box(12, 20, 13), box(11, 12)), 2},
		"a page after it":          {slices.Concat(box(21), box(20, 21), box(14, 5, 6, 7), box(13, 14), box(12, 13, 20), box(11, 12)), 2},
		"a layer around it":        {slices.Concat(box(14, 5, 6, 7), box(13, 14), box(30, 13), box(12, 30), box(11, 12)), 1},
		"a page, and a row leaves": {slices.Concat(box(21), box(20, 21), box(14, 6, 7), box(13, 14), box(12, 20, 13), box(11, 12), []Op{DropOp{ID: 5}}), 2},
	} {
		tap, viewer := NewMirror(), NewViewer()
		if err := tap.Apply(t.Context(), snap(first...)); err != nil {
			t.Fatal(err)
		}
		viewer.Snapshot(tap, 1)
		page, list := viewer.id(3), viewer.id(4)
		commit := Commit{Seq: 2, Ops: slices.Concat(c.ops, []Op{CtxOp{Ctx: 1, Root: 11}}, drops)}
		if err := tap.Apply(t.Context(), commit); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		made := 0
		for _, op := range viewer.Commit(tap) {
			if _, ok := op.(NodeOp); ok {
				made++
			}
		}
		if viewer.id(13) != page || viewer.id(14) != list || made != c.made {
			t.Errorf("%s: the page is %d and was %d, its list %d and was %d, %d nodes made, want %d", name, viewer.id(13), page, viewer.id(14), list, made, c.made)
		}
		follow(t, name, []Message{snap(first...), commit})
	}
}

// A SNAPSHOT for all (another viewer came) brings the same scene under other ids of the tap: the viewer's stay with the layers, also
// when a page has come in meanwhile. After a mirror that broke, or in the first scene, they start at 1.
func TestNumbersStayOverASnapshot(t *testing.T) {
	box := func(id uint64, h float32, kids ...uint64) []Op {
		ops := []Op{NodeOp{ID: id, Ctx: 1}, PropsOp{ID: id, Groups: 1 << GBounds, Bounds: Rect{0, 0, 402, h}}}
		if len(kids) > 0 {
			ops = append(ops, KidsOp{ID: id, Kids: kids})
		}
		return ops
	}
	// the root, the pages, the page, its list, three rows
	first := slices.Concat(box(1, 874, 2), box(2, 874, 3), box(3, 874, 4), box(4, 5000, 5, 6, 7), box(5, 40), box(6, 50), box(7, 40), []Op{CtxOp{Ctx: 1, Root: 1}})
	again := slices.Concat(box(9, 874, 8), box(8, 874, 20, 7), box(20, 800, 21), box(21, 700), box(7, 874, 6), box(6, 5000, 3, 2, 1), box(3, 40), box(2, 50), box(1, 40),
		[]Op{CtxOp{Ctx: 1, Root: 9}})
	tap, viewer := NewMirror(), NewViewer()
	apply := func(m Message) {
		t.Helper()
		if err := tap.Apply(t.Context(), m); err != nil {
			t.Fatal(err)
		}
	}
	apply(snap(first...))
	viewer.Snapshot(tap, 1)
	was := map[string]uint64{"root": viewer.id(1), "pages": viewer.id(2), "page": viewer.id(3), "list": viewer.id(4), "row 1": viewer.id(5), "row 2": viewer.id(6), "row 3": viewer.id(7)}
	apply(Commit{Seq: 2, Ops: []Op{PropsOp{ID: 5, Groups: 1 << GOpacity, Opacity: 0.5}}})
	viewer.Commit(tap)
	apply(snap(again...))
	far := NewMirror()
	if err := far.Apply(t.Context(), viewer.Snapshot(tap, 3)); err != nil {
		t.Fatal(err)
	}
	now := map[string]uint64{"root": viewer.id(9), "pages": viewer.id(8), "page": viewer.id(7), "list": viewer.id(6), "row 1": viewer.id(3), "row 2": viewer.id(2), "row 3": viewer.id(1)}
	if !maps.Equal(was, now) {
		t.Errorf("the numbers were %v and are %v", was, now)
	}
	if a, b := viewer.id(20), viewer.id(21); a <= 7 || b <= 7 || a == b || far.Nodes() != 9 {
		t.Errorf("the new page is %d with %d, of %d nodes", a, b, far.Nodes())
	}
	tap = NewMirror() // a refusal: the session starts a new one
	apply(snap(first...))
	if viewer.Snapshot(tap, 4); viewer.id(1) != 1 {
		t.Errorf("without a scene before, the root is %d", viewer.id(1))
	}
}

// tapTree is a made-up app whose tap names layers as the real one does: a changed layer and all its ancestors are new nodes.
type tapTree struct {
	r    *rand.Rand
	next uint64
}

type tapLayer struct {
	mask  *tapLayer
	kids  []*tapLayer
	anims []AnimOp
	props PropsOp
	id    uint64
	ctx   uint64
	kind  uint8
	fresh bool // made since the last message
}

func (g *tapTree) layer(ctx uint64, depth int) *tapLayer {
	g.next++
	l := &tapLayer{id: g.next, ctx: ctx, kind: []uint8{KindLayer, KindLayer, KindLayer, KindShape}[g.r.IntN(4)], fresh: true}
	g.restyle(l)
	if depth > 0 {
		for range g.r.IntN(5) {
			l.kids = append(l.kids, g.layer(ctx, depth-1))
		}
	}
	if g.r.IntN(8) == 0 {
		l.mask = g.layer(ctx, 0)
	}
	return l
}

func (g *tapTree) restyle(l *tapLayer) {
	l.props = PropsOp{}
	set := func(bit int) bool {
		if g.r.IntN(2) == 0 {
			l.props.Groups |= 1 << bit
			return true
		}
		return false
	}
	if set(GPosition) {
		l.props.Position = [2]float32{float32(g.r.IntN(3)), 0}
	}
	if set(GOpacity) {
		l.props.Opacity = float32(g.r.IntN(3)) / 2
	}
	if set(GCorners) {
		l.props.Corners = Corners{Radius: float32(g.r.IntN(2)), Masked: 15}
	}
	if set(GTransform) {
		l.props.Transform = Mat{1, 0, 0, 1, float32(g.r.IntN(2)), 0}
	}
	if set(GUnsupported) {
		l.props.Unsupported = []string{"shadow"}
	}
	if l.kind == KindShape && g.r.IntN(4) != 0 {
		l.props.Groups |= 1 << GShape
		l.props.Shape = Shape{LineWidth: float32(g.r.IntN(3))}
	}
	l.anims = nil
	for _, key := range []string{"a", "b", "c", "d"} {
		if g.r.IntN(6) == 0 {
			l.anims = append(l.anims, AnimOp{Key: key, Anim: Animation{Duration: float32(1 + g.r.IntN(2)), Speed: 1, KeyPath: "opacity",
				Body: Basic{From: AFloat(0), To: AFloat(1)}}})
		}
	}
	g.r.Shuffle(len(l.anims), func(i, j int) { l.anims[i], l.anims[j] = l.anims[j], l.anims[i] })
}

// change edits a few layers; every layer on the way to one is a new node.
func (g *tapTree) change(l *tapLayer, depth int) *tapLayer {
	g.next++
	n := *l
	n.id, n.fresh = g.next, true
	n.kids = append([]*tapLayer(nil), l.kids...)
	switch g.r.IntN(7) {
	case 0:
		g.restyle(&n)
	case 1:
		at := g.r.IntN(len(n.kids) + 1)
		n.kids = append(n.kids[:at:at], append([]*tapLayer{g.layer(n.ctx, min(depth, 1))}, n.kids[at:]...)...)
	case 2:
		if len(n.kids) > 0 {
			at := g.r.IntN(len(n.kids))
			n.kids = append(n.kids[:at:at], n.kids[at+1:]...)
		}
	case 3:
		g.r.Shuffle(len(n.kids), func(i, j int) { n.kids[i], n.kids[j] = n.kids[j], n.kids[i] })
	case 4:
		if n.mask = nil; g.r.IntN(2) == 0 {
			n.mask = g.layer(n.ctx, 0)
		}
	case 5: // the layer is the same, its objects are new
	}
	for i := range n.kids {
		if depth > 0 && g.r.IntN(3) == 0 {
			n.kids[i] = g.change(n.kids[i], depth-1)
		}
	}
	return &n
}

func (l *tapLayer) walk(visit func(*tapLayer)) {
	visit(l)
	if l.mask != nil {
		l.mask.walk(visit)
	}
	for _, k := range l.kids {
		k.walk(visit)
	}
}

// ops describes the fresh layers under roots whole and drops the ones of before that are not there any more.
func (g *tapTree) ops(roots map[uint64]*tapLayer, before map[uint64]struct{}) (ops []Op, now map[uint64]struct{}) {
	now = map[uint64]struct{}{}
	var after []Op
	for c := uint64(1); c <= 3; c++ {
		root := roots[c]
		if root == nil {
			continue
		}
		root.walk(func(l *tapLayer) {
			now[l.id] = struct{}{}
			if !l.fresh {
				return
			}
			l.fresh = false
			ops = append(ops, NodeOp{ID: l.id, Kind: l.kind, Ctx: l.ctx})
			p := l.props
			if p.ID = l.id; l.mask != nil {
				p.Groups |= 1 << GMask
				p.MaskNode = l.mask.id
			}
			if p.Groups != 0 {
				ops = append(ops, p)
			}
			for _, a := range l.anims {
				a.ID = l.id
				ops = append(ops, a)
			}
			if len(l.kids) > 0 {
				ids := make([]uint64, len(l.kids))
				for i, k := range l.kids {
					ids[i] = k.id
				}
				after = append(after, KidsOp{ID: l.id, Kids: ids})
			}
		})
		after = append(after, CtxOp{Ctx: c, Root: root.id})
	}
	ops = append(ops, after...)
	for id := range g.next {
		if _, had := before[id+1]; had {
			if _, has := now[id+1]; !has {
				ops = append(ops, DropOp{ID: id + 1})
			}
		}
	}
	return ops, now
}

// Whatever a tap does with its layers, the viewer holds the same scene: 300 made-up apps, 12 commits each, with layers
// changed, added, removed, reordered and replaced unchanged, masks, animations in any order, contexts that come and go.
func TestAViewerHoldsTheSceneOfAnyTap(t *testing.T) {
	var in, out int
	for seed := range uint64(300) {
		g := &tapTree{r: rand.New(rand.NewPCG(seed, 1))} //nolint:gosec // a test's dice
		roots := map[uint64]*tapLayer{1: g.layer(1, 4), 2: g.layer(2, 2)}
		ops, now := g.ops(roots, nil)
		scene := []Message{snap(ops...)}
		for i := range uint32(12) {
			var drops []Op
			for c := uint64(1); c <= 3; c++ {
				switch {
				case roots[c] == nil:
					if g.r.IntN(2) == 0 {
						roots[c] = g.layer(c, 2)
					}
				case g.r.IntN(12) == 0: // the context goes, its nodes with it; sometimes it is back in the same commit
					roots[c].walk(func(l *tapLayer) { delete(now, l.id) })
					drops = append(drops, CtxDropOp{Ctx: c})
					if delete(roots, c); g.r.IntN(2) == 0 {
						roots[c] = g.layer(c, 2)
					}
				case g.r.IntN(4) != 0:
					roots[c] = g.change(roots[c], 4)
				}
			}
			ops, now = g.ops(roots, now)
			scene = append(scene, Commit{Seq: i + 2, Media: float64(i), Ops: append(drops, ops...)})
		}
		a, b := follow(t, fmt.Sprint("seed ", seed), scene)
		in, out = in+a, out+b
	}
	t.Logf("%d bytes in, %d out", in, out)
}

// An id names one node for the life of a stream: a message that makes it again after dropping it is refused.
func TestAnIDIsNotMadeAgainInOneCommit(t *testing.T) {
	m := NewMirror()
	if err := m.Apply(t.Context(), snap(nodes(1, 2)...)); err != nil {
		t.Fatal(err)
	}
	if err := m.Apply(t.Context(), Commit{Seq: 2, Ops: []Op{DropOp{ID: 2}, NodeOp{ID: 2, Ctx: 1}}}); !errors.Is(err, ErrScene) {
		t.Fatalf("made again: %v", err)
	}
}

// Commits whose pairs are easy to get wrong: each must still leave the viewer with the tap's scene, in as few ops as said.
func TestAViewerOfAwkwardCommits(t *testing.T) {
	in := func(id, ctx uint64) Op { return NodeOp{ID: id, Ctx: ctx} }
	kids := func(id uint64, kids ...uint64) Op { return KidsOp{ID: id, Kids: kids} }
	masked := func(id, by uint64) Op { return PropsOp{ID: id, Groups: 1 << GMask, MaskNode: by} }
	path := func(x float32) Op { return PathOp{Hash: Hash{1}, Verbs: []byte{0}, Floats: []float32{x, 0}} }
	cases := []struct {
		name          string
		first, second []Op
		ops           int
	}{
		{"the new child is in another context", []Op{in(1, 1), in(2, 1), kids(1, 2)}, []Op{in(3, 2), kids(1, 3), DropOp{ID: 2}}, 3},
		{"the child's context went", []Op{in(1, 1), in(2, 2), kids(1, 2), CtxOp{Ctx: 2, Root: 2}},
			[]Op{CtxDropOp{Ctx: 2}, in(3, 2), kids(1, 3)}, 3},
		{"one mask of two nodes becomes two", []Op{in(1, 1), in(2, 1), in(3, 1), masked(1, 3), masked(2, 3)},
			[]Op{in(4, 1), in(5, 1), masked(1, 4), masked(2, 5), DropOp{ID: 3}}, 2},
		{"a masked layer and its mask are replaced", []Op{in(1, 1), in(2, 1), in(3, 1), kids(1, 2), masked(2, 3)},
			[]Op{in(4, 1), in(5, 1), kids(1, 4), masked(4, 5), DropOp{ID: 2}, DropOp{ID: 3}}, 0},
		{"a path, again, and changed", []Op{in(1, 1), path(1)}, []Op{path(1), path(2)}, 1},
		{"the same path again", []Op{in(1, 1), path(1)}, []Op{path(1)}, 0},
		{"a context's root is named again", []Op{in(1, 1), CtxOp{Ctx: 1, Root: 1}}, []Op{CtxOp{Ctx: 1, Root: 1}}, 0},
	}
	for _, c := range cases {
		scene := []Message{snap(c.first...), Commit{Seq: 2, Ops: c.second}}
		follow(t, c.name, scene)
		tap, viewer := NewMirror(), NewViewer()
		if err := tap.Apply(t.Context(), scene[0]); err != nil {
			t.Fatal(err)
		}
		viewer.Snapshot(tap, 1)
		if err := tap.Apply(t.Context(), scene[1]); err != nil {
			t.Fatal(err)
		}
		if ops := viewer.Commit(tap); len(ops) != c.ops {
			t.Errorf("%s: %d ops, want %d: %+v", c.name, len(ops), c.ops, ops)
		}
	}
}

// masked is a layer that may have another as its mask.
func masked(id, mask uint64) []Op {
	p := PropsOp{ID: id, Groups: 1 << GBounds, Bounds: Rect{0, 0, 10, 10}}
	if mask != 0 {
		p.Groups, p.MaskNode = p.Groups|1<<GMask, mask
	}
	return []Op{NodeOp{ID: id, Ctx: 1}, p}
}

// numbers applies two SNAPSHOTs and returns the ids of the layers in the second one as a viewer gets it.
func numbers(t *testing.T, scenes ...[]Op) []uint64 {
	t.Helper()
	m, v := NewMirror(), NewViewer()
	var got Snapshot
	for i, ops := range scenes {
		if err := m.Apply(t.Context(), snap(ops...)); err != nil {
			t.Fatal(err)
		}
		done := make(chan Snapshot, 1)
		go func() { done <- v.Snapshot(m, uint32(i)+1) }() //nolint:gosec // two scenes
		select {
		case got = <-done:
		case <-time.After(5 * time.Second):
			t.Fatal("the scene's layers are still being paired after 5 s")
		}
	}
	var ids []uint64
	for _, op := range got.Ops {
		if n, ok := op.(NodeOp); ok {
			ids = append(ids, n.ID)
		}
	}
	return ids
}

// A layer that more than one other names is paired once.
func TestALayerIsPairedOnce(t *testing.T) {
	scene := slices.Concat(masked(1, 0), masked(2, 3), masked(3, 2), []Op{KidsOp{ID: 1, Kids: []uint64{2}}, CtxOp{Ctx: 1, Root: 1}})
	if ids := numbers(t, scene, scene); len(ids) != 3 {
		t.Fatalf("%d layers of 3", len(ids))
	}
}

// A layer that is a mask and somebody's child now keeps the number of the first of the two that stood there.
func TestALayerThatIsNamedTwiceKeepsItsFirstNumber(t *testing.T) {
	scene := func(child uint64) *Mirror {
		m := NewMirror()
		ops := slices.Concat(masked(1, 0), masked(2, 4), masked(3, 0), masked(4, 0), masked(5, 0),
			[]Op{KidsOp{ID: 1, Kids: []uint64{2, 3}}, KidsOp{ID: 3, Kids: []uint64{child}}, CtxOp{Ctx: 1, Root: 1}})
		if err := m.Apply(t.Context(), snap(ops...)); err != nil {
			t.Fatal(err)
		}
		return m
	}
	if same := sameScene(scene(5), scene(4)); same[4] != 4 {
		t.Fatalf("the mask has the number of %d", same[4])
	}
}

// A layer that was both a mask and somebody's child gives its number to one of the two that stand there now.
func TestTwoLayersNeverShareANumber(t *testing.T) {
	both := slices.Concat(masked(1, 0), masked(2, 4), masked(3, 0), masked(4, 0),
		[]Op{KidsOp{ID: 1, Kids: []uint64{2, 3}}, KidsOp{ID: 3, Kids: []uint64{4}}, CtxOp{Ctx: 1, Root: 1}})
	apart := slices.Concat(masked(1, 0), masked(2, 4), masked(3, 0), masked(4, 0), masked(5, 0),
		[]Op{KidsOp{ID: 1, Kids: []uint64{2, 3}}, KidsOp{ID: 3, Kids: []uint64{5}}, CtxOp{Ctx: 1, Root: 1}})
	ids := numbers(t, both, apart)
	slices.Sort(ids)
	if len(ids) != 5 || len(slices.Compact(ids)) != 5 {
		t.Fatalf("the layers' numbers are %v", ids)
	}
}
