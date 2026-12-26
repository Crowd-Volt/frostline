package fls1

import (
	"bytes"
	"cmp"
	"context"
	"encoding/binary"
	"fmt"
	"maps"
	"math"
	"slices"
)

// ErrScene is a stream whose messages decode but break the scene: a reference to an unknown node, a second parent, a cycle,
// a cap of the scene as a whole. The host asks the tap for a new SNAPSHOT; a tap that keeps breaking it is ended.
var ErrScene = classErr("bad scene")

func sceneErr(format string, args ...any) error {
	return &DecodeError{Class: ErrScene, Offset: -1, Detail: fmt.Sprintf(format, args...)}
}

// Contents kinds (group 13).
const (
	ContentsNone    uint8 = 0
	ContentsImage   uint8 = 1
	ContentsSurface uint8 = 2
)

// Caps of one mirrored scene (section 9).
const (
	MaxNodes        = 1 << 16
	MaxContexts     = 256
	MaxAnimsPerNode = 64
	MaxPaths        = 1 << 14
	MaxDepth        = 512 // layers from a context's root to its deepest node, and host links in a chain
	// MaxSceneBytes is the encoded size of the ops the mirror holds: what one SNAPSHOT carries, less its header (at most 24
	// bytes), so a scene the mirror accepted always fits one checkpoint frame (DefaultLimits.FrameBytes).
	MaxSceneBytes = 16<<20 - 64
	// MaxSceneOps is how many ops the mirror's SNAPSHOT holds at most: the decoder's op cap (DefaultLimits.Ops).
	MaxSceneOps = 1 << 18
	// applyCheckEvery is how many ops Apply runs between looks at its context.
	applyCheckEvery = 1 << 12
)

// manim is one held animation and its encoded size.
type manim struct {
	op   AnimOp
	size int
}

// mnode is one held node. Its size is kept op by op, each op costing its own bytes: an op never re-encodes what the node
// already holds.
type mnode struct {
	kids   []uint64
	anims  []manim // in ANIM order: a replaced key moves to the end, as a new ANIM would
	props  PropsOp
	ctx    uint64
	parent uint64 // the node whose KIDS lists this one (0: none)
	head   int    // its NODE op's encoded size
	kidsB  int    // its KIDS op's encoded size (0: no kids)
	propsB int    // the payload of its held property groups (no op header)
	animsB int    // its animations' encoded size
	size   int    // encoded bytes this node holds in a SNAPSHOT, for MaxSceneBytes
	ops    int    // ops it holds in a SNAPSHOT, for MaxSceneOps
	kind   uint8
}

// Mirror is the scene a viewer must hold after the last SNAPSHOT/COMMIT applied to it. The host keeps one per stream to check
// every message against the scene (the codec checks each message alone) and to answer a viewer that joins late with a
// SNAPSHOT of the scene so far.
//
// After every applied message the scene is a forest: each node has at most one parent, every child exists, no node is its
// own ancestor, no chain of layers or host links is deeper than MaxDepth. A viewer may still guard its own walks; it never
// has to.
type Mirror struct {
	nodes map[uint64]*mnode
	byCtx map[uint64]map[uint64]struct{} // context -> its nodes, so a CTXDROP costs its own nodes, not the scene
	ctxs  map[uint64]uint64              // context -> root
	paths map[Hash]PathOp
	lists map[uint64]struct{} // per message: nodes whose KIDS were set, or that parented a node dropped since
	// What the last message changed, for Viewer.Commit: the nodes it changed or dropped as they were before it, the ids it
	// made, the roots of the contexts it declared (0: the context is new), the contexts it dropped, the paths it defined.
	was     map[uint64]*mnode
	made    map[uint64]struct{}
	roots   map[uint64]uint64
	ctxGone map[uint64]struct{}
	// last is the scene that the last message, a SNAPSHOT, took the place of (its nodes and context roots alone), for
	// Viewer.Snapshot; nil after a COMMIT.
	last    *Mirror
	drawn   []Hash
	display uint64
	media   float64
	bytes   int  // the encoded size of every op a SNAPSHOT of the scene holds (nodes, paths, contexts)
	ops     int  // how many ops that SNAPSHOT holds
	work    int  // nodes visited by drops and checks, for the tests' cost bounds
	coded   int  // bytes encoded to keep the sizes, for the tests' cost bounds
	ready   bool // a SNAPSHOT has been applied
	links   bool // per message: a context root or a host link changed
}

