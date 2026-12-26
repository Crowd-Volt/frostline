package fls1

import (
	"bytes"
	"cmp"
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
	// Form is the form of the feed the viewer knows. A viewer of form 1 never gets a group it does not have (FormGroups),
	// whatever the tap wrote; the words beside them it does not know, and leaves the node out.
	Form int
}

// NewViewer returns a Viewer of form 1; it is ready after the first Snapshot.
func NewViewer() *Viewer { return &Viewer{ids: map[uint64]uint64{}, Form: 1} }

// Snapshot names every node of m and returns the whole scene: what a viewer gets for the tap's SNAPSHOT. The tap starts its ids
// again with it; a node that stands where one stood in the scene before keeps that one's id, so a viewer finds the list it
// followed again after another one has come (and with it a SNAPSHOT for all).
func (v *Viewer) Snapshot(m *Mirror, seq uint32) Snapshot {
	was := v.ids
	v.ids = make(map[uint64]uint64, len(m.nodes))
	same := map[uint64]uint64{}
	if m.last == nil {
		v.next = 0
	} else {
		same = sameScene(m.last, m)
	}
	for _, id := range slices.Sorted(maps.Keys(m.nodes)) {
		if old := was[same[id]]; old != 0 {
			v.ids[id] = old
			continue
		}
		v.next++
		v.ids[id] = v.next
	}
	m.last = nil
	return v.Scene(m, seq)
}

// look is what a layer is known by when its ids are of no use.
type look struct {
	name string
	size [2]float32
	img  Hash
	kids int
	kind uint8
}

func lookOf(n *mnode) look {
	if n == nil {
		return look{}
	}
	return look{name: n.props.Name, size: [2]float32{n.props.Bounds[2], n.props.Bounds[3]}, img: n.props.Contents.Hash, kids: len(n.kids), kind: n.kind}
}

// sameScene pairs the nodes of two scenes that share no ids, new to old: from each context's root down, children that look the
// same in their order, then the others of a kind in theirs. A wrong pair costs nothing but a number (a SNAPSHOT is whole). A layer is
// in one pair at most, so no two layers get one number and each is looked at once, whatever names it.
func sameScene(from, to *Mirror) map[uint64]uint64 {
	same, taken := map[uint64]uint64{}, map[uint64]struct{}{}
	var todo [][2]uint64
	pair := func(a, b uint64) bool {
		x, y := from.nodes[a], to.nodes[b]
		if x == nil || y == nil || x.kind != y.kind || same[b] != 0 {
			return false
		}
		if _, twice := taken[a]; twice {
			return false
		}
		same[b], taken[a] = a, struct{}{}
		todo = append(todo, [2]uint64{a, b})
		return true
	}
	for _, c := range slices.Sorted(maps.Keys(to.ctxs)) {
		pair(from.ctxs[c], to.ctxs[c])
	}
	for len(todo) > 0 {
		x, y := from.nodes[todo[0][0]], to.nodes[todo[0][1]]
		todo = todo[1:]
		if x == nil || y == nil {
			continue
		}
		pair(x.props.MaskNode, y.props.MaskNode)
		places := map[look][]int{} // where the old children of a look are
		for i, k := range x.kids {
			l := lookOf(from.nodes[k])
			places[l] = append(places[l], i)
		}
		next, used := 0, map[int]bool{}
		var rest []uint64
		for _, k := range y.kids {
			l := lookOf(to.nodes[k])
			at := places[l]
			for len(at) > 0 && at[0] < next { // one that was passed: the order would turn round
				at = at[1:]
			}
			places[l] = at
			if len(at) == 0 || !pair(x.kids[at[0]], k) {
				rest = append(rest, k)
				continue
			}
			next, used[at[0]] = at[0]+1, true
		}
		left := map[uint8][]uint64{}
		for i, k := range x.kids {
			if n := from.nodes[k]; n != nil && !used[i] {
				left[n.kind] = append(left[n.kind], k)
			}
		}
		for _, k := range rest {
			n := to.nodes[k]
			if n == nil || len(left[n.kind]) == 0 {
				continue
			}
			pair(left[n.kind][0], k)
			left[n.kind] = left[n.kind][1:]
		}
	}
	return same
}

// Scene is the whole scene under the ids the viewer already has: a checkpoint.
func (v *Viewer) Scene(m *Mirror, seq uint32) Snapshot {
	s := m.Snapshot(seq)
	ops := s.Ops[:0]
	for _, op := range s.Ops {
		if p, ok := op.(PropsOp); ok && v.Form < 2 {
			had := p.Groups
			if p.forForm(v.Form); p.Groups == 0 && had != 0 {
				continue
			}
			op = p
		}
		ops = append(ops, mapOp(op, v.id))
	}
	s.Ops = ops
	return s
}

