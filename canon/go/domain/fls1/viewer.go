package fls1

import (
	"bytes"
	"maps"
	"slices"
)

// Viewer turns a tap's messages into the ones a viewer gets: the same scene under node ids of the host's own, and commits that
// carry only what changed.
//
// Core Animation replaces a layer's render object, and every ancestor's, each time the layer changes, and the tap names nodes
// by those objects. So a tap's commit for one moving row is 17 new nodes, their whole contents and 17 drops. Viewer pairs each
// new node with the one it replaced, keeps that one's id and sends the difference. A pair is a guess about bytes only: what
// the viewer holds after a commit is the tap's scene whatever was paired.
//
// Use it after Mirror.Apply: Snapshot starts the ids again, Commit needs the Mirror that has just applied that commit.
type Viewer struct {
	ids  map[uint64]uint64 // the tap's id -> the viewer's, for every node the mirror holds
	next uint64
}

// NewViewer returns a Viewer; it is ready after the first Snapshot.
func NewViewer() *Viewer { return &Viewer{ids: map[uint64]uint64{}} }

// Snapshot names every node of m anew and returns the whole scene: what a viewer gets for the tap's SNAPSHOT.
func (v *Viewer) Snapshot(m *Mirror, seq uint32) Snapshot {
	clear(v.ids)
	v.next = 0
	for _, id := range slices.Sorted(maps.Keys(m.nodes)) {
		v.next++
		v.ids[id] = v.next
	}
	return v.Scene(m, seq)
}

// Scene is the whole scene under the ids the viewer already has: a checkpoint.
func (v *Viewer) Scene(m *Mirror, seq uint32) Snapshot {
	s := m.Snapshot(seq)
	for i, op := range s.Ops {
		s.Ops[i] = mapOp(op, v.id)
	}
	return s
}

// id is the viewer's id of a tap's node, 0 (none) for a node the scene does not hold.
func (v *Viewer) id(tap uint64) uint64 { return v.ids[tap] }

// Commit returns the ops that bring a viewer from the scene before m's last commit to the scene after it, none if they are
// the same. Its cost is what the commit touched.
func (v *Viewer) Commit(m *Mirror) []Op {
	d := delta{m: m, before: map[uint64]uint64{}, pairs: map[uint64]uint64{}, paired: map[uint64]struct{}{}}
	d.pairUp()
	for id := range m.was {
		if d.gone(id) {
			d.before[id] = v.ids[id]
			delete(v.ids, id)
		}
	}
	made := d.made()
	for _, id := range made {
		if old, ok := d.pairs[id]; ok {
			v.ids[id] = d.before[old]
			continue
		}
		v.next++
		v.ids[id] = v.next
	}
	d.after = v.id
	return d.ops(made)
}

// delta is one commit's difference, from what the mirror kept of the scene before it.
type delta struct {
	m      *Mirror
	before map[uint64]uint64   // the viewer ids of the tap nodes that went
	pairs  map[uint64]uint64   // new node -> the one it replaced
	paired map[uint64]struct{} // replaced nodes that have their pair
	after  func(uint64) uint64
}

// gone says the commit dropped the node.
func (d *delta) gone(id uint64) bool {
	_, was := d.m.was[id]
	return was && d.m.nodes[id] == nil
}

// made is the nodes of this commit that are still there, in id order.
func (d *delta) made() []uint64 {
	ids := make([]uint64, 0, len(d.m.made))
	for _, id := range slices.Sorted(maps.Keys(d.m.made)) {
		if d.m.nodes[id] != nil {
			ids = append(ids, id)
		}
	}
	return ids
}

// old is the viewer's id of a node as the scene before the commit named it.
func (d *delta) old(tap uint64) uint64 {
	if id, ok := d.before[tap]; ok {
		return id
	}
	if _, made := d.m.made[tap]; made {
		return 0
	}
	return d.after(tap)
}