// NewMirror returns an empty mirror; it is ready after the first SNAPSHOT.
func NewMirror() *Mirror {
	return &Mirror{nodes: map[uint64]*mnode{}, byCtx: map[uint64]map[uint64]struct{}{}, ctxs: map[uint64]uint64{},
		paths: map[Hash]PathOp{}, lists: map[uint64]struct{}{}, was: map[uint64]*mnode{}, made: map[uint64]struct{}{},
		roots: map[uint64]uint64{}, ctxGone: map[uint64]struct{}{}}
}

// Ready reports whether a SNAPSHOT has been applied.
func (m *Mirror) Ready() bool { return m.ready }

// Nodes is how many nodes the scene holds.
func (m *Mirror) Nodes() int { return len(m.nodes) }

// Bytes is the encoded size of the ops a SNAPSHOT of the scene holds.
func (m *Mirror) Bytes() int { return m.bytes }

// Apply applies a SNAPSHOT or COMMIT. On an error the mirror is no longer trustworthy: the caller resets it (a new SNAPSHOT
// does) and asks for a SNAPSHOT. Each op costs about its own bytes, and Apply stops with ctx's error once ctx is done.
func (m *Mirror) Apply(ctx context.Context, msg Message) error {
	switch x := msg.(type) {
	case Snapshot:
		var last *Mirror
		if m.ready {
			last = &Mirror{nodes: m.nodes, ctxs: m.ctxs}
		}
		*m = *NewMirror()
		m.display, m.media, m.last = x.DisplayCtx, x.Media, last
		if err := m.apply(ctx, x.Ops); err != nil {
			m.ready = false
			return err
		}
		m.ready = true
		return nil
	case Commit:
		if !m.ready {
			return sceneErr("a COMMIT before any SNAPSHOT")
		}
		m.media, m.last = x.Media, nil
		if err := m.apply(ctx, x.Ops); err != nil {
			m.ready = false
			return err
		}
		return nil
	default:
		return sceneErr("%T is not a scene message", msg)
	}
}

func (m *Mirror) apply(ctx context.Context, ops []Op) error {
	m.lists, m.was, m.made = map[uint64]struct{}{}, map[uint64]*mnode{}, map[uint64]struct{}{} // new: one large message is not kept
	m.roots, m.ctxGone, m.drawn = map[uint64]uint64{}, map[uint64]struct{}{}, nil
	m.links = false
	for i, op := range ops {
		if i%applyCheckEvery == 0 {
			if err := ctx.Err(); err != nil {
				return fmt.Errorf("apply a scene message: %w", err)
			}
		}
		if err := m.op(op); err != nil {
			return err
		}
	}
	if err := m.check(); err != nil {
		return err
	}
	return m.capped()
}

// capped refuses a scene one SNAPSHOT cannot carry. It is checked once a message is applied: a message may pass over the
// caps on its way (a replaced animation, then its UNANIM) and end within them.
func (m *Mirror) capped() error {
	if m.bytes > MaxSceneBytes {
		return sceneErr("the scene holds %d bytes, over the %d one SNAPSHOT carries", m.bytes, MaxSceneBytes)
	}
	if m.ops > MaxSceneOps {
		return sceneErr("the scene holds %d ops, over the %d one SNAPSHOT carries", m.ops, MaxSceneOps)
	}
	return nil
}