// id is the viewer's id of a tap's node, 0 (none) for a node the scene does not hold.
func (v *Viewer) id(tap uint64) uint64 { return v.ids[tap] }

// Commit returns the ops that bring a viewer from the scene before m's last commit to the scene after it, none if they are
// the same. Its cost is what the commit touched.
func (v *Viewer) Commit(m *Mirror) []Op {
	d := delta{m: m, form: v.Form, before: map[uint64]uint64{}, pairs: map[uint64]uint64{}, paired: map[uint64]struct{}{}}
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
	form   int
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

// pairUp pairs new nodes with the gone ones they replace: first by what is under them (sameUnder), then, walking down from every
// context root, child list and mask the commit changed, by their places.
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
	for _, p := range d.sameUnder() {
		try(p[0], p[1])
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

// sameUnder is the pairs of a gone node and a new one that hold more of the same children than either does with any other. Core
// Animation replaces every node above one that changed, so a page that comes in beside another gives the whole list of pages
// new objects; by their places alone the first of them became the new one, and the layer of every list on the old page got
// another id. A child counts when it is in both scenes, or is such a pair itself. The cost is the children of what the commit changed.
func (d *delta) sameUnder() [][2]uint64 {
	votes, todo := map[[2]uint64]int{}, [][2]uint64(nil)
	vote := func(from, to uint64) {
		if from == 0 || to == 0 || !d.gone(from) {
			return
		}
		if _, made := d.m.made[to]; !made || d.m.nodes[to] == nil {
			return
		}
		p := [2]uint64{from, to}
		if votes[p]++; votes[p] == 1 {
			todo = append(todo, p)
		}
	}
	above := map[uint64]uint64{} // the gone parents, from their own lists: a DROP clears a child's parent
	for _, id := range slices.Sorted(maps.Keys(d.m.was)) {
		old := d.m.was[id]
		if old == nil || !d.gone(id) {
			continue
		}
		for _, k := range old.kids {
			above[k] = id
			if n := d.m.nodes[k]; n != nil {
				vote(id, n.parent)
			}
		}
	}
	for len(todo) > 0 { // the pairs' own parents; a pair is looked at once
		p := todo[0]
		todo = todo[1:]
		if n := d.m.nodes[p[1]]; n != nil {
			vote(above[p[0]], n.parent)
		}
	}
	bestOf := [2]map[uint64][2]uint64{{}, {}} // for a gone node and for a new one: the pair with the most votes
	pairs := slices.SortedFunc(maps.Keys(votes), func(a, b [2]uint64) int {
		return cmp.Or(cmp.Compare(votes[b], votes[a]), cmp.Compare(a[0], b[0]), cmp.Compare(a[1], b[1]))
	})
	for _, p := range pairs {
		for side, best := range bestOf {
			if _, ok := best[p[side]]; !ok {
				best[p[side]] = p
			}
		}
	}
	return slices.DeleteFunc(pairs, func(p [2]uint64) bool { return bestOf[0][p[0]] != p || bestOf[1][p[1]] != p })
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

// align pairs two child lists: the children both hold, and those paired already, are fixed points, and between two of them the gone
// children pair with the new ones in order, each with the next of its kind.
func (d *delta) align(from, to []uint64, try func(from, to uint64)) {
	if slices.Equal(from, to) {
		return
	}
	var seg uint64
	runs := map[uint64][]uint64{} // fixed point -> the gone children after it
	paired := map[uint64]uint64{} // a gone child of from -> the new one it is paired with, when that is in to
	for _, c := range to {
		if old, ok := d.pairs[c]; ok {
			paired[old] = c
		}
	}
	for _, c := range from {
		if !d.gone(c) {
			seg = c
		} else if n, ok := paired[c]; ok {
			seg = n
		} else {
			runs[seg] = append(runs[seg], c)
		}
	}
	seg = 0
	var next [KindCount]int // the next gone child to look at, for each kind
	for _, c := range to {
		_, made := d.m.made[c]
		if _, ok := d.pairs[c]; ok || !made {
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
	now.forForm(d.form)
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
		1<<GBackgroundFilters | 1<<GCompositingFilter | 1<<GTiming | 1<<GName | 1<<GHostCtx | 1<<GUnsupported | FormGroups,
	Anchor:            [2]float32{0.5, 0.5},
	Transform:         Mat{1, 0, 0, 1, 0, 0},
	SublayerTransform: Mat{1, 0, 0, 1, 0, 0},
	Opacity:           1,
	Flags:             4 + 16,
	Corners:           Corners{Masked: 15},
	BorderColor:       Color{A: 1},
	Shadow:            Shadow{Color: Color{A: 1}, Radius: 3, DY: -3},
	Timing:            NodeTiming{Speed: 1},
	ContentsTransform: [6]float32{1, 0, 0, 1, 0, 0},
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
	p.Filters2 = mapFilters(p.Filters2, id)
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
