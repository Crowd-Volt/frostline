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