// sameFloats compares by bits: what the wire carries.
func sameFloats(a, b []float32) bool {
	return slices.EqualFunc(a, b, func(x, y float32) bool { return math.Float32bits(x) == math.Float32bits(y) })
}

// opBytes is op's encoded size in a SNAPSHOT, opcode included.
func (m *Mirror) opBytes(op Op) int {
	w := writer{}
	w.ops([]Op{op})
	m.coded += len(w.b)
	return len(w.b) - 1 // the op count, 1
}

// uvarintLen is the encoded size of v as a varint.
func uvarintLen(v uint64) int {
	var b [binary.MaxVarintLen64]byte
	return binary.PutUvarint(b[:], v)
}

// groupBytes is the payload of property group g of p: what the group adds to a PROPS op that holds it.
func (m *Mirror) groupBytes(p *PropsOp, g int) int {
	one := *p
	one.Groups = 1 << g
	w := writer{}
	w.props(&one)
	m.coded += len(w.b)
	return len(w.b) - uvarintLen(p.ID) - uvarintLen(one.Groups)
}

// change returns the node to change, having kept it as it was before the message.
func (m *Mirror) change(id uint64) (*mnode, error) {
	n, err := m.node(id)
	if err != nil {
		return nil, err
	}
	_, kept := m.was[id]
	_, made := m.made[id]
	if !kept && !made {
		old := *n
		old.anims = slices.Clone(n.anims) // unanim edits the list in place; kids and the property slices are only replaced
		m.was[id] = &old
	}
	return n, nil
}

func (m *Mirror) node(id uint64) (*mnode, error) {
	n := m.nodes[id]
	if n == nil {
		return nil, sceneErr("unknown node %d", id)
	}
	return n, nil
}

// resize sums the node's parts, kept op by op, into its size and op count and the scene's: no re-encoding.
func (m *Mirror) resize(n *mnode) {
	size, ops := n.head+n.kidsB+n.animsB, 1+len(n.anims)
	if n.props.Groups != 0 {
		size += 1 + uvarintLen(n.props.ID) + uvarintLen(n.props.Groups) + n.propsB
		ops++
	}
	if n.kidsB != 0 {
		ops++
	}
	m.bytes += size - n.size
	m.ops += ops - n.ops
	n.size, n.ops = size, ops
}

// unanim removes the node's animation of key, if it has one.
func (n *mnode) unanim(key string) {
	n.anims = slices.DeleteFunc(n.anims, func(a manim) bool {
		if a.op.Key == key {
			n.animsB -= a.size
			return true
		}
		return false
	})
}

func (m *Mirror) drop(id uint64) {
	n := m.nodes[id]
	if n == nil {
		return
	}
	_, kept := m.was[id]
	if _, made := m.made[id]; !kept && !made {
		m.was[id] = n
	}
	m.bytes -= n.size
	m.ops -= n.ops
	if set := m.byCtx[n.ctx]; set != nil {
		delete(set, id)
		if len(set) == 0 {
			delete(m.byCtx, n.ctx)
		}
	}
	for _, c := range n.kids { // its children are orphans until a KIDS lists them again or they are dropped
		if k := m.nodes[c]; k != nil && k.parent == id {
			k.parent = 0
		}
	}
	if n.parent != 0 {
		m.lists[n.parent] = struct{}{} // its parent must have let it go by the end of the message
	}
	delete(m.nodes, id)
	delete(m.lists, id)
}