// pairUp walks down from every context root, child list and mask the commit changed, pairing new nodes with the gone ones in
// their places.
func (d *delta) pairUp() {
	type place struct{ from, to *mnode }
	var todo []place
	try := func(from, to uint64) {
		a, b := d.m.was[from], d.m.nodes[to]
		if from == 0 || to == 0 || b == nil || !d.gone(from) || !d.replaces(a, b) {
			return
		}
		if _, made := d.m.made[to]; !made {
			return
		}
		if _, done := d.pairs[to]; done {
			return
		}
		if _, done := d.paired[from]; done {
			return
		}
		d.pairs[to], d.paired[from] = from, struct{}{}
		todo = append(todo, place{a, b})
	}
	for _, c := range slices.Sorted(maps.Keys(d.m.roots)) {
		try(d.m.roots[c], d.m.ctxs[c])
	}
	for _, id := range slices.Sorted(maps.Keys(d.m.was)) {
		if !d.gone(id) {
			todo = append(todo, place{d.m.was[id], d.m.nodes[id]})
		}
	}
	for len(todo) > 0 {
		p := todo[len(todo)-1]
		todo = todo[:len(todo)-1]
		try(p.from.props.MaskNode, p.to.props.MaskNode)
		d.align(p.from.kids, p.to.kids, try)
	}
}

// replaces says b may keep a's id: the same kind in the same context, and every group a had and b has not has a default to
// go back to.
func (d *delta) replaces(a, b *mnode) bool {
	if a.kind != b.kind || a.ctx != b.ctx {
		return false
	}
	if _, dropped := d.m.ctxGone[a.ctx]; dropped {
		return false
	}
	return a.props.Groups&^b.props.Groups&^groupDefaults.Groups == 0
}

// align pairs two child lists: the children both hold are fixed points, and between two of them the gone children pair with
// the new ones in order, each with the next of its kind.
func (d *delta) align(from, to []uint64, try func(from, to uint64)) {
	if slices.Equal(from, to) {
		return
	}
	var seg uint64
	runs := map[uint64][]uint64{} // fixed point -> the gone children after it
	for _, c := range from {
		if d.gone(c) {
			runs[seg] = append(runs[seg], c)
		} else {
			seg = c
		}
	}
	seg = 0
	var next [KindCount]int // the next gone child to look at, for each kind
	for _, c := range to {
		if _, made := d.m.made[c]; !made {
			seg, next = c, [KindCount]int{}
			continue
		}
		n := d.m.nodes[c]
		if n == nil {
			continue
		}
		run := runs[seg]
		for i := next[n.kind]; i < len(run); i++ {
			next[n.kind] = i + 1
			if old := d.m.was[run[i]]; old != nil && old.kind == n.kind {
				try(run[i], c)
				break
			}
		}
	}
}

// ops writes the difference: contexts dropped, paths, nodes, then each node's properties, children and animations, the nodes
// dropped, the contexts.
func (d *delta) ops(made []uint64) []Op {
	var ops []Op
	for _, c := range slices.Sorted(maps.Keys(d.m.ctxGone)) {
		ops = append(ops, CtxDropOp{Ctx: c})
	}
	for _, h := range d.m.drawn {
		ops = append(ops, d.m.paths[h])
	}
	type change struct{ from, to *mnode }
	changes := make([]change, 0, len(made)+len(d.m.was))
	blank := &mnode{} // what a node holds when a NODE makes it
	for _, id := range made {
		to := d.m.nodes[id]
		if to == nil {
			continue
		}
		if from := d.m.was[d.pairs[id]]; from != nil {
			changes = append(changes, change{from, to})
			continue
		}
		ops = append(ops, NodeOp{ID: d.after(id), Kind: to.kind, Ctx: to.ctx})
		changes = append(changes, change{blank, to})
	}
	was := slices.Sorted(maps.Keys(d.m.was))
	for _, id := range was {
		if !d.gone(id) {
			changes = append(changes, change{d.m.was[id], d.m.nodes[id]})
		}
	}
	for _, c := range changes {
		ops = d.props(ops, c.from, c.to)
	}
	for _, c := range changes {
		ops = d.kids(ops, c.from, c.to)
	}
	for _, c := range changes {
		ops = d.anims(ops, c.from, c.to)
	}
	for _, id := range was {
		n := d.m.was[id]
		if _, kept := d.paired[id]; n == nil || kept || !d.gone(id) {
			continue
		}
		if _, dropped := d.m.ctxGone[n.ctx]; !dropped {
			ops = append(ops, DropOp{ID: d.before[id]})
		}
	}
	for _, c := range slices.Sorted(maps.Keys(d.m.roots)) {
		root, held := d.m.ctxs[c]
		_, dropped := d.m.ctxGone[c]
		if held && (dropped || d.m.roots[c] == 0 || d.old(d.m.roots[c]) != d.after(root)) {
			ops = append(ops, CtxOp{Ctx: c, Root: d.after(root)})
		}
	}
	return ops
}

