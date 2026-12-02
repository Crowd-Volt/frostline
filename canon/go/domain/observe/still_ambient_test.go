package observe

import "testing"

// stamp is a hash no earlier sample of a test had: t is a few seconds, so it fits.
func stamp(t float64, i int) uint32 {
	return uint32(t*1000) + uint32(i) + 1 //nolint:gosec // small and not negative
}

// verdictAt feeds frame(t) at 10 samples a second and returns the first verdict and its time (nil, -1: none by until).
func verdictAt(quiet, until float64, frame func(t float64, tiles []uint32)) (*StillVerdict, float64) {
	grid := Grid{Width: 402, Height: 874, StartRow: StatusRows}
	w := NewStillWatch(grid, quiet, true, nil, LoopShare, true)
	tiles := make([]uint32, TileColumns*TileRows)
	for step := 0; float64(step)*0.1 <= until; step++ {
		t := float64(step) * 0.1
		tiles = append([]uint32(nil), tiles...)
		frame(t, tiles)
		if verdict := w.Feed(t, tiles); verdict != nil {
			return verdict, t
		}
	}
	return nil, -1
}

// turn changes n tiles to values never seen before: a drifting gradient, which no loop rule can recognise. The tiles are
// spread over the rows from the top (two of each three), so their box is much larger than they are.
func turn(t float64, tiles []uint32, n int) {
	for i := 0; n > 0 && i < len(tiles); i++ {
		if (i%TileColumns+i/TileColumns)%3 != 0 {
			tiles[i] = stamp(t, i)
			n--
		}
	}
}

// A decoration over two thirds of a six-column, eight-row box (44 % of the tiles) that never pauses and never repeats could
// only time out; it is now answered still after the ambient hold, naming what moves.
func TestAnEndlessAnimationBesideAStillScreenSettles(t *testing.T) {
	t.Parallel()
	verdict, at := verdictAt(1.0, 15, func(t float64, tiles []uint32) { turn(t, tiles, 32) })
	if verdict == nil || !verdict.Still || !verdict.Regional || verdict.Animating == nil || at < ambientHold || at > ambientHold+0.5 {
		t.Fatalf("verdict %+v at %.1f s", verdict, at)
	}
	if verdict.Moving.Pct != 44.4 {
		t.Fatalf("moving %.1f %%", verdict.Moving.Pct)
	}
}

// A headline typed again every few seconds beside the animation does not keep the wait from ending: the rest only has to be
// still for the caller's hold, once the animation has proved itself.
func TestAnOccasionalChangeBesideTheAnimationOnlyCostsTheHold(t *testing.T) {
	t.Parallel()
	verdict, at := verdictAt(1.0, 15, func(t float64, tiles []uint32) {
		turn(t, tiles, 32)
		if int(t*10)%40 >= 15 && int(t*10)%40 < 28 { // typed from 1.5 s to 2.8 s of every 4 s
			for i := 60; i < 66; i++ {
				tiles[i] = stamp(t, i)
			}
		}
	})
	if verdict == nil || !verdict.Still || at < ambientHold || at > 4.2 {
		t.Fatalf("verdict %+v at %.1f s, want one hold after the typing ended at 2.8 s", verdict, at)
	}
}

func TestMotionThatIsNotAnEndlessAnimationDoesNotSettleEarly(t *testing.T) {
	t.Parallel()
	// over most of the screen (a video, a map)
	if v, at := verdictAt(1.0, 8, func(t float64, tiles []uint32) {
		for i := range 60 {
			tiles[i] = stamp(t, i)
		}
	}); v != nil {
		t.Fatalf("full-screen motion: %+v at %.1f s", v, at)
	}
	// a scroll that ends: the wait goes on to a still screen
	v, at := verdictAt(1.0, 8, func(t float64, tiles []uint32) {
		turn(min(t, 2.0), tiles, 48)
	})
	if v == nil || v.Animating != nil || at < 3.0 {
		t.Fatalf("a scroll: %+v at %.1f s", v, at)
	}
	// another part of the screen keeps loading: the rest has not been still for the hold
	if v, at := verdictAt(1.0, 8, func(t float64, tiles []uint32) {
		turn(t, tiles, 32)
		tiles[50+int(t)%10] = stamp(float64(int(t)), 7)
	}); v != nil && at < ambientHold {
		t.Fatalf("content arriving: %+v at %.1f s", v, at)
	}
	// something wide crossing the screen is not in place
	if v, at := verdictAt(1.0, 3.5, func(t float64, tiles []uint32) {
		for i := range 40 {
			tiles[(int(t*6)+i)%len(tiles)] = stamp(t, 0)
		}
	}); v != nil {
		t.Fatalf("a crossing: %+v at %.1f s", v, at)
	}
	// motion with pauses is not endless motion
	if v, at := verdictAt(1.0, 8, func(t float64, tiles []uint32) { turn(float64(int(t)), tiles, 32) }); v != nil && v.Regional {
		t.Fatalf("stepped motion: %+v at %.1f s", v, at)
	}
	// a hold longer than the ambient one is the caller's
	if v, at := verdictAt(5.0, 12, func(t float64, tiles []uint32) { turn(t, tiles, 32) }); v == nil || at < 5.0 {
		t.Fatalf("a 5 s hold: %+v at %.1f s", v, at)
	}
}