func (m *Mirror) op(op Op) error {
	switch o := op.(type) {
	case CtxOp:
		old, ok := m.ctxs[o.Ctx]
		if !ok && len(m.ctxs) >= MaxContexts {
			return sceneErr("over %d contexts", MaxContexts)
		}
		if ok {
			m.bytes -= m.opBytes(CtxOp{Ctx: o.Ctx, Root: old})
			m.ops--
		}
		if _, kept := m.roots[o.Ctx]; !kept {
			m.roots[o.Ctx] = old
		}
		m.ctxs[o.Ctx] = o.Root
		m.bytes += m.opBytes(o)
		m.ops++
		m.links = true
	case CtxDropOp:
		if old, ok := m.ctxs[o.Ctx]; ok {
			m.bytes -= m.opBytes(CtxOp{Ctx: o.Ctx, Root: old})
			m.ops--
		}
		delete(m.ctxs, o.Ctx)
		m.ctxGone[o.Ctx] = struct{}{}
		for id := range m.byCtx[o.Ctx] {
			m.drop(id)
		}
		m.work++
		m.links = true
	case NodeOp:
		if o.ID == 0 {
			return sceneErr("node id 0")
		}
		if m.nodes[o.ID] != nil {
			return sceneErr("node %d exists", o.ID)
		}
		if _, was := m.was[o.ID]; was { // an id names one node for the life of a stream
			return sceneErr("node %d is made again in the message that dropped it", o.ID)
		}
		if len(m.nodes) >= MaxNodes {
			return sceneErr("over %d nodes", MaxNodes)
		}
		m.made[o.ID] = struct{}{}
		n := &mnode{kind: o.Kind, ctx: o.Ctx, props: PropsOp{ID: o.ID}, head: m.opBytes(o)}
		m.nodes[o.ID] = n
		set := m.byCtx[o.Ctx]
		if set == nil {
			set = map[uint64]struct{}{}
			m.byCtx[o.Ctx] = set
		}
		set[o.ID] = struct{}{}
		m.resize(n)
	case DropOp:
		if _, err := m.node(o.ID); err != nil {
			return err
		}
		m.drop(o.ID)
	case KidsOp:
		n, err := m.change(o.ID)
		if err != nil {
			return err
		}
		for _, c := range n.kids {
			if k := m.nodes[c]; k != nil && k.parent == o.ID {
				k.parent = 0
			}
		}
		n.kids = slices.Clone(o.Kids)
		n.kidsB = 0
		if len(n.kids) != 0 {
			n.kidsB = m.opBytes(o)
		}
		m.lists[o.ID] = struct{}{} // its children are checked and parented at the end of the message
		m.resize(n)
	case PropsOp:
		n, err := m.change(o.ID)
		if err != nil {
			return err
		}
		if o.Has(GHostCtx) {
			m.links = true
		}
		// each group the op sets costs its old and its new payload once: never the node's other groups
		for g := range GroupCount {
			if !o.Has(g) {
				continue
			}
			if n.props.Has(g) {
				n.propsB -= m.groupBytes(&n.props, g)
			}
			n.propsB += m.groupBytes(&o, g)
		}
		mergeProps(&n.props, &o)
		m.resize(n)
	case PathOp:
		old, ok := m.paths[o.Hash]
		if !ok && len(m.paths) >= MaxPaths {
			return sceneErr("over %d paths", MaxPaths)
		}
		if ok { // a path under the same hash replaces the one held
			m.bytes -= m.opBytes(old)
			m.ops--
		}
		if !ok || !bytes.Equal(old.Verbs, o.Verbs) || !sameFloats(old.Floats, o.Floats) {
			m.drawn = append(m.drawn, o.Hash)
		}
		m.paths[o.Hash] = o
		m.bytes += m.opBytes(o)
		m.ops++
	case AnimOp:
		n, err := m.change(o.ID)
		if err != nil {
			return err
		}
		n.unanim(o.Key)
		if len(n.anims) >= MaxAnimsPerNode {
			return sceneErr("over %d animations on node %d", MaxAnimsPerNode, o.ID)
		}
		size := m.opBytes(o)
		n.anims = append(n.anims, manim{op: o, size: size})
		n.animsB += size
		m.resize(n)
	case UnanimOp:
		n, err := m.change(o.ID)
		if err != nil {
			return err
		}
		n.unanim(o.Key)
		m.resize(n)
	}
	return nil
}

