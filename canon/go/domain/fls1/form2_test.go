package fls1

import (
	"errors"
	"reflect"
	"slices"
	"testing"
)

func form2Props(id uint64) PropsOp {
	return PropsOp{
		ID: id, Groups: 1<<GOpacity | FormGroups, Opacity: 0.5,
		Waits: Contents{Kind: ContentsImage, Hash: Hash{7}, W: 402, H: 874, Scale: 1, Rect: [4]float32{0, 0, 1, 1}, Center: [4]float32{0, 0, 1, 1}},
		Mesh:  Mesh{X: [][2]float32{{0, 0}, {0.25, 0.3}, {1, 1}}, Y: [][2]float32{{0, 0}, {1, 1}}},
		Filters2: []Filter{{Type: "displacementMap",
			Params: []Param{{Name: "inputAmount", Value: VFloat(3)}, {Name: "inputOffset", Value: VFloats{1, 2}}, {Name: "inputSourceSublayerName", Value: VString("")}}}},
		ContentsTransform: [6]float32{0.5, 0, 0, 0.75, 1, 12},
	}
}

func roundTrip(t *testing.T, m Message) (Message, error) {
	t.Helper()
	b, err := AppendFrame(nil, m)
	if err != nil {
		t.Fatalf("encode: %v", err)
	}
	return Decode(b[4:], &DefaultLimits)
}

// The groups of form 2 are read as they were written, and to the rules of the reader that ships them (scene_tap_qc.h).
func TestTheGroupsOfForm2(t *testing.T) {
	commit := func(change func(*PropsOp)) Commit {
		p := form2Props(3)
		if change != nil {
			change(&p)
		}
		return Commit{Seq: 2, Media: 1, Ops: []Op{p}}
	}
	want := commit(nil)
	got, err := roundTrip(t, want)
	if err != nil {
		t.Fatal(err)
	}
	p, ok := got.(Commit).Ops[0].(PropsOp)
	if w := form2Props(3); !ok || !reflect.DeepEqual(p.Waits, w.Waits) || !reflect.DeepEqual(p.Mesh, w.Mesh) || len(p.Filters2) != 1 ||
		p.Filters2[0].Type != "displacementMap" || p.ContentsTransform != w.ContentsTransform || !reflect.DeepEqual(p.Filters2[0].Params, w.Filters2[0].Params) {
		t.Fatalf("read back %+v", p)
	}
	if got, err := roundTrip(t, commit(func(p *PropsOp) { p.Mesh, p.Waits, p.Filters2 = Mesh{}, Contents{}, nil })); err != nil {
		t.Errorf("the empty groups %+v: %v", got, err)
	}
	for name, change := range map[string]func(*PropsOp){
		"one line":      func(p *PropsOp) { p.Mesh.X = p.Mesh.X[:1] },
		"no lines down": func(p *PropsOp) { p.Mesh.Y = nil },
		"nine lines": func(p *PropsOp) {
			p.Mesh.Y = [][2]float32{{0, 0}, {0, 0}, {0, 0}, {0, 0}, {0, 0}, {0, 0}, {0, 0}, {0, 0}, {1, 1}}
		},
		"a line goes back":   func(p *PropsOp) { p.Mesh.X = [][2]float32{{0, 0}, {0.5, 0.5}, {0.4, 0.6}, {1, 1}} },
		"not from the edge":  func(p *PropsOp) { p.Mesh.X = [][2]float32{{0, 0.1}, {1, 1}} },
		"not to the edge":    func(p *PropsOp) { p.Mesh.X = [][2]float32{{0, 0}, {1, 0.9}} },
		"a filter's type":    func(p *PropsOp) { p.Filters2[0].Type = "a b" },
		"a parameter's name": func(p *PropsOp) { p.Filters2[0].Params[0].Name = "" },
		"a layer's name":     func(p *PropsOp) { p.Filters2[0].Params[2].Value = VString("secret") },
		"a colour":           func(p *PropsOp) { p.Filters2[0].Params[0].Value = VColor{} },
		"a number":           func(p *PropsOp) { p.Filters2[0].Params[0].Value = VFloat(2e6) },
		"no numbers":         func(p *PropsOp) { p.Filters2[0].Params[1].Value = VFloats{} },
		"21 numbers":         func(p *PropsOp) { p.Filters2[0].Params[1].Value = make(VFloats, 21) },
		"a far place":        func(p *PropsOp) { p.ContentsTransform[4] = 2e6 },
		"nine filters":       func(p *PropsOp) { p.Filters2 = slices.Repeat([]Filter{{Type: "colorInvert"}}, maxShippedFilters+1) },
	} {
		if m, err := roundTrip(t, commit(change)); !errors.Is(err, ErrShape) && !errors.Is(err, ErrCap) {
			t.Errorf("%s: %v, %+v", name, err, m)
		}
	}
}

// A viewer of form 1 gets no group of form 2, in a snapshot, a commit or a checkpoint; one of form 2 gets all of them. The
// images a layer waits for count as named for both: the mirror is one.
func TestAViewerOfForm1GetsNoGroupOfForm2(t *testing.T) {
	groups := func(ops []Op) (all uint64) {
		for _, op := range ops {
			if p, ok := op.(PropsOp); ok {
				all |= p.Groups
			}
		}
		return all
	}
	for form, want := range map[int]uint64{1: 0, 2: FormGroups} {
		m, v := NewMirror(), NewViewer()
		v.Form = form
		apply := func(msg Message) {
			t.Helper()
			if err := m.Apply(t.Context(), msg); err != nil {
				t.Fatal(err)
			}
		}
		first := form2Props(1)
		first.Groups = FormGroups // nothing else: form 1 has no op at all for it
		apply(Snapshot{Seq: 1, Ops: []Op{NodeOp{ID: 1, Ctx: 1}, NodeOp{ID: 2, Ctx: 1}, first}})
		if got := groups(v.Snapshot(m, 1).Ops); got&FormGroups != want {
			t.Errorf("form %d: a snapshot has %#x", form, got)
		}
		apply(Commit{Seq: 2, Ops: []Op{form2Props(2)}})
		if got := groups(v.Commit(m)); got&FormGroups != want || got&(1<<GOpacity) == 0 {
			t.Errorf("form %d: a commit has %#x", form, got)
		}
		if got := groups(v.Scene(m, 2).Ops); got&FormGroups != want {
			t.Errorf("form %d: a checkpoint has %#x", form, got)
		}
		if got := m.Images(); len(got) != 1 || got[0] != (Hash{7}) {
			t.Errorf("form %d: the mirror names %v", form, got)
		}
		// a backdrop that is off: for form 1 one that is not shipped
		apply(Commit{Seq: 3, Ops: []Op{PropsOp{ID: 2, Groups: 1 << GBackdrop, Backdrop: Backdrop{Scale: 1, Flags: BackdropOff}}}})
		off := map[int]Backdrop{1: {}, 2: {Scale: 1, Flags: BackdropOff}}[form]
		for name, ops := range map[string][]Op{"commit": v.Commit(m), "checkpoint": v.Scene(m, 3).Ops} {
			if !slices.ContainsFunc(ops, func(op Op) bool { p, ok := op.(PropsOp); return ok && p.Has(GBackdrop) && p.Backdrop == off }) {
				t.Errorf("form %d: the backdrop in a %s: %+v", form, name, ops)
			}
		}
	}
}