// props adds the groups of to that a viewer holding from does not have; a group to no longer has goes back to its default.
func (d *delta) props(ops []Op, from, to *mnode) []Op {
	now := mapProps(&to.props, d.after)
	now.ID = d.after(to.props.ID)
	was := mapProps(&from.props, d.old)
	now.Groups = changedGroups(&was, &now)
	if now.Groups == 0 {
		return ops
	}
	return append(ops, now)
}

// changedGroups is the groups whose values differ, and gives now the default of each group only was has.
func changedGroups(was, now *PropsOp) uint64 {
	gone := was.Groups &^ now.Groups & groupDefaults.Groups
	if gone != 0 {
		back := groupDefaults
		back.Groups = gone
		mergeProps(now, &back)
	}
	a, b := *was, *now
	var changed uint64
	var wa, wb writer
	for g := range GroupCount {
		if !now.Has(g) {
			continue
		}
		if !was.Has(g) {
			changed |= 1 << g
			continue
		}
		a.Groups, b.Groups, a.ID, b.ID = 1<<g, 1<<g, 0, 0
		wa.b, wb.b = wa.b[:0], wb.b[:0]
		wa.props(&a)
		wb.props(&b)
		if !bytes.Equal(wa.b, wb.b) {
			changed |= 1 << g
		}
	}
	return changed
}

func (d *delta) kids(ops []Op, from, to *mnode) []Op {
	now := mapIDs(to.kids, d.after)
	if slices.Equal(mapIDs(from.kids, d.old), now) {
		return ops
	}
	return append(ops, KidsOp{ID: d.after(to.props.ID), Kids: now})
}

// anims brings a node's animations from one list to the other. Their order counts (additive ones stack), and an ANIM puts its
// key last, so only the ones that still open the list in their old order stay as they are.
func (d *delta) anims(ops []Op, from, to *mnode) []Op {
	id := d.after(to.props.ID)
	was, stay, at := from.anims, 0, 0
	for ; stay < len(to.anims); stay++ {
		i := slices.IndexFunc(was[at:], func(a manim) bool { return a.op.Key == to.anims[stay].op.Key })
		if i < 0 || !sameAnim(mapAnim(was[at+i].op.Anim, d.old), mapAnim(to.anims[stay].op.Anim, d.after)) {
			break
		}
		at += i + 1
	}
	for _, a := range was {
		if !slices.ContainsFunc(to.anims, func(b manim) bool { return b.op.Key == a.op.Key }) {
			ops = append(ops, UnanimOp{ID: id, Key: a.op.Key})
		}
	}
	for _, a := range to.anims[stay:] {
		ops = append(ops, AnimOp{ID: id, Key: a.op.Key, Anim: mapAnim(a.op.Anim, d.after)})
	}
	return ops
}

func sameAnim(a, b Animation) bool {
	var wa, wb writer
	wa.anim(&a)
	wb.anim(&b)
	return bytes.Equal(wa.b, wb.b)
}