// check is the end-of-message rule: every touched list names live nodes, each once, that no other list names; no touched
// node is its own ancestor or deeper than MaxDepth; the host-link graph has no cycle. Its cost is what the message touched.
func (m *Mirror) check() error {
	ids := slices.Sorted(maps.Keys(m.lists))
	for _, id := range ids {
		n := m.nodes[id]
		if n == nil {
			continue
		}
		seen := make(map[uint64]struct{}, len(n.kids))
		for _, c := range n.kids {
			if _, twice := seen[c]; twice {
				return sceneErr("node %d lists node %d twice", id, c)
			}
			seen[c] = struct{}{}
			k := m.nodes[c]
			switch {
			case k == nil:
				return sceneErr("node %d lists unknown node %d", id, c)
			case c == id:
				return sceneErr("node %d lists itself", id)
			case k.parent != 0 && k.parent != id:
				if q := m.nodes[k.parent]; q != nil && slices.Contains(q.kids, c) {
					return sceneErr("node %d has two parents (%d and %d)", c, k.parent, id)
				}
			}
			k.parent = id
		}
	}
	// depth from each touched list up to its root, memoised so a message of many lists in one deep chain costs the chain once
	depths := make(map[uint64]int, len(ids))
	for _, id := range ids {
		path := make([]uint64, 0, 16)
		base := 0
		for p := id; p != 0; {
			if d, ok := depths[p]; ok {
				base = d
				break
			}
			m.work++
			n := m.nodes[p]
			if n == nil {
				break
			}
			if path = append(path, p); len(path) > MaxDepth {
				return sceneErr("node %d is its own ancestor, or deeper than %d", id, MaxDepth)
			}
			p = n.parent
		}
		for i := len(path) - 1; i >= 0; i-- {
			base++
			depths[path[i]] = base
		}
		if n := m.nodes[id]; n != nil && len(n.kids) > 0 && depths[id]+1 > MaxDepth {
			return sceneErr("node %d's children are deeper than %d", id, MaxDepth)
		}
	}
	if m.links {
		return m.checkLinks()
	}
	return nil
}

// checkLinks walks the host-link graph from every context: a context may not reach itself through host links.
func (m *Mirror) checkLinks() error {
	next := map[uint64][]uint64{} // context -> contexts its host-link nodes draw
	for _, n := range m.nodes {
		if n.kind == KindHostLink && n.props.Has(GHostCtx) && n.props.HostCtx != 0 {
			next[n.ctx] = append(next[n.ctx], n.props.HostCtx)
		}
	}
	const (
		unseen = iota
		open
		done
	)
	state := map[uint64]int{}
	var visit func(c uint64, depth int) error
	visit = func(c uint64, depth int) error {
		switch state[c] {
		case open:
			return sceneErr("context %d draws itself through host links", c)
		case done:
			return nil
		}
		if depth > MaxDepth {
			return sceneErr("host links nest deeper than %d", MaxDepth)
		}
		state[c] = open
		for _, d := range next[c] {
			if err := visit(d, depth+1); err != nil {
				return err
			}
		}
		state[c] = done
		return nil
	}
	for _, c := range slices.Sorted(maps.Keys(next)) {
		if err := visit(c, 0); err != nil {
			return err
		}
	}
	return nil
}

// Images is every image hash the scene's nodes name in their contents (what a viewer that joins now must have).
func (m *Mirror) Images() []Hash {
	seen := map[Hash]struct{}{}
	for _, n := range m.nodes {
		if n.props.Has(GContents) && n.props.Contents.Kind == ContentsImage {
			seen[n.props.Contents.Hash] = struct{}{}
		}
		if n.props.Has(GWaits) && n.props.Waits.Kind == ContentsImage {
			seen[n.props.Waits.Hash] = struct{}{}
		}
	}
	return slices.SortedFunc(maps.Keys(seen), cmpHash)
}

