package observe

import "testing"

// A busy machine leaves a second between two looks: a caret that is the same in both has not stood for that second.
func TestWhatMovedBeforeMustBeSeenToStand(t *testing.T) {
	t.Parallel()
	off, on := []uint32{1, 1}, []uint32{1, 2}
	p := NewPictureChange(on, CaretStands)
	if p.Before(1, on) || p.Before(1.2, on) || p.Before(2.2, on) || p.Before(2.4, off) || p.Before(2.6, off) || p.Before(2.8, off) || !p.Before(3, off) {
		t.Fatal("a second between two looks was not watched")
	}
	if p.Still() {
		t.Fatal("the caret blinked before the input")
	}
	for _, at := range []float64{0, 1.1, 1.3, 1.5} {
		if p.Feed(at, on) {
			t.Fatalf("at %v: not seen to stand for a second", at)
		}
	}
	met := false
	for at := 1.7; at < 2.4 && !met; at += 0.2 {
		met = p.Feed(at, on)
	}
	if !met {
		t.Fatal("it stood, and is a change")
	}
	if !p.Feed(2.5, []uint32{3, 1}) {
		t.Fatal("a tile that did not move before counts at once")
	}
}

// A tile in which a caret blinked before the input, with its fades: 1 is on, 2 off, and the last look before the input was in a fade,
// which no look sees twice.
func TestALetterBesideACaretIsAChangeAndTheCaretIsNone(t *testing.T) {
	t.Parallel()
	cycle := func(add, fade uint32) (out [][]uint32) { // one second, a look every 0.05 s
		for i := range 20 {
			tile := uint32(1)
			if i >= 11 {
				tile = 2
			}
			if i == 10 || i == 15 {
				tile = fade + uint32(i) //nolint:gosec // small
			}
			out = append(out, []uint32{tile + add})
		}
		return out
	}
	judge := func(was [][]uint32, gap float64, looks [][]uint32) float64 { // when it was met, 0: never
		p := NewPictureChange(was[0], CaretStands)
		for i := range was {
			p.Before(float64(i)*0.05, was[i])
		}
		at := 0.0
		for i := range 120 {
			if at += 0.05; i%16 == 15 {
				at += gap
			}
			if p.Feed(at, looks[i%len(looks)]) {
				return at
			}
		}
		return 0
	}
	known := cycle(0, 5)[:16]
	var spin [][]uint32
	for i := range uint32(120) {
		spin = append(spin, []uint32{100 + i/6})
	}
	if at := judge(known, 0, cycle(0, 50)); at != 0 {
		t.Errorf("the caret alone was met at %v", at)
	}
	if at := judge(known, 0, cycle(100, 5)); at < 1 || at > 1.2 {
		t.Errorf("a letter beside it was met at %v, want about a second", at)
	}
	if at := judge(known, 0, spin); at != 0 {
		t.Errorf("what never stands as long as a caret does was met at %v", at)
	}
	if at := judge(known, 0.5, cycle(100, 5)); at != 0 {
		t.Errorf("met at %v, though the caret may have been back in the time without a look", at)
	}
	if at := judge([][]uint32{{30}, {31}}, 0, cycle(0, 5)); at != 0 {
		t.Errorf("the caret was met at %v after two looks in a fade, too few to know it", at)
	}
}