// groupDefaults holds the value a node has in each group no PROPS named (docs/scene/FLS1.md, 5.2). The groups that describe a
// kind (shape, gradient, tile, replicator, backdrop, portal, SDF) have none.
var groupDefaults = PropsOp{
	Groups: 1<<GBounds | 1<<GPosition | 1<<GAnchor | 1<<GZ | 1<<GTransform | 1<<GSublayerTransform | 1<<GOpacity | 1<<GFlags |
		1<<GCorners | 1<<GBackground | 1<<GBorder | 1<<GShadow | 1<<GMask | 1<<GContents | 1<<GTint | 1<<GFilters |
		1<<GBackgroundFilters | 1<<GCompositingFilter | 1<<GTiming | 1<<GName | 1<<GHostCtx | 1<<GUnsupported,
	Anchor:            [2]float32{0.5, 0.5},
	Transform:         Mat{1, 0, 0, 1, 0, 0},
	SublayerTransform: Mat{1, 0, 0, 1, 0, 0},
	Opacity:           1,
	Flags:             4 + 16,
	Corners:           Corners{Masked: 15},
	BorderColor:       Color{A: 1},
	Shadow:            Shadow{Color: Color{A: 1}, Radius: 3, DY: -3},
	Timing:            NodeTiming{Speed: 1},
}

// mapOp is op with every node id it names mapped.
func mapOp(op Op, id func(uint64) uint64) Op {
	switch o := op.(type) {
	case CtxOp:
		o.Root = id(o.Root)
		return o
	case NodeOp:
		o.ID = id(o.ID)
		return o
	case DropOp:
		o.ID = id(o.ID)
		return o
	case KidsOp:
		return KidsOp{ID: id(o.ID), Kids: mapIDs(o.Kids, id)}
	case PropsOp:
		o = mapProps(&o, id)
		o.ID = id(o.ID)
		return o
	case AnimOp:
		return AnimOp{ID: id(o.ID), Key: o.Key, Anim: mapAnim(o.Anim, id)}
	case UnanimOp:
		o.ID = id(o.ID)
		return o
	default: // CTXDROP and PATH name no node
		return op
	}
}

func mapIDs(ids []uint64, id func(uint64) uint64) []uint64 {
	out := make([]uint64, len(ids))
	for i, x := range ids {
		out[i] = id(x)
	}
	return out
}

// mapProps maps the nodes the groups name (not its own id).
func mapProps(of *PropsOp, id func(uint64) uint64) PropsOp {
	p := *of
	if p.Has(GMask) {
		p.MaskNode = id(p.MaskNode)
	}
	if p.Has(GPortal) {
		p.Portal.Source = id(p.Portal.Source)
	}
	if p.Has(GSDF) {
		p.SDF.Params = mapParams(p.SDF.Params, id)
	}
	p.Filters = mapFilters(p.Filters, id)
	p.BackgroundFilters = mapFilters(p.BackgroundFilters, id)
	p.CompositingFilter = mapFilters(p.CompositingFilter, id)
	return p
}

func mapFilters(fs []Filter, id func(uint64) uint64) []Filter {
	if len(fs) == 0 {
		return fs
	}
	out := make([]Filter, len(fs))
	for i, f := range fs {
		out[i] = Filter{Type: f.Type, Params: mapParams(f.Params, id)}
	}
	return out
}

func mapParams(ps []Param, id func(uint64) uint64) []Param {
	if !slices.ContainsFunc(ps, func(p Param) bool { _, node := p.Value.(VNode); return node }) {
		return ps
	}
	out := slices.Clone(ps)
	for i, p := range out {
		if n, node := p.Value.(VNode); node {
			out[i].Value = VNode(id(uint64(n)))
		}
	}
	return out
}

func mapAnim(a Animation, id func(uint64) uint64) Animation {
	switch b := a.Body.(type) {
	case Group:
		kids := make([]Animation, len(b.Children))
		for i, c := range b.Children {
			kids[i] = mapAnim(c, id)
		}
		a.Body = Group{Children: kids}
	case Transition:
		b.Filter = mapFilters(b.Filter, id)
		a.Body = b
	case MatchProperty:
		b.SourceNode = id(b.SourceNode)
		a.Body = b
	case MatchMove:
		b.SourceNode = id(b.SourceNode)
		a.Body = b
	case Basic, Keyframe, Spring: // name no node
	}
	return a
}