// Snapshot is the whole mirrored scene as one SNAPSHOT: paths, nodes, their properties, child lists, animations, then the
// contexts. Ids come out sorted, so the same scene always gives the same bytes.
func (m *Mirror) Snapshot(seq uint32) Snapshot {
	ops := make([]Op, 0, 4*len(m.nodes)+len(m.paths)+len(m.ctxs))
	for _, h := range slices.SortedFunc(maps.Keys(m.paths), cmpHash) {
		ops = append(ops, m.paths[h])
	}
	ids := slices.Sorted(maps.Keys(m.nodes))
	held := make([]*mnode, 0, len(ids))
	for _, id := range ids {
		if n := m.nodes[id]; n != nil {
			held = append(held, n)
			ops = append(ops, NodeOp{ID: id, Kind: n.kind, Ctx: n.ctx})
			if n.props.Groups != 0 {
				ops = append(ops, n.props)
			}
		}
	}
	for _, n := range held {
		if len(n.kids) != 0 {
			ops = append(ops, KidsOp{ID: n.props.ID, Kids: n.kids})
		}
	}
	for _, n := range held {
		for _, a := range n.anims {
			ops = append(ops, a.op)
		}
	}
	for _, c := range slices.Sorted(maps.Keys(m.ctxs)) {
		ops = append(ops, CtxOp{Ctx: c, Root: m.ctxs[c]})
	}
	return Snapshot{Seq: seq, Media: m.media, DisplayCtx: m.display, Ops: ops}
}

func cmpHash(a, b Hash) int {
	for i := range a {
		if c := cmp.Compare(a[i], b[i]); c != 0 {
			return c
		}
	}
	return 0
}

// mergeProps copies the groups src names into dst; dst keeps every other group it had.
func mergeProps(dst, src *PropsOp) {
	for g := range GroupCount {
		if !src.Has(g) {
			continue
		}
		dst.Groups |= 1 << g
		switch g {
		case GBounds:
			dst.Bounds = src.Bounds
		case GPosition:
			dst.Position = src.Position
		case GAnchor:
			dst.Anchor = src.Anchor
		case GZ:
			dst.Z = src.Z
		case GTransform:
			dst.Transform = src.Transform
		case GSublayerTransform:
			dst.SublayerTransform = src.SublayerTransform
		case GOpacity:
			dst.Opacity = src.Opacity
		case GFlags:
			dst.Flags = src.Flags
		case GCorners:
			dst.Corners = src.Corners
		case GBackground:
			dst.Background = src.Background
		case GBorder:
			dst.BorderWidth, dst.BorderColor = src.BorderWidth, src.BorderColor
		case GShadow:
			dst.Shadow = src.Shadow
		case GMask:
			dst.MaskNode = src.MaskNode
		case GContents:
			dst.Contents = src.Contents
		case GTint:
			dst.Tint = src.Tint
		case GFilters:
			dst.Filters = src.Filters
		case GBackgroundFilters:
			dst.BackgroundFilters = src.BackgroundFilters
		case GCompositingFilter:
			dst.CompositingFilter = src.CompositingFilter
		case GShape:
			dst.Shape = src.Shape
		case GGradient:
			dst.Gradient = src.Gradient
		case GTiming:
			dst.Timing = src.Timing
		case GName:
			dst.Name = src.Name
		case GHostCtx:
			dst.HostCtx = src.HostCtx
		case GTile:
			dst.Tile = src.Tile
		case GUnsupported:
			dst.Unsupported = src.Unsupported
		case GReplicator:
			dst.Replicator = src.Replicator
		case GBackdrop:
			dst.Backdrop = src.Backdrop
		case GPortal:
			dst.Portal = src.Portal
		case GSDF:
			dst.SDF = src.SDF
		case GWaits:
			dst.Waits = src.Waits
		case GMesh:
			dst.Mesh = src.Mesh
		case GFilters2:
			dst.Filters2 = src.Filters2
		case GContentsTransform:
			dst.ContentsTransform = src.ContentsTransform
		}
	}
}
